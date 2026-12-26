//! Single-binary Stick daemon entrypoint with Phase 5 supervised background
//! loops, Phase 7 loopback App API (`services.app_api`), sustained goals, and
//! operator CLI subcommands (`check`, `version`, `running-build`, `smoke`,
//! `health`, `doctor`, `budget`, `backup-check`). Chat itself remains strictly
//! command-free (VISION V02).

#![deny(unsafe_code)]

mod ops;
mod selfwatch;

use async_trait::async_trait;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};
use stick_agent::{firstrun, loops, mempressure, Agent};
use stick_core::buildinfo;
use stick_core::clock::{Clock, SystemClock};
use stick_core::env::OsEnv;
use stick_core::signals::new_soft_interrupt_queue;
use stick_core::{
    AppEventSink, Channel, ChannelError, Config, InboundEvent, InterruptSignal, OutboundMessage,
    Provider, SendReceipt, Store,
};
use stick_integrations::appapi::{AppApi, AppApiConfig, AppHooks};
use stick_llm::ProviderChain;
use stick_safety::{consent, secondfactor, secrets};
use stick_store::{backup, budget, rollup, usage, SqliteStore};
use stick_telegram::{pairing, TelegramClient};
use stick_upkeep::{
    configguard, crashnote, dirlock, diskfull, modes, pricing, providerenv, unitrecord,
};
use stick_web::{Egress, Policy};

fn main() {

    let args: Vec<String> = std::env::args().skip(1).collect();
    let cmd = args.first().map(String::as_str).unwrap_or("");
    let env = OsEnv;
    let now = SystemClock.now_unix();

    match cmd {
        "version" | "--version" | "-V" => {
            println!("stick {} ({})", buildinfo::version(), buildinfo::sha());
            return;
        }
        // Run by the git hook `pre_push_review` installs, in that repo.
        "pre-push-hook" => {
            let mut refs = String::new();
            let _ = std::io::Read::read_to_string(&mut std::io::stdin(), &mut refs);
            let root = std::env::current_dir().unwrap_or_else(|_| ".".into());
            let bypass = std::env::var_os("STICK_SKIP_HOOK").is_some_and(|v| !v.is_empty());
            let (code, said) = stick_agent::pre_push_hook(&root, &refs, bypass);
            println!("{said}");
            std::process::exit(code);
        }
        "check" | "--check" => {
            let cfg_path = first_positional(&args[1..]);
            std::process::exit(run_check(&cfg_path, &env));
        }
        "running-build" | "--running-build" => {
            let cfg_path = first_positional(&args[1..]);
            std::process::exit(run_running_build(&cfg_path, &env));
        }
        "smoke" | "--smoke" => {
            let cfg_path = first_positional(&args[1..]);
            std::process::exit(run_smoke(&cfg_path, &env, now));
        }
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

fn run_check(cfg_path: &str, env: &OsEnv) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("check: config: {e}");
            return 1;
        }
    };
    let mut cfg = cfg;
    load_saved(&mut cfg);
    let mut problems = Vec::new();
    let tg_on = cfg.telegram_enabled(env);
    // With nobody configured the service starts and waits to be paired.
    let setting_up = cfg.needs_pairing(env) || firstrun::pending_after_pairing(&cfg.data_dir);
    if !tg_on && !cfg.app_api && !cfg.whatsapp_on {
        problems.push(format!(
            "no front door enabled: enable telegram (with env {}) or services.app_api",
            cfg.telegram_token_env
        ));
    }
    if tg_on && !setting_up && cfg.allowed_users.is_empty() && cfg.telegram_unknown_senders == "silent" {
        problems.push("telegram allowlist is empty and unknown_senders is silent".to_string());
    }
    if !setting_up && !cfg.any_usable(env) {
        problems.push("no provider is usable: set an API key env or enable a keyless provider".to_string());
    }
    if let Err(e) = std::fs::create_dir_all(&cfg.data_dir) {
        problems.push(format!("data_dir {} is not writable: {e}", cfg.data_dir.display()));
    }
    if problems.is_empty() {
        println!(
            "ok (stick {} {}, tg={}, app_api={})",
            buildinfo::version(),
            buildinfo::sha(),
            tg_on,
            cfg.app_api
        );
        0
    } else {
        for p in problems {
            eprintln!("check: {p}");
        }
        1
    }
}

fn run_running_build(cfg_path: &str, env: &OsEnv) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("running-build: config: {e}");
            return 1;
        }
    };
    match buildinfo::read_running_build(&cfg.data_dir) {
        Some(rec) => {
            println!("{} {} {}", rec.build, rec.pid, rec.live);
            if rec.live { 0 } else { 1 }
        }
        None => 1,
    }
}

