//! Conversational first-run setup and single-step repair mirroring
//! `backend/stick/firstrun.py` (VISION V76).
//!
//! Asks one plain-word question at a time for only what cannot be inferred,
//! writes each answer directly to `setup.json`, `config.yaml`, and 0600 key
//! files, never echoes secrets back, and resumes across restarts.

use serde_json::{json, Map, Value};
use std::fs;
use std::path::{Path, PathBuf};
use stick_core::atomicwrite::{atomic_write_bytes_mode, atomic_write_text};
use stick_core::env::MapEnv;
use stick_core::{tz, Config};
use stick_safety::redact;

pub const STATE_FILE: &str = "setup.json";
pub const KEY_FILE: &str = "provider_env.json";
pub const REPAIR_KEYS: &[&str] = &["name", "timezone", "quiet", "approval", "provider"];

pub fn provider_preset(name: &str) -> Option<(&'static str, &'static str, &'static str)> {
    match name {
        "openrouter" => Some((
            "https://openrouter.ai/api/v1",
            "nvidia/nemotron-3-nano-30b-a3b:free",
            "OPENROUTER_API_KEY",
        )),
        "nvidia" => Some((
            "https://integrate.api.nvidia.com/v1",
            "nvidia/nemotron-3-nano-30b-a3b",
            "NVIDIA_API_KEY",
        )),
        "groq" => Some((
            "https://api.groq.com/openai/v1",
            "llama-3.3-70b-versatile",
            "GROQ_API_KEY",
        )),
        "zai" => Some((
            "https://api.z.ai/api/paas/v4",
            "glm-4.5-flash",
            "ZAI_API_KEY",
        )),
        _ => None,
    }
}

/// The extra provider line setup writes: NIM thinking models take "none" for
/// the small calls, which otherwise think their whole answer away.
fn preset_levels(name: &str) -> &'static str {
    if name == "nvidia" {
        "    reasoning_levels: [none, low, medium, high]\n"
    } else {
        ""
    }
}

