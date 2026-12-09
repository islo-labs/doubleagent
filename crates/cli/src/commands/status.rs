use super::StatusArgs;
use colored::Colorize;
use doubleagent_core::{Config, ProcessManager, ServiceDefinition};
use serde_json::json;
use std::fs;
use std::path::Path;

pub async fn run(args: StatusArgs) -> anyhow::Result<()> {
    let config = Config::load()?;
    let manager = ProcessManager::load(&config.state_file)?;

    let mut services = manager.running_services();
    services.sort();

    if args.json {
        return print_json(&manager, &services).await;
    }

    if services.is_empty() {
        println!("No services running");
        println!(
            "\nUse {} to start services",
            "doubleagent start <service>".cyan()
        );
        return Ok(());
    }

    println!("{}", "Running services:".bold());
    println!();

    for service_name in &services {
        if let Some(info) = manager.get_info(service_name) {
            let health = if manager.check_health(service_name).await {
                "healthy".green()
            } else {
                "unhealthy".red()
            };

            let url = info.url();
            let status = format!("[{}]", health);
            println!(
                "  {} {} {} {}",
                "●".green(),
                service_name.bold(),
                url.cyan(),
                status
            );
            println!("    PID: {}  Started: {}", info.pid, info.started_at);
        }
    }

    Ok(())
}

/// One JSON object for a runner to record: the CLI version and what each service is. No token and no token path.
async fn print_json(manager: &ProcessManager, services: &[String]) -> anyhow::Result<()> {
    let mut rows = Vec::new();
    for name in services {
        let Some(info) = manager.get_info(name) else {
            continue;
        };
        rows.push(json!({
            "name": name,
            "version": service_version(&info.service_path),
            "url": info.url(),
            "port": info.port,
            "pid": info.pid,
            "started_at": info.started_at,
            "healthy": manager.check_health(name).await,
        }));
    }
    let out = json!({"cli_version": env!("CARGO_PKG_VERSION"), "services": rows});
    println!("{}", serde_json::to_string_pretty(&out)?);
    Ok(())
}

/// The `version` in the running service's own `service.yaml`.
fn service_version(service_path: &str) -> Option<String> {
    let text = fs::read_to_string(Path::new(service_path).join("service.yaml")).ok()?;
    serde_yaml::from_str::<ServiceDefinition>(&text)
        .ok()?
        .version
}
