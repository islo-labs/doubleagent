use super::ResetArgs;
use anyhow::{bail, Context};
use colored::Colorize;
use doubleagent_core::{Config, ProcessManager, ServiceDefinition, CONTROL_HEADER};
use std::{fs, path::Path};

pub async fn run(args: ResetArgs) -> anyhow::Result<()> {
    if args
        .run_id
        .as_deref()
        .is_some_and(|id| id.trim().is_empty())
    {
        bail!("--run-id must be a nonempty string");
    }
    let config = Config::load()?;
    let manager = ProcessManager::load(&config.state_file)?;

    let services: Vec<String> = if args.services.is_empty() {
        manager.running_services()
    } else {
        args.services
    };

    if services.is_empty() {
        println!("No services to reset");
        return Ok(());
    }

    // Validate every target before resetting any service in a multi-service invocation.
    if args.run_id.is_none() {
        for service_name in &services {
            if let Some(info) = manager.get_info(service_name) {
                let metadata =
                    fs::read_to_string(Path::new(&info.service_path).join("service.yaml"))
                        .context("cannot read running service metadata")?;
                let service: ServiceDefinition =
                    serde_yaml::from_str(&metadata).context("invalid running service metadata")?;
                if service.runs {
                    bail!("{service_name}: this service isolates runs; pass --run-id");
                }
            }
        }
    }

    for service_name in &services {
        if let Some(info) = manager.get_info(service_name) {
            print!("{} Resetting {}...", "↻".blue(), service_name);

            let url = format!("{}/_doubleagent/reset", info.url());
            let client = reqwest::Client::new();
            let mut request = client.post(&url);
            if let Some(run_id) = &args.run_id {
                request = request.json(&serde_json::json!({ "run_id": run_id }));
            }
            if let Some(token) = info.control_token()? {
                request = request.header(CONTROL_HEADER, token);
            }

            match request.send().await {
                Ok(resp) if resp.status().is_success() => {
                    println!(" {}", "✓".green());
                }
                Ok(resp) => {
                    println!(" {} (status: {})", "✗".red(), resp.status());
                }
                Err(e) => {
                    println!(" {} ({})", "✗".red(), e);
                }
            }
        } else {
            println!("{} {} is not running", "⚠".yellow(), service_name);
        }
    }

    Ok(())
}
