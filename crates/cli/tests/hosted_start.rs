//! Launching services the way a hosted run does: bind address, public base URL, control token from a file.
//! The fake service is a few lines of Python's standard library, so no package is needed.

use assert_cmd::{cargo, Command};
use serde_json::Value;
use std::{
    fs,
    net::TcpListener,
    path::{Path, PathBuf},
    process,
};

const TOKEN: &str = "control-token-7f3a9c-do-not-leak";

const FAKE: &str = r#"
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

token = os.environ.get("DA_CONTROL_TOKEN")
with open("env.json", "w") as f:
    json.dump({"env": dict(os.environ), "argv": sys.argv, "pid": os.getpid(), "sid": os.getsid(0)}, f)
print("fake service starting on", os.environ["PORT"], file=sys.stderr, flush=True)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def handle_any(self):
        ok = token is None or self.headers.get("X-Doubleagent-Control-Token") == token
        with open("requests.log", "a") as f:
            f.write(f"{self.command} {self.path} {'ok' if ok else 'denied'}\n")
        status, body = (200, b'{"status":"healthy"}') if ok else (401, b'{"message":"control credential required"}')
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = handle_any

ThreadingHTTPServer((os.environ.get("DA_HOST", "127.0.0.1"), int(os.environ["PORT"])), Handler).serve_forever()
"#;

const CRASH: &str = r#"
import sys
print("boom: cannot start", file=sys.stderr, flush=True)
sys.exit(3)
"#;

struct Env {
    dir: tempfile::TempDir,
}

impl Env {
    fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        fs::create_dir_all(dir.path().join("home")).unwrap();
        Env { dir }
    }

    fn path(&self) -> &Path {
        self.dir.path()
    }

    fn service(&self, name: &str, script: &str, extra: &str) -> PathBuf {
        let root = self.path().join(name);
        fs::create_dir_all(root.join("server")).unwrap();
        fs::write(
            root.join("service.yaml"),
            format!(
                "name: {name}\nversion: \"2.5\"\nserver:\n  command: [python3, main.py]\n{extra}"
            ),
        )
        .unwrap();
        fs::write(root.join("server/main.py"), script).unwrap();
        root
    }

    fn token_file(&self, mode: u32) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let path = self.path().join("control-token");
        fs::write(&path, format!("{TOKEN}\n")).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(mode)).unwrap();
        path
    }

    fn command(&self) -> Command {
        let mut cmd = cargo::cargo_bin_cmd!("doubleagent");
        cmd.current_dir(self.path())
            .env("HOME", self.path().join("home"))
            .env("NO_COLOR", "1");
        cmd
    }

    fn state(&self) -> Value {
        let text = fs::read_to_string(self.path().join("home/.doubleagent/state.json")).unwrap();
        serde_json::from_str(&text).unwrap()
    }
}

impl Drop for Env {
    fn drop(&mut self) {
        // Never leave a fake service behind, even when an assertion failed.
        let _ = self.command().arg("stop").output();
    }
}

/// Ports come from one counter, so tests running in parallel never pick the same one.
fn free_ports(count: u16) -> u16 {
    use std::sync::atomic::{AtomicU16, Ordering};
    static NEXT: AtomicU16 = AtomicU16::new(0);
    loop {
        let mut first = NEXT.fetch_add(count, Ordering::SeqCst);
        if !(20000..=60000).contains(&first) {
            // First use: start somewhere that differs per test process.
            first = 20000 + (process::id() % 30000) as u16;
            NEXT.store(first + count, Ordering::SeqCst);
        }
        if (0..count).all(|i| TcpListener::bind(("127.0.0.1", first + i)).is_ok()) {
            return first;
        }
    }
}

fn read_json(path: PathBuf) -> Value {
    serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap()
}

fn args_of(pid: u64) -> String {
    let out = process::Command::new("ps")
        .args(["-o", "args=", "-p", &pid.to_string()])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout).to_string()
}

