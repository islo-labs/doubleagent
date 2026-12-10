use super::StartArgs;
use anyhow::{anyhow, bail};
use colored::Colorize;
use doubleagent_core::{
    log_tail, Config, ProcessManager, ServiceDefinition, ServiceRegistry, StartOptions,
};
use std::fs;
use std::path::PathBuf;

/// Env file name for service URLs
const ENV_FILE: &str = ".doubleagent.env";

/// Collects started service info for env file generation
struct StartedService {
    name: String,
    url: String,
}

pub async fn run(args: StartArgs) -> anyhow::Result<()> {
    let config = Config::load()?;
    let mut manager = ProcessManager::load(&config.state_file)?;
    let base = base_options(&args)?;

    // Which services to start. `--local` names directories; otherwise names come from the registry.
    let mut services: Vec<ServiceDefinition> = Vec::new();
    if !args.local.is_empty() {
        for path in &args.local {
            services.push(load_local_service(path)?);
        }
    } else {
        if args.services.is_empty() {
            return Err(anyhow!(
                "No services specified. Use 'doubleagent start <service>' or 'doubleagent start --local <path>'"
            ));
        }
        let registry =
            ServiceRegistry::new(&config.services_dir, &config.repo_url, &config.branch)?;
        for name in &args.services {
            services.push(registry.get_or_install(name, true)?);
        }
    }
    let base_urls = resolve_base_urls(&args.base_url, &services)?;
    if args.hosted {
        for service in &services {
            if !base_urls.iter().any(|(name, _)| name == &service.name) {
                bail!("hosted mode needs a --base-url for {}", service.name);
            }
        }
    }

    let base_port = args.port.unwrap_or(8080);
    let mut started_services: Vec<StartedService> = Vec::new();
    // Services this invocation started; a failed start stops them all.
    let mut launched: Vec<String> = Vec::new();

    for (i, service) in services.iter().enumerate() {
        let port = base_port + i as u16;

        // Check if already running
        if manager.is_running(&service.name) {
            println!("{} {} is already running", "⚠".yellow(), service.name);
            if let Some(info) = manager.get_info(&service.name) {
                started_services.push(StartedService {
                    name: service.name.clone(),
                    url: info.url(),
                });
            }
            continue;
        }

        let mut options = base.clone();
        options.base_url = base_urls
            .iter()
            .find(|(name, _)| name == &service.name)
            .map(|(_, url)| url.clone());

        println!("{} Starting {}...", "▶".blue(), service.name);
        let pid = match manager.start_with(service, port, &options).await {
            Ok(pid) => pid,
            Err(e) => {
                // Services started earlier are detached and not yet in the saved state.
                for name in &launched {
                    manager.stop(name).await?;
                }
                manager.save(&config.state_file)?;
                return Err(anyhow!("Could not start {}: {}", service.name, e));
            }
        };
        launched.push(service.name.clone());

        // Wait for health check
        print!("  Waiting for health check...");
        match manager.wait_for_health(&service.name, port, 30).await {
            Ok(_) => {
                println!(" {}", "✓".green());
                let url = manager
                    .get_info(&service.name)
                    .map(|info| info.url())
                    .unwrap_or_else(|| format!("http://localhost:{}", port));
                let env_var_name = env_var_name(&service.name);
                println!(
                    "{} {} running on {} (PID: {})",
                    "✓".green(),
                    service.name.bold(),
                    url.cyan(),
                    pid
                );
                println!("  Export: {}={}", env_var_name.bold(), url);
                started_services.push(StartedService {
                    name: service.name.clone(),
                    url,
                });
            }
            Err(e) => {
                println!(" {}", "✗".red());
                if let Some(dir) = &options.log_dir {
                    if let Some(tail) = log_tail(dir, &service.name, 20) {
                        eprintln!("  Last lines of {}'s log:\n{}", service.name, tail);
                    }
                }
                for name in &launched {
                    manager.stop(name).await?;
                }
                manager.save(&config.state_file)?;
                return Err(anyhow!("Health check failed for {}: {}", service.name, e));
            }
        }
    }

    manager.save(&config.state_file)?;
    write_env_file(&started_services)?;
    Ok(())
}

