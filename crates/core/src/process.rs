//! Process management for running DoubleAgent services.

use crate::mise;
use crate::service::ServiceDefinition;
use crate::{Error, Result};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

/// Header that carries the control token to `/_doubleagent/*` (see docs/service-protocol.md).
pub const CONTROL_HEADER: &str = "X-Doubleagent-Control-Token";

/// Variables a clean-environment service inherits from the launcher. Anything else
/// must be named with `StartOptions::pass_env` or set in the service's `server.env`.
pub const CLEAN_ENV_ALLOWLIST: &[&str] = &[
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TZ",
    "UV_CACHE_DIR",
    "UV_PROJECT_ENVIRONMENT",
    "UV_PYTHON",
];

/// Information about a running service.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ServiceInfo {
    /// Process ID
    pub pid: u32,
    /// Port the service is running on
    pub port: u16,
    /// Unix timestamp when the service was started
    pub started_at: String,
    /// Path to the service directory
    pub service_path: String,
    /// Address the service was told to bind (absent: its own default)
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub host: Option<String>,
    /// File holding the service's control token. Only the path is recorded, never the token.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub control_token_file: Option<String>,
}

impl ServiceInfo {
    /// Base URL the launcher uses to reach the service.
    pub fn url(&self) -> String {
        let host = match self.host.as_deref() {
            None | Some("") | Some("0.0.0.0") | Some("::") | Some("[::]") => {
                "localhost".to_string()
            }
            Some(h) if h.contains(':') && !h.starts_with('[') => format!("[{h}]"),
            Some(h) => h.to_string(),
        };
        format!("http://{host}:{}", self.port)
    }

    /// Read the control token from its file, if the service was started with one.
    pub fn control_token(&self) -> Result<Option<String>> {
        match &self.control_token_file {
            Some(path) => read_control_token(Path::new(path)).map(Some),
            None => Ok(None),
        }
    }
}

/// Read a control token file. The file must be private and the token nonempty.
pub fn read_control_token(path: &Path) -> Result<String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(path)
            .map_err(|e| Error::Other(format!("cannot read control token file: {e}")))?
            .permissions()
            .mode();
        if mode & 0o077 != 0 {
            return Err(Error::Other(format!(
                "control token file {} must not be readable by group or others (chmod 600)",
                path.display()
            )));
        }
    }
    let token = fs::read_to_string(path)
        .map_err(|e| Error::Other(format!("cannot read control token file: {e}")))?;
    let token = token.trim().to_string();
    if token.is_empty() {
        return Err(Error::Other("control token file is empty".to_string()));
    }
    Ok(token)
}

/// How to launch a service. The default matches the developer launcher: mise toolchain,
/// inherited environment, the service's own bind address.
#[derive(Debug, Clone, Default)]
pub struct StartOptions {
    /// Address to bind (`DA_HOST`)
    pub host: Option<String>,
    /// Public origin the service advertises (`DA_BASE_URL`)
    pub base_url: Option<String>,
    /// Hosted mode (`DA_HOSTED`): the service requires a control token on every control route
    pub hosted: bool,
    /// File with the control token. It reaches the service as `DA_CONTROL_TOKEN`, never as an argument.
    pub control_token_file: Option<PathBuf>,
    /// Use no network: skip mise, and put uv in offline mode on a prepared environment
    pub offline: bool,
    /// Start the service with only `CLEAN_ENV_ALLOWLIST`, `pass_env` and its `server.env`
    pub clean_env: bool,
    /// Extra variables to inherit when `clean_env` is set
    pub pass_env: Vec<String>,
    /// Write the service's stdout and stderr to `<dir>/<name>.log` (mode 0600)
    pub log_dir: Option<PathBuf>,
    /// Start the service in its own session, so it outlives the launcher and its process group
    /// (an exec session or terminal that ends). `doubleagent start` sets this; `run` stops its own services.
    pub detach: bool,
}

