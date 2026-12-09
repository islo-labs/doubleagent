pub mod add;
pub mod contract;
pub mod list;
pub mod reset;
pub mod run;
pub mod seed;
pub mod start;
pub mod status;
pub mod stop;
pub mod update;

use clap::{Parser, Subcommand};

#[derive(Parser)]
#[command(name = "doubleagent")]
#[command(author, version, about = "Fake services. Real agents.", long_about = None)]
pub struct Cli {
    #[command(subcommand)]
    pub command: Commands,
}

#[derive(Subcommand)]
pub enum Commands {
    /// Add (install) a service from the remote repository
    Add(AddArgs),

    /// Start one or more services
    Start(StartArgs),

    /// Stop running services
    Stop(StopArgs),

    /// Show status of running services
    Status(StatusArgs),

    /// Reset service state
    Reset(ResetArgs),

    /// Seed service with data
    Seed(SeedArgs),

    /// List available services
    List(ListArgs),

    /// Run contract tests
    Contract(ContractArgs),

    /// Update services to latest version
    Update(UpdateArgs),

    /// Run a command with services started and env vars set
    Run(RunArgs),
}

#[derive(Parser)]
pub struct AddArgs {
    /// Services to add (install). If not specified, reads from doubleagent.yaml
    pub services: Vec<String>,
}

#[derive(Parser)]
pub struct StatusArgs {
    /// Print one JSON object: the CLI version and each running service's version, URL and health
    #[arg(long)]
    pub json: bool,
}

#[derive(Parser)]
pub struct StartArgs {
    /// Services to start (ignored when --local is used)
    pub services: Vec<String>,

    /// Port for the first service (subsequent services increment)
    #[arg(short, long)]
    pub port: Option<u16>,

    /// Run in foreground (don't daemonize)
    #[arg(short, long)]
    pub foreground: bool,

    /// Start a service from a local directory (repeat for several; for development and hosting)
    #[arg(short, long)]
    pub local: Vec<String>,

    /// Address the services bind (default: each service's own default)
    #[arg(long)]
    pub bind: Option<String>,

    /// Public origin a service advertises in its URLs. With several services, use NAME=URL once per service
    #[arg(long = "base-url", value_name = "[NAME=]URL")]
    pub base_url: Vec<String>,

    /// Hosted mode: every control route needs the control token. Requires --control-token-file and --base-url
    #[arg(long)]
    pub hosted: bool,

    /// File holding the control token (mode 0600). The token reaches the service as DA_CONTROL_TOKEN, never as an argument
    #[arg(long, value_name = "PATH")]
    pub control_token_file: Option<String>,

    /// Use no network: never fetch a service, skip mise, run uv offline on an environment prepared beforehand
    #[arg(long)]
    pub offline: bool,

    /// Start each service with a clean environment: only PATH, HOME, locale and tmp variables, plus --pass-env
    #[arg(long)]
    pub clean_env: bool,

    /// Extra variable to inherit with --clean-env (repeatable)
    #[arg(long = "pass-env", value_name = "NAME")]
    pub pass_env: Vec<String>,

    /// Write each service's output to DIR/<service>.log (mode 0600)
    #[arg(long, value_name = "DIR")]
    pub log_dir: Option<String>,
}

#[derive(Parser)]
pub struct ListArgs {
    /// Show services available in the remote repository
    #[arg(short, long)]
    pub remote: bool,
}

#[derive(Parser)]
pub struct UpdateArgs {
    /// Services to update (empty = all installed)
    pub services: Vec<String>,
}

#[derive(Parser)]
pub struct StopArgs {
    /// Services to stop (empty = all)
    pub services: Vec<String>,
}

#[derive(Parser)]
pub struct ResetArgs {
    /// Services to reset (empty = all running)
    pub services: Vec<String>,
}

#[derive(Parser)]
pub struct SeedArgs {
    /// Service to seed
    pub service: String,

    /// Path to seed data file (YAML or JSON)
    #[arg(conflicts_with = "api_key_env")]
    pub file: Option<String>,

    /// Environment variable containing the source API token
    #[arg(long, conflicts_with = "file")]
    pub api_key_env: Option<String>,

    /// End of the import window (RFC3339; defaults to current UTC time)
    #[arg(long, requires = "api_key_env")]
    pub end_at: Option<String>,

    /// Number of days before --end-at to import
    #[arg(long, requires = "api_key_env", default_value_t = 90)]
    pub days_back: u32,
}

#[derive(Parser)]
pub struct ContractArgs {
    /// Service to test
    pub service: String,
}

#[derive(Parser)]
pub struct RunArgs {
    /// Services to start before running the command
    #[arg(short, long, required = true, num_args = 1..)]
    pub services: Vec<String>,

    /// Base port for services (subsequent services increment)
    #[arg(short, long)]
    pub port: Option<u16>,

    /// Keep services running after command exits
    #[arg(short, long)]
    pub keep: bool,

    /// Command to run (everything after --)
    #[arg(last = true, required = true)]
    pub command: Vec<String>,
}
