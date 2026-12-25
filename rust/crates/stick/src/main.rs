//! Single-binary Stick daemon entrypoint (Phase 0 vertical slice).

#![deny(unsafe_code)]

use std::sync::Arc;
use stick_agent::Agent;
use stick_core::clock::SystemClock;
use stick_core::env::{carry_old_env, OsEnv};
use stick_core::signals::new_soft_interrupt_queue;
use stick_core::{Channel, Config, InterruptSignal, Store};
use stick_llm::ProviderChain;
use stick_store::SqliteStore;
use stick_telegram::TelegramClient;

fn main() {
    // Carry over legacy SOLUS_* variables before starting Tokio worker threads.
    carry_old_env();

    let cfg_path = std::env::args()
        .nth(1)
        .or_else(|| std::env::var("STICK_CONFIG").ok())
        .unwrap_or_else(|| "config.yaml".to_string());

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .expect("failed to start tokio runtime");

    if let Err(err) = rt.block_on(run_daemon(&cfg_path)) {
        eprintln!("[stick] {err}");
        std::process::exit(1);
    }
}

async fn run_daemon(cfg_path: &str) -> Result<(), String> {
    let env = OsEnv;
    let cfg = Config::load_with_env(cfg_path, &env).map_err(|e| e.to_string())?;
    if !cfg.telegram_enabled(&env) {
        return Err(format!(
            "telegram is off or missing env {} (set telegram.enabled: true and the bot token)",
            cfg.telegram_token_env
        ));
    }
    if !cfg.any_usable(&env) {
        return Err("no provider is usable: set an API key env or enable a keyless provider".to_string());
    }

    let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&cfg.data_dir).map_err(|e| e.to_string())?);
    let provider = Arc::new(
        ProviderChain::from_config(&cfg, Some(Arc::clone(&store))).map_err(|e| e.to_string())?,
    );
    let clock = Arc::new(SystemClock);
    let channel = Arc::new(
        TelegramClient::from_config(&cfg, Arc::clone(&store), clock.clone(), &env)
            .map_err(|e| e.to_string())?,
    );
    if let Err(err) = channel.setup().await {
        eprintln!("[stick] telegram setup warning: {err}");
    }

    let shutdown = InterruptSignal::new();
    let shutdown_sig = shutdown.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        shutdown_sig.fire();
    });

    let agent = Agent::new(
        cfg.history_messages,
        store,
        provider,
        channel,
        clock,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_limits(cfg.front_max_steps, cfg.worker_max_steps, cfg.max_workers);

    agent.run_until(shutdown).await.map_err(|e| e.to_string())
}