impl StartOptions {
    /// Reject combinations that cannot work, before any process starts.
    pub fn validate(&self) -> Result<()> {
        if let Some(url) = &self.base_url {
            validate_origin(url)?;
        }
        if let Some(path) = &self.control_token_file {
            read_control_token(path)?;
        }
        if self.hosted {
            if self.control_token_file.is_none() {
                return Err(Error::Other(
                    "hosted mode requires --control-token-file".to_string(),
                ));
            }
            if self.base_url.is_none() {
                return Err(Error::Other("hosted mode requires --base-url".to_string()));
            }
        }
        Ok(())
    }
}

/// A public origin: http(s) scheme, a host and optional port, nothing else.
pub fn validate_origin(value: &str) -> Result<()> {
    let bad = || {
        Error::Other(format!(
            "invalid base URL {value:?}: expected an http(s) origin such as https://host[:port]"
        ))
    };
    let url = reqwest::Url::parse(value).map_err(|_| bad())?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
        || value.contains('?')
        || value.contains('#')
    {
        return Err(bad());
    }
    Ok(())
}

/// An offline start has no way to install dependencies, so the environment must already exist.
pub fn offline_preflight(service_path: &Path, command: &[String]) -> Result<()> {
    let uses_uv = command
        .first()
        .and_then(|c| Path::new(c).file_name())
        .map(|n| n == "uv")
        .unwrap_or(false);
    if uses_uv
        && !service_path.join(".venv").is_dir()
        && std::env::var_os("UV_PROJECT_ENVIRONMENT").is_none()
    {
        return Err(Error::Other(format!(
            "offline start needs a prepared environment: {} has no .venv. \
             Run `uv sync --frozen` in it on a host with network access, at the path it will run from.",
            service_path.display()
        )));
    }
    Ok(())
}

#[derive(Default, Serialize, Deserialize)]
struct State {
    services: HashMap<String, ServiceInfo>,
}

/// Manages running service processes.
pub struct ProcessManager {
    state: State,
    #[allow(dead_code)]
    processes: HashMap<String, Child>,
}

impl ProcessManager {
    /// Load process state from a file.
    ///
    /// Automatically cleans up entries for dead processes.
    pub fn load(state_file: &Path) -> Result<Self> {
        let state = if state_file.exists() {
            let content = fs::read_to_string(state_file)?;
            serde_json::from_str(&content).unwrap_or_default()
        } else {
            State::default()
        };

        // Clean up dead processes
        let mut cleaned_state = State::default();
        for (name, info) in state.services {
            if Self::process_alive(info.pid) {
                cleaned_state.services.insert(name, info);
            }
        }

        Ok(Self {
            state: cleaned_state,
            processes: HashMap::new(),
        })
    }

    /// Save process state to a file.
    pub fn save(&self, state_file: &Path) -> Result<()> {
        let content = serde_json::to_string_pretty(&self.state)?;
        fs::write(state_file, content)?;
        Ok(())
    }

    /// Check if a service is currently running.
    pub fn is_running(&self, name: &str) -> bool {
        if let Some(info) = self.state.services.get(name) {
            Self::process_alive(info.pid)
        } else {
            false
        }
    }

    /// Get names of all running services.
    pub fn running_services(&self) -> Vec<String> {
        self.state.services.keys().cloned().collect()
    }

    /// Get information about a running service.
    pub fn get_info(&self, name: &str) -> Option<ServiceInfo> {
        self.state.services.get(name).cloned()
    }

    /// Start a service on the given port with the developer defaults.
    ///
    /// Returns the process ID of the started service.
    pub async fn start(&mut self, service: &ServiceDefinition, port: u16) -> Result<u32> {
        self.start_with(service, port, &StartOptions::default())
            .await
    }