#[test]
fn hosted_launch_keeps_the_token_out_of_arguments_state_logs_and_output() {
    let env = Env::new();
    let service = env.service("alpha", FAKE, "");
    let token_file = env.token_file(0o600);
    let port = free_ports(1);
    let logs = env.path().join("logs");

    let out = env
        .command()
        .args(["start", "--local"])
        .arg(&service)
        .args(["--port", &port.to_string(), "--bind", "127.0.0.1"])
        .args(["--base-url", "https://alpha.share.example.test"])
        .arg("--hosted")
        .arg("--control-token-file")
        .arg(&token_file)
        .arg("--log-dir")
        .arg(&logs)
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout);
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(out.status.success(), "{stdout}\n{stderr}");
    assert!(!stdout.contains(TOKEN) && !stderr.contains(TOKEN));

    // What the service received.
    let seen = read_json(service.join("server/env.json"));
    let vars = &seen["env"];
    assert_eq!(vars["DA_CONTROL_TOKEN"], TOKEN);
    assert_eq!(vars["DA_HOSTED"], "true");
    assert_eq!(vars["DA_HOST"], "127.0.0.1");
    assert_eq!(vars["DA_BASE_URL"], "https://alpha.share.example.test");
    assert_eq!(vars["PORT"], port.to_string());

    // The token is in no argument of the service or of the CLI, no state file, no log.
    let pid = env.state()["services"]["alpha"]["pid"].as_u64().unwrap();
    assert!(
        !args_of(pid).contains(TOKEN),
        "token on the service command line"
    );
    assert!(!seen["argv"].to_string().contains(TOKEN));
    let state = fs::read_to_string(env.path().join("home/.doubleagent/state.json")).unwrap();
    assert!(!state.contains(TOKEN));
    let log = fs::read_to_string(logs.join("alpha.log")).unwrap();
    assert!(log.contains("fake service starting") && !log.contains(TOKEN));
    let env_file = fs::read_to_string(env.path().join(".doubleagent.env")).unwrap();
    assert!(!env_file.contains(TOKEN));
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(logs.join("alpha.log"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o077, 0, "log must be private");
    }

    // Health was probed with the token (a missing token is a 401 and the start would have failed).
    let requests = fs::read_to_string(service.join("server/requests.log")).unwrap();
    assert!(
        requests.contains("GET /_doubleagent/health ok"),
        "{requests}"
    );
    assert!(!requests.contains("denied"), "{requests}");

    // Control commands send it too, and status stays token-free.
    env.command().args(["reset", "alpha"]).assert().success();
    let requests = fs::read_to_string(service.join("server/requests.log")).unwrap();
    assert!(
        requests.contains("POST /_doubleagent/reset ok"),
        "{requests}"
    );
    let status = env.command().args(["status", "--json"]).output().unwrap();
    assert!(status.status.success());
    assert!(!String::from_utf8_lossy(&status.stdout).contains(TOKEN));
}

#[test]
fn status_json_records_cli_and_service_versions() {
    let env = Env::new();
    let service = env.service("alpha", FAKE, "");
    let port = free_ports(1);
    env.command()
        .args(["start", "--local"])
        .arg(&service)
        .args(["--port", &port.to_string(), "--bind", "127.0.0.1"])
        .assert()
        .success();

    let out = env.command().args(["status", "--json"]).output().unwrap();
    let report: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(report["cli_version"], env!("CARGO_PKG_VERSION"));
    let row = &report["services"][0];
    assert_eq!(row["name"], "alpha");
    assert_eq!(row["version"], "2.5");
    assert_eq!(row["url"], format!("http://127.0.0.1:{port}"));
    assert_eq!(row["healthy"], true);
}

#[test]
fn several_services_start_on_consecutive_ports_each_with_its_own_public_url() {
    let env = Env::new();
    let one = env.service("alpha", FAKE, "");
    let two = env.service("beta", FAKE, "");
    let token_file = env.token_file(0o600);
    let port = free_ports(2);

    let out = env
        .command()
        .args(["start", "--local"])
        .arg(&one)
        .arg("--local")
        .arg(&two)
        .args([
            "--port",
            &port.to_string(),
            "--bind",
            "127.0.0.1",
            "--hosted",
        ])
        .args(["--base-url", "alpha=https://alpha.share.example.test"])
        .args(["--base-url", "beta=https://beta.share.example.test"])
        .arg("--control-token-file")
        .arg(&token_file)
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );

    let state = env.state();
    assert_eq!(state["services"]["alpha"]["port"], port);
    assert_eq!(state["services"]["beta"]["port"], port + 1);
    let alpha = read_json(one.join("server/env.json"));
    let beta = read_json(two.join("server/env.json"));
    assert_eq!(
        alpha["env"]["DA_BASE_URL"],
        "https://alpha.share.example.test"
    );
    assert_eq!(
        beta["env"]["DA_BASE_URL"],
        "https://beta.share.example.test"
    );
    // Both were health-checked with the token.
    for service in [&one, &two] {
        let requests = fs::read_to_string(service.join("server/requests.log")).unwrap();
        assert!(requests.contains("GET /_doubleagent/health ok") && !requests.contains("denied"));
    }
}