fn run_smoke(cfg_path: &str, env: &OsEnv, now: f64) -> i32 {
    let cfg = match Config::load_with_env(cfg_path, env) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("smoke: config: {e}");
            return 1;
        }
    };
    let tmp = std::env::temp_dir().join(format!("stick-smoke-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&tmp);
    let res = (|| -> Result<(), String> {
        let st = SqliteStore::open(&tmp).map_err(|e| e.to_string())?;
        if !st.fts5_available() {
            return Err("FTS5 unavailable".to_string());
        }
        let ver = st.schema_version().map_err(|e| e.to_string())?;
        if ver != 7 {
            return Err(format!("unexpected schema version {ver}"));
        }
        let _ = st
            .app_outbox_append("boundary", "{\"text\":\"smoke\"}", now, true, Some("smoke"), None)
            .map_err(|e| e.to_string())?;
        let evs = st.app_events_since(0, 10).map_err(|e| e.to_string())?;
        if evs.is_empty() {
            return Err("app_outbox round-trip failed".to_string());
        }
        let _ = cfg.deployment.as_str();
        Ok(())
    })();
    let _ = std::fs::remove_dir_all(&tmp);
    match res {
        Ok(()) => {
            println!("smoke: ok (stick {} {})", buildinfo::version(), buildinfo::sha());
            0
        }
        Err(e) => {
            eprintln!("smoke: failed: {e}");
            1
        }
    }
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
        if let Some(code) = pairing::pending_code(&cfg.data_dir, now).filter(|_| cfg.allowed_users.is_empty()) {
            println!("Not paired yet. Send this code to your bot in a private Telegram chat: {code}");
        }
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

struct StoreFactorKv(Arc<SqliteStore>);

impl secondfactor::FactorKv for StoreFactorKv {
    fn get(&self, key: &str) -> Option<String> {
        self.0.kv_get(key).ok().flatten()
    }
    fn set(&self, key: &str, value: &str) {
        let _ = self.0.kv_set(key, value);
    }
}

struct NoopChannel;

#[async_trait]
impl Channel for NoopChannel {
    async fn setup(&self) -> Result<(), ChannelError> {
        Ok(())
    }
    async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> {
        Ok(Vec::new())
    }
    async fn send(&self, _msg: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
        Ok(SendReceipt {
            message_id: Some(1),
            ambiguous: false,
            chunks_sent: 1,
            queued_tail: false,
        })
    }
    async fn react(&self, _chat_id: i64, _message_id: i64, _emoji: &str) -> Result<bool, ChannelError> {
        Ok(false)
    }
    async fn answer_callback(&self, _callback_id: &str, _text: &str) -> Result<(), ChannelError> {
        Ok(())
    }
    async fn edit_message(
        &self,
        _chat_id: i64,
        _message_id: i64,
        _text: &str,
        _verbatim: bool,
    ) -> Result<bool, ChannelError> {
        Ok(false)
    }
    fn commit_offset(&self) {}
    fn rollback_offset(&self) {}
    fn allowed_users(&self) -> Vec<i64> {
        Vec::new()
    }
    fn owner_id(&self) -> Option<i64> {
        Some(0)
    }
}

struct LateAppSink(OnceLock<Arc<AppApi>>);

impl AppEventSink for LateAppSink {
    fn emit_event(&self, event_type: &str, payload: Value) -> i64 {
        match self.0.get() {
            Some(api) => api.emit_event(event_type, payload),
            None => 0,
        }
    }
    fn record_user_msg(&self, text: &str, ts: f64) -> Option<i64> {
        self.0.get().and_then(|api| api.record_user_msg(text, ts))
    }
}

/// How often the agent stamps `alive_ts`.
const PULSE_S: f64 = 20.0;

/// (today, is it Sunday) when tonight's pass has not run yet and it is past
/// three in the morning where he is.
fn night_due(store: &SqliteStore, tz: &str, now: f64) -> Option<(String, bool)> {
    let shown = stick_core::tz::fmt_in(tz, now, "%Y-%m-%d %H %a").ok()?;
    let mut parts = shown.split_whitespace();
    let (day, hour, weekday) = (parts.next()?, parts.next()?, parts.next()?);
    if hour.parse::<u32>().ok()? < 3 || store.kv_get("nightly_day").ok().flatten().as_deref() == Some(day) {
        return None;
    }
    let _ = store.kv_set("nightly_day", day);
    Some((day.to_string(), weekday == "Sun"))
}

struct DaemonAppHooks {
    agent: Arc<Agent>,
    sqlite: Arc<SqliteStore>,
    provider: Arc<ProviderChain>,
    cfg: Config,
    cfg_path: PathBuf,
    clock: Arc<SystemClock>,
}

#[async_trait]
impl AppHooks for DaemonAppHooks {
    fn on_secret_saved(&self, name: &str) {
        let (agent, name) = (Arc::clone(&self.agent), name.to_string());
        tokio::spawn(async move { agent.secret_saved(&name).await });
    }

    async fn on_message(&self, text: String, msg_id: Option<i64>) {
        self.agent.handle_app_message(&text, msg_id).await;
    }

    async fn on_approval(
        &self,
        id: &str,
        yes: bool,
        choice: Option<&str>,
        reason: Option<&str>,
    ) -> Result<Value, String> {
        self.agent.app_approval_decide(id, yes, choice, reason).await
    }

    fn on_approval_pending(&self) -> Vec<Value> {
        self.agent.app_approval_pending()
    }

    async fn on_control(&self, action: &str) -> Result<Value, String> {
        self.agent.app_control_action(action).await
    }

    fn on_goal(&self, action: &str, payload: Option<&Value>) -> Result<Value, String> {
        self.agent.app_goal_action(action, payload)
    }

    fn on_diag(&self, kind: &str) -> Result<Value, String> {
        let env = OsEnv;
        let now = self.clock.now_unix();
        match kind {
            "status" => Ok(ops::health::check(&self.cfg, &env, now)),
            "doctor" => {
                let checks = ops::doctor::check(&self.cfg, Some(&self.cfg_path), &env, now);
                Ok(ops::doctor::to_json(&checks, &[]))
            }
            "diagnostics" => {
                let checks = ops::doctor::check(&self.cfg, Some(&self.cfg_path), &env, now);
                Ok(json!({
                    "ok": true,
                    "version": buildinfo::version(),
                    "build": buildinfo::sha(),
                    "health": ops::health::check(&self.cfg, &env, now),
                    "doctor": ops::doctor::to_json(&checks, &[]),
                }))
            }
            _ => Err("diagnostics not available".to_string()),
        }
    }

    fn on_provider(&self, action: &str, _name: Option<&str>) -> Result<Value, String> {
        let providers: Vec<Value> = self
            .provider
            .provider_states()
            .into_iter()
            .map(|p| {
                json!({
                    "name": p.name,
                    "model": p.model,
                    "state": p.state,
                    "reason": p.reason,
                })
            })
            .collect();
        match action {
            "list" | "set" => Ok(json!({ "ok": true, "pinned": Value::Null, "providers": providers })),
            _ => Err("unknown provider action".to_string()),
        }
    }

    fn on_settings(&self) -> Vec<Value> {
        stick_agent::settings::listing(&self.cfg, self.sqlite.as_ref())
    }

    fn on_usage(&self, days: i64) -> Value {
        let now = self.clock.now_unix();
        let tz = &self.cfg.timezone;
        let since = stick_core::tz::day_offset(tz, now, days - 1)
            .unwrap_or_else(|_| stick_core::tz::day_in("UTC", now).unwrap());
        let today = usage::day_total(self.sqlite.as_ref(), tz, now, 0);
        let budget = usage::get_budget(self.sqlite.as_ref());
        let by_day = self.sqlite.usage_by_day(&since).unwrap_or_default();
        let by_provider = self.sqlite.usage_by_provider(&since).unwrap_or_default();
        json!({
            "today": today,
            "budget": budget,
            "paused": usage::over_budget(self.sqlite.as_ref(), tz, now),
            "unpriced_calls": today.unpriced,
            "estimated_calls": today.estimated,
            "warnings": [],
            "by_day": by_day,
            "by_provider": by_provider,
        })
    }

    fn on_budget(&self, set: Option<(Option<f64>, Option<u64>)>) -> Result<Value, String> {
        if let Some((usd, tokens)) = set {
            usage::set_budget(self.sqlite.as_ref(), usd, tokens).map_err(|e| e.to_string())?;
        }
        let now = self.clock.now_unix();
        Ok(json!({
            "budget": usage::get_budget(self.sqlite.as_ref()),
            "paused": usage::over_budget(self.sqlite.as_ref(), &self.cfg.timezone, now),
        }))
    }
}

/// Provider keys saved in the data folder, then what a paired owner answered.
fn load_saved(cfg: &mut Config) {
    let extra: Vec<String> = cfg
        .providers
        .iter()
        .map(|p| p.api_key_env.clone())
        .filter(|s| !s.is_empty())
        .collect();
    providerenv::ProviderEnv::new(&cfg.data_dir, extra).load_into_env();
    let data_dir = cfg.data_dir.clone();
    firstrun::apply_answers(&data_dir, cfg);
    stick_agent::settings::apply_saved_services(cfg);
}

/// A bot with no owner pairs one, then asks its first questions. Nothing else
/// is started meanwhile: no app API, hooks, schedules or model turns.
async fn onboard(
    cfg: &mut Config,
    store: &Arc<dyn Store>,
    clock: &Arc<SystemClock>,
    shutdown: &InterruptSignal,
) -> Result<(), String> {
    let env = OsEnv;
    let telegram = |cfg: &Config| {
        TelegramClient::from_config(cfg, Arc::clone(store), clock.clone(), &env).map_err(|e| e.to_string())
    };
    if cfg.needs_pairing(&env) {
        let tg = telegram(cfg)?;
        if let Err(err) = tg.setup().await {
            eprintln!("[stick] telegram setup warning: {err}");
        }
        let paired = pairing::wait_for_owner(&tg, &cfg.data_dir, clock.as_ref(), shutdown)
            .await
            .map_err(|e| e.to_string())?;
        let Some(owner) = paired else { return Ok(()) };
        cfg.allowed_users = vec![owner];
        firstrun::seed_paired(&cfg.data_dir, owner, cfg.any_usable(&env)).map_err(|e| e.to_string())?;
        // Paired again after an earlier setup: nothing to ask, but say so.
        if !firstrun::pending_after_pairing(&cfg.data_dir) {
            let _ = tg.send(&OutboundMessage::plain(owner, "Paired: you are my owner now.", None)).await;
        }
    }
    if !firstrun::pending_after_pairing(&cfg.data_dir) {
        return Ok(());
    }
    let provider = ProviderChain::from_config(cfg, Some(Arc::clone(store))).map_err(|e| e.to_string())?;
    let agent = Agent::new(
        cfg.history_messages,
        Arc::clone(store),
        Arc::new(provider) as Arc<dyn Provider>,
        Arc::new(telegram(cfg)?) as Arc<dyn Channel>,
        Arc::clone(clock) as Arc<dyn Clock>,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_config(cfg.clone())
    .with_setup_mode(true);
    agent.run_first_setup(shutdown.clone()).await.map_err(|e| e.to_string())?;
    if shutdown.is_set() {
        return Ok(());
    }
    load_saved(cfg);
    let name = firstrun::load(&cfg.data_dir)
        .get("name")
        .and_then(Value::as_str)
        .map(str::to_string);
    if let Some(name) = name {
        stick_knowledge::memfiles::seed(&cfg.data_dir);
        let line = format!("Call the owner {name}.");
        let _ = stick_knowledge::memfiles::agent_edit(&cfg.data_dir, store.as_ref(), "user", "add", &line, "");
    }
    Ok(())
}

async fn run_daemon(cfg_path: &str) -> Result<(), String> {
    let env = OsEnv;
    let cfg_p = Path::new(cfg_path);
    let cfg = match Config::load_with_env(cfg_path, &env) {
        Ok(c) => {
            let _ = configguard::snapshot(cfg_p, &c.data_dir);
            c
        }
        Err(first_err) => {
            let dd = configguard::data_dir_for(cfg_p);
            if configguard::rollback(cfg_p, &dd, &first_err.to_string(), SystemClock.now_unix())
                .is_some()
            {
                Config::load_with_env(cfg_path, &env).map_err(|e| e.to_string())?
            } else {
                return Err(first_err.to_string());
            }
        }
    };

    // Load rotated provider keys and register every visible key for redaction
    // before checking usability or building providers/channels.
    let mut cfg = cfg;
    load_saved(&mut cfg);
    if cfg.drop_unserved_links() {
        eprintln!("[stick] public_base_url is ignored: it needs services.app_api: true to serve the links");
    }

    let tg_on = cfg.telegram_enabled(&env);
    if !tg_on && !cfg.app_api {
        return Err(format!(
            "no front door enabled: set telegram.enabled: true (env {}) or services.app_api: true",
            cfg.telegram_token_env
        ));
    }
    let setting_up = cfg.needs_pairing(&env) || firstrun::pending_after_pairing(&cfg.data_dir);
    if !setting_up && !cfg.any_usable(&env) {
        return Err("no provider is usable: set an API key env or enable a keyless provider".to_string());
    }

    let dir_lock = dirlock::claim(&cfg.data_dir, true).map_err(|e| e.to_string())?;
    let sqlite = Arc::new(SqliteStore::open(&cfg.data_dir).map_err(|e| e.to_string())?);
    sqlite.set_timezone(&cfg.timezone);
    let tightened = modes::harden(&cfg.data_dir, false);
    if !tightened.is_empty() {
        eprintln!("[stick] {}", modes::summary(&tightened));
    }
    let data_dir_s = cfg.data_dir.to_string_lossy().into_owned();
    let _ = secrets::configure(&data_dir_s);
    // Refused addresses are kept past a restart, and his own folder paths are
    // taken out of what he is sent.
    stick_safety::egress::configure_log(&data_dir_s);
    stick_safety::visible::set_data_dir(&data_dir_s);
    // A card or a key written to a log before it was known about stays there
    // until somebody takes it out.
    match stick_safety::redact::scrub_logs(&cfg.data_dir) {
        Ok(0) => {}
        Ok(n) => eprintln!("[stick] removed secrets from {n} old log lines"),
        Err(e) => eprintln!("[stick] could not clean the old logs: {e:?}"),
    }
    if !cfg.public_base_url.is_empty() {
        consent::configure(&data_dir_s, &cfg.public_base_url, consent::DEFAULT_TTL);
    }
    {
        let dd = cfg.data_dir.clone();
        let kv = Arc::new(StoreFactorKv(Arc::clone(&sqlite)));
        consent::set_factor_verifier(Some(Arc::new(move |code| {
            secondfactor::verify(&dd, kv.as_ref(), code, None)
        })));
    }

    let store: Arc<dyn Store> = Arc::clone(&sqlite) as Arc<dyn Store>;
    let clock = Arc::new(SystemClock);
    let shutdown = InterruptSignal::new();
    let shutdown_sig = shutdown.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        shutdown_sig.fire();
    });
    if setting_up {
        onboard(&mut cfg, &store, &clock, &shutdown).await?;
        if shutdown.is_set() {
            return Ok(());
        }
        sqlite.set_timezone(&cfg.timezone);
    }

    let provider = Arc::new(
        ProviderChain::from_config(&cfg, Some(Arc::clone(&store))).map_err(|e| e.to_string())?,
    );
    let channel: Arc<dyn Channel> = if tg_on {
        let tg = Arc::new(
            TelegramClient::from_config(&cfg, Arc::clone(&store), clock.clone(), &env)
                .map_err(|e| e.to_string())?,
        );
        if let Err(err) = tg.setup().await {
            eprintln!("[stick] telegram setup warning: {err}");
        }
        tg
    } else {
        Arc::new(NoopChannel)
    };
    // WhatsApp is off unless switched on; with Telegram it is one conversation
    // with two doors.
    let whatsapp = if cfg.whatsapp_on {
        stick_whatsapp::register(&cfg, Arc::clone(&store), clock.clone(), &env)
    } else {
        None
    };
    let channel: Arc<dyn Channel> = match whatsapp {
        Some(wa) if tg_on => {
            let both = stick_whatsapp::dual::DualChannel::new(channel, wa, Arc::clone(&store));
            if let Err(err) = both.setup().await {
                eprintln!("[stick] whatsapp setup warning: {err}");
            }
            Arc::new(both)
        }
        Some(wa) => {
            // Opens the webhook listener; a failure is said, not fatal.
            let _ = wa.start_guarded().await;
            wa
        }
        None => channel,
    };

    let owner_chat = channel.owner_id();

    // A saved login asked for on a site it was not saved for reaches him as an
    // approval link.
    if let Some(owner) = channel.owner_id() {
        let to_him = Arc::clone(&channel);
        stick_safety::vaultgate::set_notifier(Some(Arc::new(move |text, _name, _gate| {
            let Ok(runtime) = tokio::runtime::Handle::try_current() else {
                return false;
            };
            let to_him = Arc::clone(&to_him);
            let message = stick_core::types::OutboundMessage::plain(owner, text, None);
            runtime.spawn(async move {
                let _ = to_him.send(&message).await;
            });
            true
        })));
    }

    let _ = std::fs::write(cfg.data_dir.join("stick.pid"), format!("{}\n", std::process::id()));
    let _ = buildinfo::write_running_build(&cfg.data_dir, None);

    let now = clock.now_unix();
    let _ = pricing::load(&cfg.data_dir, now);
    let prev_exit = sqlite.kv_get("prev_exit").ok().flatten().unwrap_or_default();
    let clean_marker = crashnote::read_clean(&cfg.data_dir);
    crashnote::clear_clean(&cfg.data_dir);
    let last_crash = crashnote::read(&cfg.data_dir);
    crashnote::clear(&cfg.data_dir);
    let restart_line = if !prev_exit.is_empty() && prev_exit != "clean" && clean_marker.is_none() {
        if let Some(note) = last_crash {
            Some(crashnote::line(&note, 0))
        } else {
            let rec = tokio::task::spawn_blocking(|| {
                unitrecord::read(unitrecord::UNIT, std::time::Duration::from_secs(3))
            })
            .await
            .unwrap_or_default();
            Some(
                unitrecord::line(Some(&rec), 0)
                    .unwrap_or_else(|_| unitrecord::killed_line(0)),
            )
        }
    } else {
        None
    };
    // How long it was gone, from the last pulse of the run that died.
    let restart_line = restart_line.map(|line| {
        let pulse = sqlite.kv_get("alive_ts").ok().flatten();
        match stick_agent::backonline::downtime("killed", pulse.as_deref(), None, now, PULSE_S) {
            Some((least, most)) => format!(
                "{line} I was down for {}.",
                stick_agent::backonline::down_words(least, most)
            ),
            None => line,
        }
    });
    let _ = sqlite.kv_set("prev_exit", "killed");

    {
        let dd_price = cfg.data_dir.clone();
        let net_allow = cfg.net_allow.clone();
        let net_deny = cfg.net_deny.clone();
        let price_now = now;
        tokio::spawn(async move {
            let policy = Policy::new(net_allow.iter(), net_deny.iter()).with_env();
            let egress = Egress::system(policy).with_log(&dd_price);
            let _ = pricing::refresh(&dd_price, &egress, price_now).await;
        });
    }

    let mem_guard = Arc::new(mempressure::MemGuard::system(
        Arc::clone(&store),
        cfg.mem_pause_percent,
        cfg.mem_resume_percent,
    ));
    let loop_registry = loops::LoopRegistry::new(
        now,
        loops::default_specs(cfg.jobs_poll_s, cfg.heartbeat_minutes, cfg.budget_minutes),
    );
    let late_sink = Arc::new(LateAppSink(OnceLock::new()));

    let mut builder = Agent::new(
        cfg.history_messages,
        Arc::clone(&store),
        Arc::clone(&provider) as Arc<dyn Provider>,
        channel,
        Arc::clone(&clock) as Arc<dyn Clock>,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_limits(cfg.front_max_steps, cfg.worker_max_steps, cfg.max_workers)
    .with_turn_limits(cfg.front_timeout, cfg.worker_timeout)
    .with_tool_deny(cfg.tool_deny.clone())
    .with_shell_config(
        cfg.shell_sandbox || cfg.shell_sandbox_required,
        Some(cfg.shell_network_unsandboxed),
        cfg.shell_mem_mb,
        cfg.shell_timeout,
        cfg.unconfined_refuse || cfg.shell_sandbox_required,
    )
    .with_timezone(cfg.timezone.clone())
    .with_auto_remember(cfg.auto_memory)
    .with_quiet_hours(cfg.quiet_start, cfg.quiet_end)
    .with_brief_config(cfg.brief_enabled, cfg.brief_hour, cfg.brief_minute)
    .with_schedule_limits(
        cfg.jobs_poll_s,
        cfg.reminder_poll_s,
        cfg.daily_fire_cap,
        cfg.heartbeat_minutes,
    )
    .with_goal_limits(cfg.goal_max_steps, cfg.goal_max_minutes)
    .with_public_base_url(cfg.public_base_url.clone())
    .with_approval_mode(cfg.approval_mode.clone())
    .with_mem_guard(mem_guard)
    .with_loop_registry(loop_registry.clone())
    .with_config(cfg.clone());
    if cfg.app_api {
        builder = builder.with_app_sink(Arc::clone(&late_sink) as Arc<dyn AppEventSink>);
    }
    let agent = Arc::new(builder);
    for warn in agent.start_mcp().await {
        eprintln!("[stick] mcp: {}", stick_safety::redact::redact(&warn));
    }

    let mut app_handle = None;
    let mut app_api_arc: Option<Arc<AppApi>> = None;
    if cfg.app_api {
        let mut api_cfg = AppApiConfig::new(cfg.data_dir.clone());
        api_cfg.port = cfg.app_port;
        api_cfg.timezone = cfg.timezone.clone();
        api_cfg.dashboard = cfg.app_dashboard;
        let hooks = Arc::new(DaemonAppHooks {
            agent: Arc::clone(&agent),
            sqlite: Arc::clone(&sqlite),
            provider: Arc::clone(&provider),
            cfg: cfg.clone(),
            cfg_path: PathBuf::from(cfg_path),
            clock: Arc::clone(&clock),
        });
        let api = Arc::new(AppApi::new(
            api_cfg,
            Arc::clone(&store),
            hooks,
            Arc::clone(&clock) as Arc<dyn Clock>,
        )?);
        let _ = late_sink.0.set(Arc::clone(&api));
        let (addr, h) = api.clone().start_spawned().await?;
        eprintln!("[stick] app api listening on http://{addr}");
        app_api_arc = Some(api);
        app_handle = Some(h);
    }

    let mut loop_handles = agent.start_background_loops(shutdown.clone());

    // Tools lent to another agent program, only where he set a token and named them.
    if let Some(token) = std::env::var("STICK_MCP_TOKEN").ok().filter(|t| !t.trim().is_empty()) {
        if !cfg.mcp_server_tools.is_empty() {
            let lent = Arc::clone(&agent) as Arc<dyn stick_integrations::mcpserve::LendTools>;
            match stick_integrations::mcpserve::McpServe::new(&token, lent) {
                Ok(server) => match server.serve(cfg.mcp_server_port).await {
                    Ok((addr, _)) => eprintln!("[stick] lending tools on {addr}"),
                    Err(e) => eprintln!("[stick] {e}"),
                },
                Err(e) => eprintln!("[stick] {e}"),
            }
        }
    }
    // Traces to his collector, when he has named one.
    if !cfg.otlp_endpoint.is_empty() {
        stick_core::log::collect_spans();
        let endpoint = cfg.otlp_endpoint.clone();
        tokio::spawn(async move {
            loop {
                tokio::time::sleep(std::time::Duration::from_secs(10)).await;
                let spans = stick_core::log::take_spans();
                if !spans.is_empty() && !stick_integrations::otlp::send(&endpoint, &spans).await {
                    stick_core::log::put_back_spans(spans);
                }
            }
        });
    }

    // Inbound hooks, only where a secret is set.
    if let Some(owner) = owner_chat {
        let jobs = Arc::clone(&agent);
        let env = |name: &str| std::env::var(name).ok().filter(|v| !v.trim().is_empty());
        let hooks = stick_integrations::hook::Hooks::new(
            &env("STICK_HOOK_SECRET").unwrap_or_default(),
            &env("STICK_HOOK_NAMES").unwrap_or_default(),
            Arc::clone(&store),
            Arc::clone(&clock) as Arc<dyn Clock>,
            Arc::new(move |title, brief| {
                // A stranger's payload: the job may not open the browser unasked.
                if let Err(e) = jobs.delegate_task_direct(&title, &brief, None, owner, None, true) {
                    eprintln!("[hook] could not start a job: {e}");
                }
            }),
        );
        if let Some(hooks) = hooks {
            let host = env("STICK_HOOK_HOST").unwrap_or_else(|| cfg.hook_host.clone());
            let port = env("STICK_HOOK_PORT").and_then(|p| p.trim().parse().ok()).unwrap_or(cfg.hook_port);
            match hooks.serve(&host, port).await {
                Ok((addr, _)) => eprintln!("[stick] hooks listening on {addr}"),
                Err(e) => eprintln!("[stick] {e}"),
            }
        }
    }
    {
        let agent_outer = Arc::clone(&agent);
        let sqlite_outer = Arc::clone(&sqlite);
        let prov_outer = Arc::clone(&provider);
        let clock_outer = Arc::clone(&clock);
        let tz_outer = cfg.timezone.clone();
        let providers_outer = cfg.providers.clone();
        let data_dir_outer = cfg.data_dir.clone();
        let disk_warn_percent = cfg.disk_warn_percent as i64;
        let restart_slot = Arc::new(std::sync::Mutex::new(restart_line));
        let budget_period_s = (cfg.budget_minutes as f64) * 60.0;
        let watch_every_s = (cfg.selfmon_minutes as f64) * 60.0;
        let watch_tg = tg_on;
        let mem_pause_percent = cfg.mem_pause_percent;
        let (quiet_start, quiet_end) = (cfg.quiet_start, cfg.quiet_end);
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
                let providers = providers_outer.clone();
                let data_dir = data_dir_outer.clone();
                let restart_slot = Arc::clone(&restart_slot);
                async move {
                    if let Some(note) = configguard::take_note(&data_dir) {
                        let msg = configguard::line(&note);
                        let _ = agent.autonomous_say(&msg, "safety", None, None).await;
                    }
                    let restart_msg = restart_slot
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .take();
                    if let Some(msg) = restart_msg {
                        let _ = agent.autonomous_say(&msg, "safety", None, None).await;
                    }
                    if let Some(line) = stick_core::tz::problem(&tz_name) {
                        let _ = agent.autonomous_say(&line, "safety", None, None).await;
                    }
                    let full_boot = diskfull::say_once(sqlite.as_ref());
                    if !full_boot.is_empty() {
                        let _ = agent.autonomous_say(&full_boot, "safety", None, None).await;
                    }
                    let mut upkeep_said = false;
                    let mut watched_at = 0.0;
                    loop {
                        if sd.is_set() {
                            return Ok(());
                        }
                        let ts = clock.now_unix();
                        r.beat("jobs", ts);
                        if !upkeep_said {
                            upkeep_said = agent.say_upkeep_boot(disk_warn_percent).await;
                        }
                        if watch_every_s > 0.0 && ts - watched_at >= watch_every_s {
                            watched_at = ts;
                            let settings = selfwatch::Settings {
                                data_dir: &data_dir,
                                telegram: watch_tg,
                                disk_warn_percent,
                                mem_pause_percent,
                            };
                            let signals = selfwatch::signals(&settings, sqlite.as_ref(), &prov, ts);
                            // What can wait for quiet hours also waits for his first answer.
                            let quiet = selfwatch::quiet_now(&tz_name, quiet_start, quiet_end, ts)
                                || !agent.has_answered_him();
                            for line in selfwatch::step(sqlite.as_ref(), &signals, quiet) {
                                let _ = agent.autonomous_say(&line, "safety", None, None).await;
                            }
                        }
                        // Once a night, after 3am his time: trim what is old, and
                        // on Sundays say what the week cost.
                        let steady_clock = agent.upkeep_allowed().await;
                        // Asked only on a steady clock: asking marks the night done.
                        if let Some((day, sunday)) = steady_clock
                            .then(|| night_due(sqlite.as_ref(), &tz_name, ts))
                            .flatten()
                        {
                            match sqlite.prune(ts) {
                                Ok(got) => eprintln!("[stick] nightly prune: {got:?}"),
                                Err(e) => eprintln!("[stick] nightly prune failed: {e}"),
                            }
                            let _ = stick_safety::consent::sweep(Some(ts));
                            let _ = stick_agent::checkpoints::prune(&data_dir, stick_agent::checkpoints::BUDGET_BYTES);
                            let _ = stick_media::photocache::sweep(sqlite.as_ref(), ts);
                            if sunday {
                                // Says where a secret is still sitting in the database, never what it is.
                                match sqlite.with_conn(|c| Ok(stick_safety::audit::secret_audit(c, false))) {
                                    Ok(report) => eprintln!("[stick] secret audit: {report:?}"),
                                    Err(e) => eprintln!("[stick] secret audit failed: {e}"),
                                }
                            }
                            if sunday && sqlite.kv_get("threads_review").ok().flatten().as_deref() != Some(day.as_str()) {
                                let _ = sqlite.kv_set("threads_review", &day);
                                let text = stick_knowledge::people::stale_owed(sqlite.as_ref(), ts);
                                if !text.is_empty() {
                                    let _ = agent.autonomous_say(&text, "brief", None, None).await;
                                }
                            }
                            if sunday && sqlite.kv_get("weekly_digest").ok().flatten().as_deref() != Some(day.as_str()) {
                                let _ = sqlite.kv_set("weekly_digest", &day);
                                let text = stick_store::usage::weekly_digest(sqlite.as_ref(), &tz_name, ts);
                                if !text.is_empty() {
                                    let _ = agent.autonomous_say(&text, "brief", None, None).await;
                                }
                            }
                        }
                        // A consistent copy of the database once a week.
                        if steady_clock && backup::weekly_due(sqlite.as_ref(), &data_dir, ts) {
                            let line = match sqlite.take_backup_snapshot(ts) {
                                Ok(backup::SnapshotOutcome::BadIntegrity { .. }) => Some("The weekly backup failed its integrity check, so I deleted it. Your live data opened fine when I copied it.".to_string()),
                                Ok(backup::SnapshotOutcome::Unchecked { reason, .. }) => Some(format!("I could not run the integrity check on this week's backup ({reason}), so I kept the file.")),
                                Ok(_) => None,
                                Err(e) => Some(format!("I could not back up the database this week: {e}")),
                            };
                            if let Some(line) = line {
                                let _ = agent.autonomous_say(&line, "safety", None, None).await;
                            }
                        }
                        // A money cap that cannot see a provider's price is said.
                        if stick_store::usage::get_budget(sqlite.as_ref()).usd > 0.0 {
                            let rates = pricing::usage_rates_map(&pricing::load(&data_dir, ts));
                            if let Some(line) = stick_store::usage::blind_warning_due(sqlite.as_ref(), &providers, Some(&rates)) {
                                let _ = agent.autonomous_say(&line, "safety", None, None).await;
                            }
                        }
                        // Said once a day at 80% of the budget and once at it.
                        for kind in stick_store::usage::pending_notices(sqlite.as_ref(), &tz_name, ts) {
                            let line = if kind == "80" {
                                "Heads up: 80% of today's usage budget is used."
                            } else {
                                "Today's usage budget is reached. Background work is paused until tomorrow; your own messages still run."
                            };
                            let _ = agent.autonomous_say(line, "safety", None, None).await;
                        }
                        let events = prov.drain_key_out_events();
                        if !events.is_empty() {
                            let _ = agent.say_key_out(events).await;
                        }
                        let _ = agent.tick_goals().await;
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

    eprintln!("[stick] stick up ({} {}, tg={tg_on}, app_api={})", buildinfo::version(), buildinfo::sha(), cfg.app_api);
    let res = if tg_on {
        agent.run_until(shutdown).await.map_err(|e| e.to_string())
    } else {
        shutdown.notified().await;
        Ok(())
    };
    if let Some(api) = app_api_arc {
        api.stop();
    }
    drop(app_handle);
    drop(loop_handles);
    agent.close_mcp().await;

    rollup::flush(store.as_ref());
    let exit_now = clock.now_unix();
    let _ = store.kv_set("clean_exit_ts", &format!("{exit_now}"));
    let _ = store.kv_set("prev_exit", "clean");
    crashnote::write_clean(&cfg.data_dir, "shutdown", exit_now);
    let _ = std::fs::remove_file(cfg.data_dir.join("stick.pid"));
    buildinfo::remove_running_build(&cfg.data_dir);
    dirlock::release(dir_lock);
    res
}

#[cfg(test)]
mod night_tests {
    use super::*;

    #[test]
    fn the_night_pass_runs_once_a_day_after_three() {
        let dir = std::env::temp_dir().join(format!("stick-night-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let store = SqliteStore::open(&dir).unwrap();
        // Sunday 2026-12-27, 01:00 and then 04:00 UTC.
        let one = 1_798_333_200.0;
        assert_eq!(night_due(&store, "UTC", one), None, "too early");
        assert_eq!(night_due(&store, "UTC", one + 3.0 * 3600.0), Some(("2026-12-27".to_string(), true)));
        assert_eq!(night_due(&store, "UTC", one + 5.0 * 3600.0), None, "already done");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