    /// Start a service on the given port with explicit launch options.
    pub async fn start_with(
        &mut self,
        service: &ServiceDefinition,
        port: u16,
        options: &StartOptions,
    ) -> Result<u32> {
        options.validate()?;
        let token = match &options.control_token_file {
            Some(path) => Some(read_control_token(path)?),
            None => None,
        };

        let mut cmd = if options.offline {
            // No mise: `mise install` and `mise exec` can both download tools.
            offline_preflight(&service.path, &service.server.command)?;
            plain_command(&service.server.command)?
        } else {
            mise::install_tools(&service.path)?;
            mise::build_command(&service.path, &service.server.command)?
        };

        cmd.current_dir(service.path.join("server"))
            .stdin(Stdio::null());
        if options.detach {
            detach_from_launcher(&mut cmd);
        }
        configure_environment(&mut cmd, service, port, options, token.as_deref());
        let (stdout, stderr) = log_streams(options.log_dir.as_deref(), &service.name)?;
        cmd.stdout(stdout).stderr(stderr);

        let child = cmd.spawn()?;
        let pid = child.id();

        let info = ServiceInfo {
            pid,
            port,
            started_at: chrono_lite_now(),
            service_path: service.path.display().to_string(),
            host: options.host.clone(),
            control_token_file: options
                .control_token_file
                .as_ref()
                .map(|p| p.display().to_string()),
        };

        self.state.services.insert(service.name.clone(), info);
        self.processes.insert(service.name.clone(), child);

        Ok(pid)
    }

    /// Stop a running service.
    pub async fn stop(&mut self, name: &str) -> Result<()> {
        if let Some(info) = self.state.services.remove(name) {
            Self::kill_process(info.pid)?;
        }
        self.processes.remove(name);
        Ok(())
    }

    /// Wait for a service to become healthy.
    ///
    /// Polls the health endpoint until it returns success or the timeout is reached.
    /// A service started with a control token is probed with that token.
    pub async fn wait_for_health(
        &mut self,
        name: &str,
        port: u16,
        timeout_secs: u64,
    ) -> Result<()> {
        let (url, token) = match self.state.services.get(name) {
            Some(info) => (info.url(), info.control_token()?),
            None => (format!("http://localhost:{}", port), None),
        };
        let url = format!("{url}/_doubleagent/health");
        let start = Instant::now();
        let timeout = Duration::from_secs(timeout_secs);

        loop {
            if start.elapsed() > timeout {
                return Err(Error::HealthCheckTimeout(timeout_secs));
            }

            if probe(&url, token.as_deref()).await {
                return Ok(());
            }
            if self.has_exited(name) {
                return Err(Error::ServiceProcessDied);
            }
            tokio::time::sleep(Duration::from_millis(500)).await;
        }
    }

    /// Check if a service is healthy (async).
    pub async fn check_health(&self, name: &str) -> bool {
        match self.state.services.get(name) {
            Some(info) => {
                let token = info.control_token().ok().flatten();
                probe(
                    &format!("{}/_doubleagent/health", info.url()),
                    token.as_deref(),
                )
                .await
            }
            None => false,
        }
    }

    /// Whether a service we started has exited. A child we have not reaped stays a zombie,
    /// which `kill -0` still reports as alive, so ask the child handle first.
    fn has_exited(&mut self, name: &str) -> bool {
        if let Some(child) = self.processes.get_mut(name) {
            return !matches!(child.try_wait(), Ok(None));
        }
        match self.state.services.get(name) {
            Some(info) => !Self::process_alive(info.pid),
            None => false,
        }
    }

    /// Check if a process is alive using kill -0.
    fn process_alive(pid: u32) -> bool {
        unsafe { libc::kill(pid as i32, 0) == 0 }
    }

    /// Kill a process by PID.
    fn kill_process(pid: u32) -> Result<()> {
        unsafe {
            if libc::kill(pid as i32, libc::SIGTERM) != 0 {
                // If SIGTERM fails, try SIGKILL
                libc::kill(pid as i32, libc::SIGKILL);
            }
        }
        Ok(())
    }
}