#[test]
fn a_failed_start_names_the_cause_and_stops_what_it_already_started() {
    let env = Env::new();
    let good = env.service("alpha", FAKE, "");
    let bad = env.service("broken", CRASH, "");
    let port = free_ports(2);
    let logs = env.path().join("logs");

    let out = env
        .command()
        .args(["start", "--local"])
        .arg(&good)
        .arg("--local")
        .arg(&bad)
        .args(["--port", &port.to_string(), "--bind", "127.0.0.1"])
        .arg("--log-dir")
        .arg(&logs)
        .output()
        .unwrap();
    assert!(!out.status.success());
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("boom: cannot start"),
        "log tail missing: {stderr}"
    );
    assert!(stderr.contains("broken"));
    // The first service was stopped, not left running.
    assert!(env.state()["services"].as_object().unwrap().is_empty());
}

#[test]
fn bad_launch_options_fail_before_any_process_starts() {
    let env = Env::new();
    let service = env.service("alpha", FAKE, "");
    let port = free_ports(1).to_string();
    let start = |extra: &[&str]| {
        env.command()
            .args(["start", "--local"])
            .arg(&service)
            .args(["--port", &port])
            .args(extra)
            .output()
            .unwrap()
    };

    // Hosted without a token file or without a base URL.
    let out = start(&["--hosted", "--base-url", "https://a.example.test"]);
    assert!(String::from_utf8_lossy(&out.stderr).contains("--control-token-file"));
    let token_file = env.token_file(0o600);
    let token_path = token_file.to_str().unwrap();
    let out = start(&["--hosted", "--control-token-file", token_path]);
    assert!(String::from_utf8_lossy(&out.stderr).contains("--base-url"));
    // A token file other users can read, and a malformed origin.
    let open = env.token_file(0o644);
    let out = start(&["--control-token-file", open.to_str().unwrap()]);
    assert!(String::from_utf8_lossy(&out.stderr).contains("chmod 600"));
    let out = start(&["--base-url", "https://a.example.test/path"]);
    assert!(String::from_utf8_lossy(&out.stderr).contains("invalid base URL"));

    // None of them started anything.
    assert!(!env.path().join("alpha/server/env.json").exists());
}

#[test]
fn a_launch_error_stops_services_started_before_it() {
    let env = Env::new();
    let good = env.service("alpha", FAKE, "");
    // The second service cannot even be spawned, so no health check ever runs for it.
    let bad = env.service("broken", FAKE, "");
    fs::write(
        bad.join("service.yaml"),
        "name: broken\nserver:\n  command: [no-such-program-for-doubleagent-test]\n",
    )
    .unwrap();
    let port = free_ports(2);

    let out = env
        .command()
        .args(["start", "--local"])
        .arg(&good)
        .arg("--local")
        .arg(&bad)
        .args(["--port", &port.to_string(), "--bind", "127.0.0.1"])
        .output()
        .unwrap();
    assert!(!out.status.success());

    // Nothing is left running and nothing is left unrecorded: the first service's port closes.
    if let Ok(text) = fs::read_to_string(env.path().join("home/.doubleagent/state.json")) {
        let state: Value = serde_json::from_str(&text).unwrap();
        assert!(state["services"].as_object().unwrap().is_empty());
    }
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
    while TcpListener::bind(("127.0.0.1", port)).is_err() {
        assert!(
            std::time::Instant::now() < deadline,
            "alpha is still listening on {port} after a failed start"
        );
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
}

#[test]
fn a_relative_control_token_path_keeps_working_from_another_directory() {
    let env = Env::new();
    let service = env.service("alpha", FAKE, "");
    env.token_file(0o600);
    let port = free_ports(1);

    env.command()
        .args(["start", "--local"])
        .arg(&service)
        .args(["--port", &port.to_string(), "--bind", "127.0.0.1"])
        .args(["--base-url", "https://alpha.share.example.test", "--hosted"])
        .args(["--control-token-file", "control-token"])
        .assert()
        .success();

    // Later control commands run from somewhere else, against the same global state.
    let elsewhere = tempfile::tempdir().unwrap();
    let status = env
        .command()
        .current_dir(elsewhere.path())
        .args(["status", "--json"])
        .output()
        .unwrap();
    let report: Value = serde_json::from_slice(&status.stdout).unwrap();
    assert_eq!(report["services"][0]["healthy"], true, "{report}");
    env.command()
        .current_dir(elsewhere.path())
        .args(["reset", "alpha"])
        .assert()
        .success();
}
