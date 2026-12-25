//! Single-binary Stick daemon entrypoint with Phase 5 supervised background
//! loops and operator CLI subcommands (`health`, `doctor`, `budget`,
//! `backup-check`). Chat itself remains strictly command-free (VISION V02).

#![deny(unsafe_code)]

mod ops;

use std::path::Path;
use std::sync::Arc;
use stick_agent::{loops, mempressure, Agent};
use stick_core::clock::{Clock, SystemClock};
use stick_core::env::{carry_old_env, OsEnv};
use stick_core::signals::new_soft_interrupt_queue;
use stick_core::{Channel, Config, InterruptSignal, Provider, Store};
use stick_llm::ProviderChain;
use stick_store::{backup, budget, rollup, SqliteStore};
use stick_telegram::TelegramClient;

fn main() {
    // Carry over legacy SOLUS_* variables before starting Tokio worker threads.
    carry_old_env();

    let args: Vec<String> = std::env::args().skip(1).collect();
    let cmd = args.first().map(String::as_str).unwrap_or("");
    let env = OsEnv;
    let now = SystemClock.now_unix();

    match cmd {
        "health" | "--health" => {
            let cfg_path = first_positional(&args[1..]);
            let as_json = args.iter().any(|a| a == "--json");
            let code = run_health(&cfg_path, as_json, &env, now);
            std::process::exit(code);
        }
        "doctor" | "--doctor" => {
            let cfg_path = first_positional(&args[1..]);
            let fix = args.iter().any(|a| a == "--fix");
            let dry_run = args.iter().any(|a| a == "--dry-run");
            let as_json = args.iter().any(|a| a == "--json");
            let code = run_doctor(&cfg_path, fix, dry_run, as_json, &env, now);
            std::process::exit(code);
        }
        "budget" | "--budget" => {
            let cfg_path = first_positional(&args[1..]);
            let dry = args.iter().any(|a| a == "--dry-run");
            let enforce = args.iter().any(|a| a == "--enforce");
            let code = run_budget(&cfg_path, enforce, dry, &env, now);
            std::process::exit(code);
        }
        "backup-check" | "--backup-check" => {
            let cfg_path = first_positional(&args[1..]);
            let code = run_backup_check(&cfg_path, &env, now);
            std::process::exit(code);
        }
        _ => {}
    }

    let cfg_path = args
        .first()
        .cloned()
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

fn first_positional(args: &[String]) -> String {
    args.iter()
        .find(|a| !a.starts_with('-'))
        .cloned()
        .or_else(|| std::env::var("STICK_CONFIG").ok())
        .unwrap_or_else(|| "config.yaml".to_string())
}

fn run_health(cfg_path: &str, as_json: bool, env: &OsEnv, now: f64) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("health: config: {e}");
            return 1;
        }
    };
    let h = ops::health::check(&cfg, env, now);
    if as_json {
        println!("{}", serde_json::to_string_pretty(&h).unwrap_or_default());
    } else {
        println!("{}", ops::health::render(&h));
    }
    if h["ok"].as_bool().unwrap_or(false) { 0 } else { 1 }
}

fn run_doctor(
    cfg_path: &str,
    fix: bool,
    dry_run: bool,
    as_json: bool,
    env: &OsEnv,
    now: f64,
) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("doctor: config: {e}");
            return 1;
        }
    };
    let p = Path::new(cfg_path);
    let mut checks = ops::doctor::check(&cfg, Some(p), env, now);
    let repairs = if fix || dry_run {
        ops::doctor::repair(&cfg, Some(p), now, dry_run)
    } else {
        Vec::new()
    };
    if !repairs.is_empty() && !dry_run {
        checks = ops::doctor::check(&cfg, Some(p), env, now);
    }
    let fail = checks.iter().filter(|c| c.level == "fail").count();
    if as_json {
        println!(
            "{}",
            serde_json::to_string_pretty(&ops::doctor::to_json(&checks, &repairs))
                .unwrap_or_default()
        );
    } else {
        println!("{}", ops::doctor::render(&checks, &repairs));
    }
    if fail == 0 { 0 } else { 1 }
}

fn run_budget(cfg_path: &str, enforce: bool, dry: bool, env: &OsEnv, now: f64) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("budget: config: {e}");
            return 1;
        }
    };
    let store = match SqliteStore::open(&cfg.data_dir) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("budget: store: {e}");
            return 1;
        }
    };
    if enforce || dry {
        for act in budget::enforce(&store, now, dry) {
            println!(
                "{}: {} -> {} ({})",
                act.store, act.before, act.after, act.rolled
            );
        }
    }
    for line in budget::report(&store, now) {
        println!("{line}");
    }
    0
}