/// Make the child a session leader, with no controlling terminal and its own process group.
#[cfg(unix)]
fn detach_from_launcher(cmd: &mut Command) {
    use std::os::unix::process::CommandExt;
    // SAFETY: `setsid` is async-signal-safe and touches no memory of this process.
    unsafe {
        cmd.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
}

#[cfg(not(unix))]
fn detach_from_launcher(_cmd: &mut Command) {}

/// A command that runs the service command directly.
fn plain_command(command: &[String]) -> Result<Command> {
    let (program, args) = command
        .split_first()
        .ok_or_else(|| Error::Other("Empty command provided".to_string()))?;
    let mut cmd = Command::new(program);
    cmd.args(args);
    Ok(cmd)
}

/// Set the launcher-managed environment. These variables win over the service's own `server.env`.
fn configure_environment(
    cmd: &mut Command,
    service: &ServiceDefinition,
    port: u16,
    options: &StartOptions,
    token: Option<&str>,
) {
    if options.clean_env {
        cmd.env_clear();
        for name in CLEAN_ENV_ALLOWLIST
            .iter()
            .copied()
            .chain(options.pass_env.iter().map(String::as_str))
        {
            if let Some(value) = std::env::var_os(name) {
                cmd.env(name, value);
            }
        }
    }

    for (key, value) in &service.server.env {
        cmd.env(key, value);
    }

    cmd.env("PORT", port.to_string());
    if let Some(host) = &options.host {
        cmd.env("DA_HOST", host);
    }
    if let Some(base_url) = &options.base_url {
        cmd.env("DA_BASE_URL", base_url);
    }
    if options.hosted {
        cmd.env("DA_HOSTED", "true");
    }
    if let Some(token) = token {
        cmd.env("DA_CONTROL_TOKEN", token);
    }
    if options.offline {
        cmd.env("UV_OFFLINE", "1")
            .env("UV_NO_SYNC", "1")
            .env("UV_PYTHON_DOWNLOADS", "never");
    }
}

/// Where the service's stdout and stderr go: a private log file, or nowhere.
fn log_streams(dir: Option<&Path>, name: &str) -> Result<(Stdio, Stdio)> {
    let Some(dir) = dir else {
        return Ok((Stdio::null(), Stdio::null()));
    };
    fs::create_dir_all(dir)?;
    let mut options = fs::OpenOptions::new();
    options.create(true).append(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let file = options.open(dir.join(format!("{name}.log")))?;
    let clone = file.try_clone()?;
    Ok((Stdio::from(file), Stdio::from(clone)))
}

/// One health probe. `true` only for a 2xx answer.
async fn probe(url: &str, token: Option<&str>) -> bool {
    let mut request = reqwest::Client::new()
        .get(url)
        .timeout(Duration::from_secs(2));
    if let Some(token) = token {
        request = request.header(CONTROL_HEADER, token);
    }
    matches!(request.send().await, Ok(resp) if resp.status().is_success())
}

/// The last `lines` lines of a service log, for a failed start.
pub fn log_tail(dir: &Path, name: &str, lines: usize) -> Option<String> {
    let text = fs::read_to_string(dir.join(format!("{name}.log"))).ok()?;
    let all: Vec<&str> = text.lines().collect();
    let start = all.len().saturating_sub(lines);
    Some(all[start..].join("\n"))
}

/// Get current timestamp as a string (without chrono dependency).
fn chrono_lite_now() -> String {
    use std::time::SystemTime;
    let duration = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap();
    format!("{}", duration.as_secs())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    fn info(host: Option<&str>) -> ServiceInfo {
        ServiceInfo {
            pid: 1,
            port: 8080,
            started_at: "0".into(),
            service_path: "/x".into(),
            host: host.map(str::to_string),
            control_token_file: None,
        }
    }

    #[cfg(unix)]
    fn private_file(dir: &Path, name: &str, content: &str, mode: u32) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let path = dir.join(name);
        fs::write(&path, content).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(mode)).unwrap();
        path
    }

    #[test]
    fn url_uses_localhost_unless_a_specific_host_was_bound() {
        assert_eq!(info(None).url(), "http://localhost:8080");
        assert_eq!(info(Some("0.0.0.0")).url(), "http://localhost:8080");
        assert_eq!(info(Some("::")).url(), "http://localhost:8080");
        assert_eq!(info(Some("127.0.0.1")).url(), "http://127.0.0.1:8080");
        assert_eq!(info(Some("::1")).url(), "http://[::1]:8080");
    }

    #[test]
    fn state_written_before_hosted_start_still_loads() {
        let old = r#"{"pid":1,"port":8080,"started_at":"0","service_path":"/x"}"#;
        let loaded: ServiceInfo = serde_json::from_str(old).unwrap();
        assert!(loaded.host.is_none() && loaded.control_token_file.is_none());
        // Unset fields are not written back, so old readers see the old shape.
        assert_eq!(serde_json::to_string(&loaded).unwrap(), old);
    }

    #[test]
    #[cfg(unix)]
    fn control_token_file_must_be_private_and_nonempty() {
        let dir = tempdir().unwrap();
        let good = private_file(dir.path(), "good", "secret\n", 0o600);
        assert_eq!(read_control_token(&good).unwrap(), "secret");
        let open = private_file(dir.path(), "open", "secret", 0o644);
        assert!(read_control_token(&open)
            .unwrap_err()
            .to_string()
            .contains("chmod 600"));
        let empty = private_file(dir.path(), "empty", " \n", 0o600);
        assert!(read_control_token(&empty)
            .unwrap_err()
            .to_string()
            .contains("empty"));
        assert!(read_control_token(&dir.path().join("missing")).is_err());
    }

    #[test]
    fn origin_is_a_scheme_host_and_optional_port_only() {
        for ok in [
            "https://fake.example.test",
            "http://127.0.0.1:8080",
            "https://a.example.test/",
        ] {
            assert!(validate_origin(ok).is_ok(), "{ok}");
        }
        for bad in [
            "fake.example.test",
            "ftp://fake.example.test",
            "https://fake.example.test/api",
            "https://fake.example.test?x=1",
            "https://fake.example.test#frag",
            "https://user:pw@fake.example.test",
            "https://fake.example.test?",
            "",
        ] {
            assert!(validate_origin(bad).is_err(), "{bad}");
        }
    }

    #[test]
    #[cfg(unix)]
    fn hosted_needs_a_token_file_and_a_base_url() {
        let dir = tempdir().unwrap();
        let token = private_file(dir.path(), "t", "secret", 0o600);
        let hosted = StartOptions {
            hosted: true,
            ..Default::default()
        };
        assert!(hosted.validate().is_err());
        let no_url = StartOptions {
            control_token_file: Some(token.clone()),
            ..hosted.clone()
        };
        assert!(no_url
            .validate()
            .unwrap_err()
            .to_string()
            .contains("--base-url"));
        let complete = StartOptions {
            base_url: Some("https://fake.example.test".into()),
            ..no_url
        };
        assert!(complete.validate().is_ok());
    }

    #[test]
    fn offline_uv_service_needs_a_prepared_environment() {
        let dir = tempdir().unwrap();
        let uv = vec![
            "uv".to_string(),
            "run".into(),
            "python".into(),
            "main.py".into(),
        ];
        let err = offline_preflight(dir.path(), &uv).unwrap_err().to_string();
        assert!(err.contains("prepared environment") && err.contains("uv sync --frozen"));
        fs::create_dir(dir.path().join(".venv")).unwrap();
        assert!(offline_preflight(dir.path(), &uv).is_ok());
        // A service that does not use uv has nothing to prepare.
        let other = tempdir().unwrap();
        assert!(
            offline_preflight(other.path(), &["python3".to_string(), "main.py".into()]).is_ok()
        );
    }

    #[test]
    fn log_tail_returns_the_last_lines() {
        let dir = tempdir().unwrap();
        fs::write(dir.path().join("svc.log"), "a\nb\nc\nd\n").unwrap();
        assert_eq!(log_tail(dir.path(), "svc", 2).unwrap(), "c\nd");
        assert!(log_tail(dir.path(), "none", 2).is_none());
    }
}