pub fn load(data_dir: &Path) -> Map<String, Value> {
    fs::read_to_string(data_dir.join(STATE_FILE))
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

pub fn save(data_dir: &Path, st: &Map<String, Value>) -> std::io::Result<()> {
    let body = serde_json::to_string(st).unwrap_or_else(|_| "{}".to_string());
    atomic_write_text(&data_dir.join(STATE_FILE), &body)
}

pub fn is_active(data_dir: &Path) -> bool {
    let st = load(data_dir);
    let repair = st.get("repair").and_then(Value::as_bool).unwrap_or(false);
    let done = st.get("done").and_then(Value::as_bool).unwrap_or(false);
    repair || !done
}

pub fn box_timezone() -> String {
    if let Ok(z) = fs::read_to_string("/etc/timezone") {
        let t = z.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    std::env::var("TZ").unwrap_or_default().trim().to_string()
}

fn host_timezone() -> String {
    let b = box_timezone();
    if b.is_empty() {
        "Asia/Calcutta".to_string()
    } else {
        b
    }
}

fn save_provider_key(data_dir: &Path, env_name: &str, value: &str) -> std::io::Result<()> {
    let path = data_dir.join(KEY_FILE);
    let mut map = fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    map.insert(env_name.to_string(), json!(value));
    let body = serde_json::to_string_pretty(&Value::Object(map)).unwrap_or_default();
    atomic_write_bytes_mode(&path, body.as_bytes(), Some(0o600))
}

fn save_tg_token(data_dir: &Path, token: &str) -> std::io::Result<()> {
    atomic_write_bytes_mode(
        &data_dir.join("telegram_token"),
        token.trim().as_bytes(),
        Some(0o600),
    )
}

fn config_path(data_dir: &Path, cfg_path: Option<&Path>) -> PathBuf {
    match cfg_path {
        Some(p) => p.to_path_buf(),
        None => data_dir
            .parent()
            .unwrap_or(data_dir)
            .join("config.yaml"),
    }
}

fn keeps_config(st: &Map<String, Value>) -> bool {
    st.get("keep_config").and_then(Value::as_bool).unwrap_or(false)
}

/// Setup state for an owner who has just paired: who he is, the channel and
/// its token are known, and so is the model when one is usable. The installed
/// config stays as it is; the answers are laid over it at every start.
pub fn seed_paired(data_dir: &Path, owner: i64, provider_ready: bool) -> std::io::Result<()> {
    let mut st = load(data_dir);
    st.insert("keep_config".to_string(), json!(true));
    st.remove("greeted");
    st.insert("allowed_users".to_string(), json!([owner]));
    st.insert("channel".to_string(), json!("telegram"));
    st.insert("tg_token_saved".to_string(), json!(true));
    if provider_ready {
        st.entry("provider").or_insert(json!("configured"));
        st.insert("key_saved".to_string(), json!(true));
    }
    save(data_dir, &st)
}

/// The first questions of a paired owner are still being asked.
pub fn pending_after_pairing(data_dir: &Path) -> bool {
    keeps_config(&load(data_dir)) && is_active(data_dir)
}

/// Lay the paired owner's answers over the config. A line the config states
/// itself wins.
pub fn apply_answers(data_dir: &Path, cfg: &mut Config) {
    let st = load(data_dir);
    if !keeps_config(&st) {
        return;
    }
    let written = cfg
        .loaded_from
        .as_ref()
        .and_then(|p| fs::read_to_string(p).ok())
        .unwrap_or_default();
    let stated = |key: &str| {
        written.lines().any(|l| l.starts_with(&format!("{key}:"))) || written.contains(&format!("\"{key}\""))
    };
    if let Some(z) = st.get("timezone").and_then(Value::as_str) {
        if !stated("timezone") {
            cfg.timezone = z.to_string();
        }
    }
    let hour = |key: &str| st.get(key).and_then(Value::as_u64).filter(|h| *h <= 23);
    if let (Some(a), Some(b)) = (hour("quiet_start"), hour("quiet_end")) {
        if !stated("quiet_start") && !stated("quiet_end") {
            cfg.quiet_start = a as u8;
            cfg.quiet_end = b as u8;
        }
    }
    if let Some(mode) = st.get("approval_mode").and_then(Value::as_str) {
        if !stated("approval_mode") {
            cfg.approval_mode = mode.to_string();
        }
    }
    let chosen = st.get("provider").and_then(Value::as_str).unwrap_or("");
    if let Some((base, model, env)) = provider_preset(chosen) {
        if !cfg.providers.iter().any(|p| p.api_key_env == env) {
            let entry = format!(
                "services:\n  app_api: true\nproviders:\n  - name: {chosen}\n    base_url: {base}\n    api_key_env: {env}\n    model: {model}\n{}",
                preset_levels(chosen)
            );
            if let Ok(parsed) = Config::parse_str(&entry, false, &MapEnv::default()) {
                cfg.providers.extend(parsed.providers);
            }
        }
    }
}

fn write_config(path: &Path, st: &Map<String, Value>, data_dir: &Path) -> std::io::Result<()> {
    if keeps_config(st) {
        return Ok(());
    }
    let channel = st.get("channel").and_then(Value::as_str).unwrap_or("app");
    let tz_val = st
        .get("timezone")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
        .unwrap_or_else(host_timezone);
    let allowed: Vec<String> = st
        .get("allowed_users")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(|v| v.as_i64().map(|n| n.to_string())).collect())
        .unwrap_or_default();
    let qs = st.get("quiet_start").and_then(Value::as_u64).unwrap_or(23);
    let qe = st.get("quiet_end").and_then(Value::as_u64).unwrap_or(7);
    let owner_name = st.get("name").and_then(Value::as_str).unwrap_or("");
    let approval = st
        .get("approval_mode")
        .and_then(Value::as_str)
        .unwrap_or("smart");

    let mut lines = vec![
        "# written by Stick first-run setup".to_string(),
        "paths:".to_string(),
        format!("  data: {}", data_dir.display()),
        "deployment: \"a VPS (set up from chat)\"".to_string(),
        format!("timezone: {tz_val}"),
        "telegram:".to_string(),
        format!("  enabled: {}", if channel == "telegram" { "true" } else { "false" }),
        "  token_env: STICK_TG_TOKEN".to_string(),
        format!("  allowed_users: [{}]", allowed.join(", ")),
        "services:".to_string(),
        format!("  app_api: {}", if channel == "app" { "true" } else { "false" }),
        format!("quiet_start: {qs}"),
        format!("quiet_end: {qe}"),
        format!("name: \"{owner_name}\""),
        format!("approval_mode: {approval}"),
        "providers:".to_string(),
    ];
    if let Some(prov_name) = st.get("provider").and_then(Value::as_str) {
        if let Some((base, model, env)) = provider_preset(prov_name) {
            lines.push(format!("  - name: {prov_name}"));
            lines.push(format!("    base_url: {base}"));
            lines.push(format!("    api_key_env: {env}"));
            lines.push(format!("    model: {model}"));
            let levels = preset_levels(prov_name);
            if !levels.is_empty() {
                lines.push(levels.trim_end().to_string());
            }
        }
    }
    atomic_write_bytes_mode(path, format!("{}\n", lines.join("\n")).as_bytes(), Some(0o600))
}

fn looks_like_api_key(t: &str) -> bool {
    t.len() >= 20
        && !t.chars().any(char::is_whitespace)
        && t.chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
}

fn parse_quiet(text: &str) -> Option<(u8, u8)> {
    let low = text.trim().to_ascii_lowercase();
    if matches!(low.as_str(), "none" | "no" | "never" | "off") {
        return Some((0, 0));
    }
    let cleaned = low.replace(' ', "");
    for sep in ["-", "to", "until"] {
        if let Some((a, b)) = cleaned.split_once(sep) {
            let x: u8 = a.parse().ok()?;
            let y: u8 = b.parse().ok()?;
            if x <= 23 && y <= 23 {
                return Some((x, y));
            }
            return None;
        }
    }
    None
}

fn technical_pending(st: &Map<String, Value>) -> bool {
    !st.contains_key("allowed_users")
        || st.get("provider").and_then(Value::as_str).unwrap_or("").is_empty()
        || !st.get("key_saved").and_then(Value::as_bool).unwrap_or(false)
        || st.get("channel").and_then(Value::as_str).unwrap_or("").is_empty()
        || (st.get("channel").and_then(Value::as_str) == Some("telegram")
            && !st
                .get("tg_token_saved")
                .and_then(Value::as_bool)
                .unwrap_or(false))
}

fn personal_next(st: &Map<String, Value>) -> Option<(&'static str, String)> {
    if !st.contains_key("name") {
        return Some(("name", "What should I call you?".to_string()));
    }
    if !st.contains_key("timezone") {
        let b = box_timezone();
        let guess = host_timezone();
        let q = if !b.is_empty() {
            format!("Which timezone are you in? This box says {b}; say \"ok\" to keep it, or give an IANA name like Asia/Calcutta or America/New_York.")
        } else {
            format!("Which timezone are you in? I could not read one from this box; I would assume {guess} - say \"ok\" to keep that, or give an IANA name like Asia/Calcutta or America/New_York.")
        };
        return Some(("timezone", q));
    }
    if !(st.contains_key("quiet_start") && st.contains_key("quiet_end")) {
        return Some((
            "quiet",
            "When should I stay quiet? Hours like 23-7, \"none\" to never hold a message, or \"ok\" for 23-7.".to_string(),
        ));
    }
    if !st.contains_key("approval_mode") {
        return Some((
            "approval",
            "How much should I ask before I act? \"smart\" asks for the risky things, \"manual\" for everything, \"off\" for nothing.".to_string(),
        ));
    }
    None
}

pub fn question(st: &Map<String, Value>) -> String {
    if !st.contains_key("allowed_users") {
        return "First run. One question at a time.\nWho may talk to this Stick? Send your numeric Telegram user id, or say \"app\" if only the phone app will use it.".to_string();
    }
    if st.get("provider").and_then(Value::as_str).unwrap_or("").is_empty() {
        return "Which model provider? groq, nvidia, openrouter, zai. (Free tiers all work.)".to_string();
    }
    if !st.get("key_saved").and_then(Value::as_bool).unwrap_or(false) {
        let p = st.get("provider").and_then(Value::as_str).unwrap_or("your provider");
        return format!("Paste the API key for {p}. It goes straight into the key store, mode 0600, and I will never repeat it back to you.");
    }
    if st.get("channel").and_then(Value::as_str).unwrap_or("").is_empty() {
        return "How will you talk to it: \"telegram\" (I need a bot token from @BotFather) or \"app\" (the phone app on loopback)?".to_string();
    }
    if st.get("channel").and_then(Value::as_str) == Some("telegram")
        && !st.get("tg_token_saved").and_then(Value::as_bool).unwrap_or(false)
    {
        return "Now paste the bot token @BotFather gave you.".to_string();
    }
    personal_next(st).map(|(_, q)| q).unwrap_or_default()
}

pub fn opening(data_dir: &Path) -> String {
    let mut st = load(data_dir);
    if st.get("greeted").and_then(Value::as_bool).unwrap_or(false) {
        return question(&st);
    }
    st.insert("greeted".to_string(), json!(true));
    let _ = save(data_dir, &st);
    format!(
        "I am not set up yet, so let us do that now - a few short questions.\n{}",
        question(&st)
    )
}

pub fn repair_start(data_dir: &Path, steps: &[&str]) -> String {
    let mut st = load(data_dir);
    let ask: Vec<Value> = steps
        .iter()
        .copied()
        .filter(|k| REPAIR_KEYS.contains(k))
        .map(|k| json!(k))
        .collect();
    let final_ask = if ask.is_empty() {
        REPAIR_KEYS.iter().map(|k| json!(k)).collect()
    } else {
        ask
    };
    st.insert("repair".to_string(), json!(true));
    st.insert("repair_ask".to_string(), Value::Array(final_ask));
    st.insert("repair_done".to_string(), json!([]));
    st.insert("repair_changed".to_string(), json!([]));
    let _ = save(data_dir, &st);
    format!("{}\n{}", repair_status(&st), repair_question(&st))
}

pub fn repair_status(st: &Map<String, Value>) -> String {
    let name = st.get("name").and_then(Value::as_str).unwrap_or("not set");
    let tz_s = st.get("timezone").and_then(Value::as_str).unwrap_or("not set");
    let quiet = match (
        st.get("quiet_start").and_then(Value::as_u64),
        st.get("quiet_end").and_then(Value::as_u64),
    ) {
        (Some(a), Some(b)) if a == b => "quiet none".to_string(),
        (Some(a), Some(b)) => format!("quiet {a}-{b}"),
        _ => "quiet not set".to_string(),
    };
    let approval = st.get("approval_mode").and_then(Value::as_str).unwrap_or("not set");
    let provider = st.get("provider").and_then(Value::as_str).unwrap_or("not set");
    let key = if st.get("key_saved").and_then(Value::as_bool).unwrap_or(false) {
        "key set"
    } else {
        "key not set"
    };
    let channel = st.get("channel").and_then(Value::as_str).unwrap_or("not set");
    format!("Setup: name {name}, timezone {tz_s}, {quiet}, approval {approval}, provider {provider}, {key}, channel {channel}.")
}

fn repair_question(st: &Map<String, Value>) -> String {
    let done: Vec<String> = st
        .get("repair_done")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_default();
    let ask: Vec<String> = st
        .get("repair_ask")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_else(|| REPAIR_KEYS.iter().map(|s| (*s).to_string()).collect());
    let Some(key) = ask.into_iter().find(|k| !done.contains(k)) else {
        return String::new();
    };
    let cur = match key.as_str() {
        "name" => st.get("name").and_then(Value::as_str).unwrap_or("not set").to_string(),
        "timezone" => st.get("timezone").and_then(Value::as_str).unwrap_or("not set").to_string(),
        "quiet" => match (
            st.get("quiet_start").and_then(Value::as_u64),
            st.get("quiet_end").and_then(Value::as_u64),
        ) {
            (Some(a), Some(b)) if a == b => "none".to_string(),
            (Some(a), Some(b)) => format!("{a}-{b}"),
            _ => "not set".to_string(),
        },
        "approval" => st.get("approval_mode").and_then(Value::as_str).unwrap_or("not set").to_string(),
        "key" => if st.get("key_saved").and_then(Value::as_bool).unwrap_or(false) { "set" } else { "not set" }.to_string(),
        _ => st.get("provider").and_then(Value::as_str).unwrap_or("not set").to_string(),
    };
    format!("{key}: currently {cur}. Say a new answer, or \"ok\" to keep it.")
}

/// Process one plain-word setup/repair reply and return `(reply, finished)`.
pub fn turn(data_dir: &Path, cfg_path: Option<&Path>, text: &str) -> (String, bool) {
    let mut st = load(data_dir);
    let t = text.trim();
    let low = t.to_ascii_lowercase();
    let target_cfg = config_path(data_dir, cfg_path);

    if st.get("repair").and_then(Value::as_bool).unwrap_or(false) {
        return repair_turn(data_dir, &target_cfg, &mut st, t, &low);
    }

    let was_tech = technical_pending(&st);
    if !st.contains_key("allowed_users") {
        if matches!(low.as_str(), "app" | "the app" | "app only" | "no telegram") {
            st.insert("allowed_users".to_string(), json!([]));
            st.insert("channel".to_string(), json!("app"));
        } else {
            let ids: Vec<i64> = t
                .replace('+', "")
                .split(',')
                .filter_map(|p| {
                    let s = p.trim();
                    if !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()) {
                        s.parse::<i64>().ok()
                    } else {
                        None
                    }
                })
                .collect();
            if ids.is_empty() {
                return (
                    "That does not look like a Telegram user id (it is a number). Send the number, or say \"app\".".to_string(),
                    false,
                );
            }
            st.insert("allowed_users".to_string(), json!(ids));
        }
    } else if st.get("provider").and_then(Value::as_str).unwrap_or("").is_empty() {
        if provider_preset(&low).is_none() {
            return (
                "I can set up groq, nvidia, openrouter, zai. Which one?".to_string(),
                false,
            );
        }
        st.insert("provider".to_string(), json!(low));
    } else if !st.get("key_saved").and_then(Value::as_bool).unwrap_or(false) {
        if !looks_like_api_key(t) {
            return (
                format!(
                    "That is not the shape of an API key (one long token, no spaces). {}",
                    question(&st)
                ),
                false,
            );
        }
        let prov = st.get("provider").and_then(Value::as_str).unwrap_or("");
        let (_, _, env_name) = provider_preset(prov).unwrap();
        let _ = save_provider_key(data_dir, env_name, t);
        redact::register_secret(t);
        stick_core::redact::register_secret(t);
        st.insert("key_saved".to_string(), json!(true));
        st.insert("key_env".to_string(), json!(env_name));
        let _ = save(data_dir, &st);
        let _ = write_config(&target_cfg, &st, data_dir);
        return (
            format!(
                "Key saved to the key store (never to the config file, and I will not repeat it). {}",
                question(&st)
            ),
            false,
        );
    } else if st.get("channel").and_then(Value::as_str).unwrap_or("").is_empty() {
        if !matches!(low.as_str(), "telegram" | "app") {
            return ("Say \"telegram\" or \"app\".".to_string(), false);
        }
        st.insert("channel".to_string(), json!(low));
    } else if st.get("channel").and_then(Value::as_str) == Some("telegram")
        && !st.get("tg_token_saved").and_then(Value::as_bool).unwrap_or(false)
    {
        if !t.contains(':') || t.len() < 20 {
            return (
                "That does not look like a BotFather token (it has a colon).".to_string(),
                false,
            );
        }
        let _ = save_tg_token(data_dir, t);
        redact::register_secret(t);
        stick_core::redact::register_secret(t);
        st.insert("tg_token_saved".to_string(), json!(true));
    }

    if !was_tech {
        if let Some((key, _)) = personal_next(&st) {
            match key {
                "name" => {
                    if t.is_empty() {
                        return (format!("I need a name for that one. {}", question(&st)), false);
                    }
                    let short: String = t.chars().take(60).collect();
                    st.insert("name".to_string(), json!(short));
                }
                "timezone" => {
                    let cand = if matches!(low.as_str(), "ok" | "keep" | "default" | "") {
                        host_timezone()
                    } else {
                        t.to_string()
                    };
                    if !tz::is_valid_zone(&cand) {
                        return (tz_refusal(), false);
                    }
                    st.insert("timezone".to_string(), json!(cand));
                }
                "quiet" => {
                    let got = if matches!(low.as_str(), "ok" | "keep" | "default") {
                        Some((23, 7))
                    } else {
                        parse_quiet(t)
                    };
                    let Some((qs, qe)) = got else {
                        return (
                            "Give the hours like 23-7, or say \"none\" to never hold a message.".to_string(),
                            false,
                        );
                    };
                    st.insert("quiet_start".to_string(), json!(qs));
                    st.insert("quiet_end".to_string(), json!(qe));
                }
                "approval" => {
                    if !matches!(low.as_str(), "smart" | "manual" | "off") {
                        return ("Say \"smart\", \"manual\" or \"off\".".to_string(), false);
                    }
                    st.insert("approval_mode".to_string(), json!(low));
                }
                _ => {}
            }
        }
    }

    let _ = save(data_dir, &st);
    let _ = write_config(&target_cfg, &st, data_dir);
    let nxt = question(&st);
    if !nxt.is_empty() {
        return (nxt, false);
    }
    st.insert("done".to_string(), json!(true));
    let _ = save(data_dir, &st);
    (
        "Setup done. Say anything and I will answer for real.".to_string(),
        true,
    )
}