/// Launch options shared by every service of this invocation.
fn base_options(args: &StartArgs) -> anyhow::Result<StartOptions> {
    let options = StartOptions {
        host: args.bind.clone(),
        base_url: None,
        hosted: args.hosted,
        control_token_file: args.control_token_file.as_ref().map(PathBuf::from),
        log_dir: args.log_dir.as_ref().map(PathBuf::from),
        detach: true,
    };
    // Hosted needs a base URL, which is per service, so it is checked after resolution.
    let mut probe = options.clone();
    probe.hosted = false;
    probe.validate()?;
    if args.hosted && args.control_token_file.is_none() {
        bail!("hosted mode requires --control-token-file");
    }
    if args.hosted && args.base_url.is_empty() {
        bail!("hosted mode requires --base-url");
    }
    Ok(options)
}

/// Map each `--base-url` value to a service. `URL` is for one service; `NAME=URL` names it.
fn resolve_base_urls(
    values: &[String],
    services: &[ServiceDefinition],
) -> anyhow::Result<Vec<(String, String)>> {
    let mut out: Vec<(String, String)> = Vec::new();
    for value in values {
        let (name, url) = match value.split_once('=') {
            Some((name, url)) if !name.contains(['/', ':']) => (Some(name), url),
            _ => (None, value.as_str()),
        };
        doubleagent_core::validate_origin(url)?;
        let name = match name {
            Some(name) => {
                if !services.iter().any(|s| s.name == name) {
                    bail!("--base-url names {name}, which is not being started");
                }
                name.to_string()
            }
            None if services.len() == 1 => services[0].name.clone(),
            None => bail!("with several services, give --base-url as NAME=URL"),
        };
        if out.iter().any(|(existing, _)| existing == &name) {
            bail!("--base-url given twice for {name}");
        }
        out.push((name, url.trim_end_matches('/').to_string()));
    }
    Ok(out)
}

fn env_var_name(service: &str) -> String {
    format!(
        "DOUBLEAGENT_{}_URL",
        service.to_uppercase().replace('-', "_")
    )
}

/// Write service URLs to .doubleagent.env file
fn write_env_file(services: &[StartedService]) -> anyhow::Result<()> {
    if services.is_empty() {
        return Ok(());
    }

    let mut content = String::from("# Generated by doubleagent - do not edit\n");
    content.push_str("# Load with: source .doubleagent.env (bash) or use dotenv library\n\n");

    for service in services {
        content.push_str(&format!(
            "{}={}\n",
            env_var_name(&service.name),
            service.url
        ));
    }

    fs::write(ENV_FILE, &content)?;
    println!();
    println!(
        "{} Wrote {} (load with 'source {}' or dotenv)",
        "✓".green(),
        ENV_FILE.bold(),
        ENV_FILE
    );

    Ok(())
}

/// Load a service definition from a local directory
fn load_local_service(path: &str) -> anyhow::Result<ServiceDefinition> {
    let service_path = PathBuf::from(path)
        .canonicalize()
        .map_err(|e| anyhow::anyhow!("Invalid path '{}': {}", path, e))?;

    let service_yaml = service_path.join("service.yaml");
    if !service_yaml.exists() {
        return Err(anyhow::anyhow!(
            "No service.yaml found in '{}'. Is this a valid service directory?",
            path
        ));
    }

    let content = std::fs::read_to_string(&service_yaml)?;
    let mut service: ServiceDefinition = serde_yaml::from_str(&content)?;
    service.path = service_path;

    Ok(service)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn service(name: &str) -> ServiceDefinition {
        serde_yaml::from_str(&format!("name: {name}\nserver:\n  command: [true]\n")).unwrap()
    }

    #[test]
    fn single_service_takes_a_bare_url() {
        let out = resolve_base_urls(&["https://a.example.test/".into()], &[service("a")]).unwrap();
        assert_eq!(
            out,
            vec![("a".to_string(), "https://a.example.test".to_string())]
        );
    }

    #[test]
    fn several_services_need_names() {
        let services = [service("a"), service("b")];
        assert!(resolve_base_urls(&["https://a.example.test".into()], &services).is_err());
        let out = resolve_base_urls(
            &[
                "a=https://a.example.test".into(),
                "b=http://localhost:9001".into(),
            ],
            &services,
        )
        .unwrap();
        assert_eq!(out.len(), 2);
    }

    #[test]
    fn unknown_duplicate_and_malformed_urls_are_rejected() {
        let services = [service("a")];
        assert!(resolve_base_urls(&["c=https://c.example.test".into()], &services).is_err());
        assert!(resolve_base_urls(
            &[
                "a=https://x.example.test".into(),
                "a=https://y.example.test".into()
            ],
            &services
        )
        .is_err());
        assert!(resolve_base_urls(&["https://x.example.test/path".into()], &services).is_err());
        assert!(resolve_base_urls(&["ftp://x.example.test".into()], &services).is_err());
    }
}