fn run_backup_check(cfg_path: &str, env: &OsEnv, now: f64) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("backup-check: config: {e}");
            return 1;
        }
    };
    let v = backup::verify(&cfg.data_dir, None, now);
    println!("{}", backup::format_line(&v));
    if v.ok { 0 } else { 1 }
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

    let sqlite = Arc::new(SqliteStore::open(&cfg.data_dir).map_err(|e| e.to_string())?);
    let store: Arc<dyn Store> = Arc::clone(&sqlite) as Arc<dyn Store>;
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

    let _ = std::fs::write(cfg.data_dir.join("stick.pid"), format!("{}\n", std::process::id()));

    let shutdown = InterruptSignal::new();
    let shutdown_sig = shutdown.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        shutdown_sig.fire();
    });

    let now = clock.now_unix();
    let mem_guard = Arc::new(mempressure::MemGuard::system(
        Arc::clone(&store),
        cfg.mem_pause_percent,
        cfg.mem_resume_percent,
    ));
    let loop_registry = loops::LoopRegistry::new(
        now,
        loops::default_specs(cfg.jobs_poll_s, cfg.heartbeat_minutes, cfg.budget_minutes),
    );

    let agent = Arc::new(
        Agent::new(
            cfg.history_messages,
            Arc::clone(&store),
            Arc::clone(&provider) as Arc<dyn Provider>,
            channel,
            Arc::clone(&clock) as Arc<dyn Clock>,
            InterruptSignal::new(),
            new_soft_interrupt_queue(),
        )
        .with_limits(cfg.front_max_steps, cfg.worker_max_steps, cfg.max_workers)
        .with_timezone(cfg.timezone.clone())
        .with_quiet_hours(cfg.quiet_start, cfg.quiet_end)
        .with_brief_config(cfg.brief_enabled, cfg.brief_hour, cfg.brief_minute)
        .with_schedule_limits(
            cfg.jobs_poll_s,
            cfg.reminder_poll_s,
            cfg.daily_fire_cap,
            cfg.heartbeat_minutes,
        )
        .with_mem_guard(mem_guard)
        .with_loop_registry(loop_registry.clone()),
    );

    let mut loop_handles = agent.start_background_loops(shutdown.clone());
    // Supervised upkeep loop: key-out alerts, daily backup health line,
    // periodic store budget enforcement, rollup/run pruning, and weekly snapshot.
    {
        let agent_outer = Arc::clone(&agent);
        let sqlite_outer = Arc::clone(&sqlite);
        let prov_outer = Arc::clone(&provider);
        let clock_outer = Arc::clone(&clock);
        let tz_outer = cfg.timezone.clone();
        let data_dir_outer = cfg.data_dir.clone();
        let budget_period_s = (cfg.budget_minutes as f64) * 60.0;
        let poll_s = cfg.jobs_poll_s.clamp(15, 60);
        loop_handles.push(loops::spawn_supervised(
            "jobs",
            loop_registry,
            Arc::clone(&clock) as Arc<dyn Clock>,
            shutdown.clone(),
            10,
            move |r, sd| {
                let agent = Arc::clone(&agent_outer);
                let sqlite = Arc::clone(&sqlite_outer);
                let prov = Arc::clone(&prov_outer);
                let clock = Arc::clone(&clock_outer);
                let tz_name = tz_outer.clone();
                let data_dir = data_dir_outer.clone();
                async move {
                    let boot = backup::boot_line(
                        sqlite.as_ref(),
                        &data_dir,
                        clock.now_unix(),
                        backup::STALE_DAYS,
                    );
                    if !boot.is_empty() {
                        let _ = agent.autonomous_say(&boot, "safety", None, None).await;
                    }
                    loop {
                        if sd.is_set() {
                            return Ok(());
                        }
                        let ts = clock.now_unix();
                        r.beat("jobs", ts);
                        let events = prov.drain_key_out_events();
                        if !events.is_empty() {
                            let _ = agent.say_key_out(events).await;
                        }
                        if budget_period_s > 0.0 {
                            let last_b: f64 = sqlite
                                .kv_get("budget_last_run")
                                .ok()
                                .flatten()
                                .and_then(|s| s.trim().parse().ok())
                                .unwrap_or(0.0);
                            if ts - last_b >= budget_period_s {
                                let _ = budget::enforce(&sqlite, ts, false);
                                let _ = rollup::prune(
                                    sqlite.as_ref(),
                                    &tz_name,
                                    ts,
                                    rollup::KEEP_DAYS,
                                );
                                let _ = sqlite.prune_old_schedule_runs(ts);
                                let _ = sqlite.kv_set("budget_last_run", &format!("{ts}"));
                            }
                        }
                        let last_bk: f64 = sqlite
                            .kv_get("backup_last_run")
                            .ok()
                            .flatten()
                            .and_then(|s| s.trim().parse().ok())
                            .unwrap_or(0.0);
                        if ts - last_bk >= 7.0 * 86_400.0 {
                            let _ = sqlite.take_backup_snapshot(ts);
                            let _ = sqlite.kv_set("backup_last_run", &format!("{ts}"));
                        }
                        r.waiting("jobs", "waiting for next upkeep tick", Some(poll_s as f64));
                        tokio::select! {
                            _ = sd.notified() => return Ok(()),
                            _ = clock.sleep(std::time::Duration::from_secs(poll_s)) => {}
                        }
                    }
                }
            },
        ));
    }
    let res = agent.run_until(shutdown).await.map_err(|e| e.to_string());
    drop(loop_handles);

    // Clean exit bookkeeping: flush daily rollup & record clean shutdown time.
    rollup::flush(store.as_ref());
    let exit_now = clock.now_unix();
    let _ = store.kv_set("clean_exit_ts", &format!("{exit_now}"));
    let _ = store.kv_set("prev_exit", "clean");
    let _ = std::fs::remove_file(cfg.data_dir.join("stick.pid"));
    res
}