fn zones_readable() -> bool {
    // Check a real zoneinfo file rather than Etc/UTC (which tz.rs hardcodes).
    tz::is_valid_zone("Asia/Calcutta") || tz::is_valid_zone("America/New_York")
}

fn tz_refusal() -> String {
    if !zones_readable() {
        "This box has no time zone database, so I cannot check any zone name yet. Install the tzdata package, then tell me your timezone again.".to_string()
    } else {
        "I could not read that as a timezone. Try an IANA name like Asia/Calcutta.".to_string()
    }
}

fn repair_turn(
    data_dir: &Path,
    target_cfg: &Path,
    st: &mut Map<String, Value>,
    t: &str,
    low: &str,
) -> (String, bool) {
    let mut done: Vec<String> = st
        .get("repair_done")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_default();
    let mut changed: Vec<String> = st
        .get("repair_changed")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_default();
    let mut ask: Vec<String> = st
        .get("repair_ask")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_else(|| REPAIR_KEYS.iter().map(|s| (*s).to_string()).collect());
    let Some(key) = ask.iter().find(|k| !done.contains(k)).cloned() else {
        st.insert("repair".to_string(), json!(false));
        let _ = save(data_dir, st);
        return ("Setup done. Say anything and I will answer for real.".to_string(), true);
    };
    let keep = matches!(low, "ok" | "keep" | "same" | "");
    if !keep {
        match key.as_str() {
            "name" => {
                let short: String = t.chars().take(60).collect();
                st.insert("name".to_string(), json!(short));
            }
            "timezone" => {
                if !tz::is_valid_zone(t) {
                    return (tz_refusal(), false);
                }
                st.insert("timezone".to_string(), json!(t));
            }
            "quiet" => {
                let Some((a, b)) = parse_quiet(t) else {
                    return (
                        "Give the hours like 23-7, or say \"none\" to never hold a message.".to_string(),
                        false,
                    );
                };
                st.insert("quiet_start".to_string(), json!(a));
                st.insert("quiet_end".to_string(), json!(b));
            }
            "approval" => {
                if !matches!(low, "smart" | "manual" | "off") {
                    return ("Say \"smart\", \"manual\" or \"off\".".to_string(), false);
                }
                st.insert("approval_mode".to_string(), json!(low));
            }
            "provider" => {
                if provider_preset(low).is_none() {
                    return (
                        "I can set up groq, nvidia, openrouter, zai. Which one?".to_string(),
                        false,
                    );
                }
                st.insert("provider".to_string(), json!(low));
                st.insert("key_saved".to_string(), json!(false));
                if !ask.iter().any(|k| k == "key") {
                    ask.push("key".to_string());
                    st.insert("repair_ask".to_string(), json!(ask));
                }
            }
            "key" => {
                if !looks_like_api_key(t) {
                    return (
                        format!("That is not the shape of an API key. {}", repair_question(st)),
                        false,
                    );
                }
                let prov = st.get("provider").and_then(Value::as_str).unwrap_or("");
                if let Some((_, _, env_name)) = provider_preset(prov) {
                    let _ = save_provider_key(data_dir, env_name, t);
                    redact::register_secret(t);
                    stick_core::redact::register_secret(t);
                    st.insert("key_saved".to_string(), json!(true));
                    st.insert("key_env".to_string(), json!(env_name));
                }
            }
            _ => {}
        }
        changed.push(key.clone());
    }
    done.push(key);
    st.insert("repair_done".to_string(), json!(done));
    st.insert("repair_changed".to_string(), json!(changed));
    let _ = save(data_dir, st);
    let nxt = repair_question(st);
    if !nxt.is_empty() {
        return (
            format!("{} {nxt}", if keep { "Kept." } else { "Changed." }),
            false,
        );
    }
    if !changed.is_empty() {
        let _ = write_config(target_cfg, st, data_dir);
    }
    st.insert("repair".to_string(), json!(false));
    st.insert("repair_ask".to_string(), json!([]));
    st.insert("repair_done".to_string(), json!([]));
    let summary = if changed.is_empty() {
        "Setup done.".to_string()
    } else {
        format!("Setup updated: {}.", changed.join(", "))
    };
    st.insert("repair_changed".to_string(), json!([]));
    let _ = save(data_dir, st);
    (
        format!("{summary} Say anything and I will answer for real."),
        true,
    )
}
