//! DoubleAgent Core Library
//!
//! This crate provides the core functionality for managing fake services,
//! including process management, service registry, and git operations.

pub mod config;
pub mod error;
pub mod git;
pub mod mise;
pub mod process;
pub mod service;

// Re-exports for convenience
pub use config::Config;
pub use error::{Error, Result};
pub use process::{
    log_tail, offline_preflight, read_control_token, validate_origin, ProcessManager, ServiceInfo,
    StartOptions, CLEAN_ENV_ALLOWLIST, CONTROL_HEADER,
};
pub use service::{ContractsConfig, ServerConfig, ServiceDefinition, ServiceRegistry};
