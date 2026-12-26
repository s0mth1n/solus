//! Settings written to their real homes (mirrors `backend/stick/settings.py`,
//! VISION V53 / rule 49). Every setting is either `"limit"` (safety limit) or
//! `"preference"` (owner preference); no arbitrary knobs belong here.

use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use stick_core::atomicwrite::atomic_write_text;
use stick_core::{Config, Store};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SettingKind {
    Limit,
    Preference,
}

impl SettingKind {
    pub fn as_str(self) -> &'static str {
        match self {
            SettingKind::Limit => "limit",
            SettingKind::Preference => "preference",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SettingHome {
    Yaml,
    Services,
    Store,
}

#[derive(Debug, Clone, Copy)]
pub struct SettingSpec {
    pub key: &'static str,
    pub what: &'static str,
    pub kind: SettingKind,
    pub home: SettingHome,
    pub restart: bool,
    pub ask: bool,
    pub bound: &'static str,
}

pub const SPECS: &[SettingSpec] = &[
    SettingSpec {
        key: "quiet_hours",
        what: "quiet hours",
        kind: SettingKind::Preference,
        home: SettingHome::Yaml,
        restart: false,
        ask: false,
        bound: "two whole hours 0-23, like 23-07",
    },
    SettingSpec {
        key: "voice",
        what: "voice replies",
        kind: SettingKind::Preference,
        home: SettingHome::Store,
        restart: false,
        ask: false,
        bound: "on, off or always",
    },
    SettingSpec {
        key: "brief",
        what: "the daily brief",
        kind: SettingKind::Preference,
        home: SettingHome::Store,
        restart: false,
        ask: false,
        bound: "on, off, or a time like 07:30",
    },
    SettingSpec {
        key: "unprompted",
        what: "the number of messages it starts on its own in a day",
        kind: SettingKind::Preference,
        home: SettingHome::Store,
        restart: false,
        ask: false,
        bound: "a whole number 0 or more, 0 for no ceiling",
    },
    SettingSpec {
        key: "model",
        what: "the chat model",
        kind: SettingKind::Preference,
        home: SettingHome::Store,
        restart: false,
        ask: false,
        bound: "a provider entry name from config.yaml",
    },
    SettingSpec {
        key: "cap",
        what: "the daily spend cap",
        kind: SettingKind::Limit,
        home: SettingHome::Store,
        restart: false,
        ask: false,
        bound: "a USD amount 0 or more (0 = no cap)",
    },
    SettingSpec {
        key: "shell",
        what: "the shell",
        kind: SettingKind::Limit,
        home: SettingHome::Services,
        restart: false,
        ask: true,
        bound: "on or off",
    },
    SettingSpec {
        key: "browser",
        what: "the browser",
        kind: SettingKind::Limit,
        home: SettingHome::Services,
        restart: true,
        ask: true,
        bound: "on or off",
    },
    SettingSpec {
        key: "whatsapp",
        what: "WhatsApp as a second door",
        kind: SettingKind::Limit,
        home: SettingHome::Services,
        restart: true,
        ask: true,
        bound: "on or off",
    },
    SettingSpec {
        key: "whatsapp_numbers",
        what: "who may talk to it on WhatsApp",
        kind: SettingKind::Limit,
        home: SettingHome::Services,
        restart: true,
        ask: true,
        bound: "phone numbers with country code, separated by commas",
    },
    SettingSpec {
        key: "allowlist",
        what: "who may talk to it",
        kind: SettingKind::Limit,
        home: SettingHome::Yaml,
        restart: true,
        ask: true,
        bound: "numeric Telegram user ids",
    },
];

pub fn find_spec(key: &str) -> Option<&'static SettingSpec> {
    SPECS.iter().find(|s| s.key == key)
}

fn services_path(cfg: &Config) -> PathBuf {
    cfg.data_dir.join("services.json")
}

fn load_services(cfg: &Config) -> serde_json::Map<String, Value> {
    fs::read_to_string(services_path(cfg))
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

/// The WhatsApp switch and numbers he set by chat, over what config.yaml says.
/// Applied at start: both take effect after a restart.
pub fn apply_saved_services(cfg: &mut Config) {
    let saved = load_services(cfg);
    if let Some(on) = saved.get("whatsapp").and_then(Value::as_bool) {
        cfg.whatsapp_on = on;
    }
    if let Some(list) = saved.get("whatsapp_numbers").and_then(Value::as_array) {
        cfg.whatsapp_allowed = list.iter().filter_map(Value::as_str).map(str::to_string).collect();
    }
}

pub fn current(cfg: &Config, store: &dyn Store, key: &str) -> Value {
    match key {
        "quiet_hours" => json!([cfg.quiet_start, cfg.quiet_end]),
        "voice" => json!(store
            .kv_get("voice_out")
            .ok()
            .flatten()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "on".to_string())),
        "brief" => {
            if store.kv_get("brief_on").ok().flatten().as_deref() == Some("0") {
                json!("off")
            } else {
                let at = store
                    .kv_get("brief_at")
                    .ok()
                    .flatten()
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| format!("{:02}:{:02}", cfg.brief_hour, cfg.brief_minute));
                json!(at)
            }
        }
        "unprompted" => {
            let n = store
                .kv_get("unprompted_per_day")
                .ok()
                .flatten()
                .and_then(|s| s.trim().parse::<i64>().ok())
                .unwrap_or(0)
                .max(0);
            json!(n)
        }
        "model" => {
            let m = store
                .kv_get("chat_settings")
                .ok()
                .flatten()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                .and_then(|v| v.get("model").and_then(Value::as_str).map(ToString::to_string))
                .unwrap_or_else(|| "auto".to_string());
            json!(m)
        }
        "cap" => {
            let usd = store
                .kv_get("usage_budget")
                .ok()
                .flatten()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                .and_then(|v| v.get("usd").and_then(Value::as_f64))
                .or_else(|| {
                    store
                        .kv_get("budget_usd")
                        .ok()
                        .flatten()
                        .and_then(|s| s.trim().parse::<f64>().ok())
                })
                .unwrap_or(0.0);
            json!(usd)
        }
        "shell" => {
            let sv = load_services(cfg);
            // Matches Python getattr(cfg, "shell_enabled", False); never conflate with shell_sandbox.
            let on = sv.get("shell").and_then(Value::as_bool).unwrap_or(false);
            json!(on)
        }
        "browser" => {
            let sv = load_services(cfg);
            let on = sv
                .get("browser")
                .and_then(Value::as_bool)
                .unwrap_or(cfg.browser_enabled);
            json!(on)
        }
        "allowlist" => json!(cfg.allowed_users),
        "whatsapp" => json!(load_services(cfg).get("whatsapp").and_then(Value::as_bool).unwrap_or(cfg.whatsapp_on)),
        "whatsapp_numbers" => load_services(cfg).get("whatsapp_numbers").cloned().unwrap_or_else(|| json!(cfg.whatsapp_allowed)),
        _ => Value::Null,
    }
}

pub fn show(key: &str, value: &Value) -> String {
    match key {
        "quiet_hours" => {
            if let Some(arr) = value.as_array() {
                if arr.len() == 2 {
                    let a = arr[0].as_u64().unwrap_or(0);
                    let b = arr[1].as_u64().unwrap_or(0);
                    return format!("{a:02}:00 to {b:02}:00");
                }
            }
            value.to_string()
        }
        "voice" | "brief" | "model" => value.as_str().unwrap_or("").to_string(),
        "cap" => {
            let f = value.as_f64().unwrap_or(0.0);
            if f > 0.0 {
                format!("${f:.2} a day")
            } else {
                "no cap".to_string()
            }
        }
        "unprompted" => {
            let n = value.as_i64().unwrap_or(0);
            if n > 0 {
                format!("{n} a day")
            } else {
                "no ceiling".to_string()
            }
        }
        "allowlist" => {
            let ids: Vec<String> = value
                .as_array()
                .map(|a| a.iter().filter_map(|v| v.as_i64().map(|n| n.to_string())).collect())
                .unwrap_or_default();
            if ids.is_empty() {
                "nobody".to_string()
            } else {
                ids.join(", ")
            }
        }
        "whatsapp_numbers" => {
            let numbers: Vec<&str> = value.as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
            if numbers.is_empty() {
                "nobody".to_string()
            } else {
                numbers.join(", ")
            }
        }
        _ => {
            if value.as_bool().unwrap_or(false) {
                "on".to_string()
            } else {
                "off".to_string()
            }
        }
    }
}

pub fn listing(cfg: &Config, store: &dyn Store) -> Vec<Value> {
    SPECS
        .iter()
        .map(|s| {
            let cur = current(cfg, store, s.key);
            json!({
                "key": s.key,
                "what": s.what,
                "kind": s.kind.as_str(),
                "value": show(s.key, &cur),
                "takes": s.bound,
            })
        })
        .collect()
}

pub fn parse_on_off(raw: &str) -> Option<bool> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "on" | "true" | "yes" | "1" | "enable" | "enabled" => Some(true),
        "off" | "false" | "no" | "0" | "disable" | "disabled" => Some(false),
        _ => None,
    }
}

fn parse_hours(raw: &str) -> Option<(u8, u8)> {
    let cleaned = raw.replace(' ', "").to_ascii_lowercase();
    for sep in ["-", "to", ".."] {
        if let Some((a, b)) = cleaned.split_once(sep) {
            let lo: u8 = a.parse().ok()?;
            let hi: u8 = b.parse().ok()?;
            if lo <= 23 && hi <= 23 {
                return Some((lo, hi));
            }
            return None;
        }
    }
    None
}

pub fn count_from_words(raw: &str) -> Option<u64> {
    let mut v = raw.trim().to_ascii_lowercase().replace("/day", " ");
    for phrase in [
        "a day", "per day", "daily", "messages", "message", "times", "max", "ceiling", "cap",
    ] {
        v = v.replace(phrase, " ");
    }
    let words: Vec<&str> = v
        .split(|c: char| c.is_whitespace() || matches!(c, '.' | '!'))
        .filter(|w| !w.is_empty() && *w != "a")
        .collect();
    if words.len() != 1 {
        return None;
    }
    let w = words[0];
    match w {
        "none" | "no" | "off" | "zero" | "never" => Some(0),
        "one" => Some(1),
        "two" => Some(2),
        "three" => Some(3),
        "four" => Some(4),
        "five" => Some(5),
        "six" => Some(6),
        "seven" => Some(7),
        "eight" => Some(8),
        "nine" => Some(9),
        "ten" => Some(10),
        "twelve" => Some(12),
        "fifteen" => Some(15),
        "twenty" => Some(20),
        _ if w.bytes().all(|b| b.is_ascii_digit()) => w.parse::<u64>().ok(),
        _ => None,
    }
}

pub fn parse(cfg: &Config, key: &str, raw: &str) -> Result<Value, String> {
    let spec = find_spec(key).ok_or_else(|| format!("unknown setting '{key}'"))?;
    match key {
        "quiet_hours" => {
            let (lo, hi) = parse_hours(raw)
                .ok_or_else(|| format!("quiet hours take {}", spec.bound))?;
            Ok(json!([lo, hi]))
        }
        "voice" => {
            let v = raw.trim().to_ascii_lowercase();
            if !matches!(v.as_str(), "on" | "off" | "always") {
                return Err(format!("voice takes {}", spec.bound));
            }
            Ok(json!(v))
        }
        "brief" => {
            let v = raw.trim().to_ascii_lowercase();
            if matches!(v.as_str(), "on" | "off") {
                return Ok(json!(v));
            }
            let (h, m) = stick_core::dates::parse_clock_hm(&v)
                .ok_or_else(|| format!("the daily brief takes {}", spec.bound))?;
            Ok(json!(format!("{h:02}:{m:02}")))
        }
        "whatsapp_numbers" => {
            let mut numbers: Vec<String> = Vec::new();
            for part in raw.split([',', ';']).map(str::trim).filter(|p| !p.is_empty()) {
                let digits: String = part.chars().filter(|c| !matches!(c, '+' | ' ' | '-' | '(' | ')')).collect();
                if !(8..=15).contains(&digits.len()) || !digits.bytes().all(|b| b.is_ascii_digit()) {
                    return Err(format!("{part:?} is not a phone number; this takes {}", spec.bound));
                }
                if !numbers.contains(&digits) {
                    numbers.push(digits);
                }
            }
            Ok(json!(numbers))
        }
        "shell" | "browser" | "whatsapp" => {
            let on = parse_on_off(raw).ok_or_else(|| format!("{key} takes {}", spec.bound))?;
            Ok(json!(on))
        }
        "model" => {
            let v = raw.trim();
            let names: Vec<&str> = cfg.providers.iter().map(|p| p.name.as_str()).collect();
            if !names.contains(&v) {
                return Err(format!(
                    "{v:?} is not a provider entry; I have: {}",
                    names.join(", ")
                ));
            }
            Ok(json!(v))
        }
        "cap" => {
            let clean = raw.replace('$', "");
            let v: f64 = clean
                .trim()
                .parse()
                .map_err(|_| format!("the cap takes {}", spec.bound))?;
            if !v.is_finite() || v < 0.0 {
                return Err(format!("the cap takes {}", spec.bound));
            }
            Ok(json!(v))
        }
        "unprompted" => {
            let n = count_from_words(raw)
                .ok_or_else(|| format!("the ceiling takes {}", spec.bound))?;
            Ok(json!(n))
        }
        "allowlist" => {
            let mut ids: Vec<i64> = Vec::new();
            for part in raw.replace('+', "").split(',') {
                let p = part.trim();
                if p.is_empty() {
                    continue;
                }
                if !p.bytes().all(|b| b.is_ascii_digit()) {
                    return Err(format!(
                        "{p:?} is not a Telegram user id; the allowlist takes {}",
                        spec.bound
                    ));
                }
                let id: i64 = p
                    .parse()
                    .map_err(|_| format!("the allowlist takes {}", spec.bound))?;
                if !ids.contains(&id) {
                    ids.push(id);
                }
            }
            if ids.is_empty() {
                return Err("the allowlist takes at least one id".to_string());
            }
            ids.sort();
            Ok(json!(ids))
        }
        _ => Err(format!("unknown setting '{key}'")),
    }
}

/// Return an approval-card sentence only when the change widens what Stick can do.
pub fn card_for(key: &str, before: &Value, new_val: &Value) -> Option<String> {
    let spec = find_spec(key)?;
    if !spec.ask {
        return None;
    }
    if key == "whatsapp_numbers" {
        let held: Vec<&str> = before.as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
        let added: Vec<&str> = new_val
            .as_array()
            .map(|a| a.iter().filter_map(Value::as_str).filter(|n| !held.contains(n)).collect())
            .unwrap_or_default();
        return (!added.is_empty()).then(|| format!("allow {} to talk to me on WhatsApp (it was {})", added.join(", "), show(key, before)));
    }
    if matches!(key, "shell" | "browser" | "whatsapp") {
        if new_val.as_bool() == Some(true) && before.as_bool() != Some(true) {
            return Some(format!("turn {} on (it was off)", spec.what));
        }
        return None;
    }
    if key == "allowlist" {
        let old_ids: Vec<i64> = before
            .as_array()
            .map(|a| a.iter().filter_map(Value::as_i64).collect())
            .unwrap_or_default();
        let new_ids: Vec<i64> = new_val
            .as_array()
            .map(|a| a.iter().filter_map(Value::as_i64).collect())
            .unwrap_or_default();
        let added: Vec<String> = new_ids
            .into_iter()
            .filter(|id| !old_ids.contains(id))
            .map(|id| id.to_string())
            .collect();
        if !added.is_empty() {
            return Some(format!(
                "allow {} to talk to me (the allowlist was {})",
                added.join(", "),
                show(key, before)
            ));
        }
    }
    None
}

fn patch_top_scalar(text: &str, key: &str, value: &str) -> Option<String> {
    let pfx = format!("{key}:");
    let mut found = false;
    let mut out = Vec::new();
    for line in text.lines() {
        if !found && line.starts_with(&pfx) {
            let rest = &line[pfx.len()..];
            let comment = rest
                .find('#')
                .map(|i| format!(" {}", &rest[i..]))
                .unwrap_or_default();
            out.push(format!("{key}: {value}{comment}"));
            found = true;
        } else {
            out.push(line.to_string());
        }
    }
    if found {
        let mut s = out.join("\n");
        if text.ends_with('\n') {
            s.push('\n');
        }
        Some(s)
    } else {
        None
    }
}

/// A setting left at its default has no line yet: add one. A line written some
/// other way is left alone rather than given a second key.
fn add_top_scalar(text: &str, key: &str, value: u64) -> Option<String> {
    let value = value.to_string();
    patch_top_scalar(text, key, &value).or_else(|| {
        (!text.contains(key) && !text.trim_start().starts_with('{')).then(|| {
            let gap = if text.is_empty() || text.ends_with('\n') { "" } else { "\n" };
            format!("{text}{gap}{key}: {value}\n")
        })
    })
}

fn patch_section_list(text: &str, section: &str, key: &str, items: &[String]) -> Option<String> {
    let lines: Vec<&str> = text.lines().collect();
    let sec_hdr = format!("{section}:");
    let si = lines.iter().position(|ln| {
        let trimmed = ln.trim_end();
        trimmed == sec_hdr || (trimmed.starts_with(&sec_hdr) && trimmed[sec_hdr.len()..].trim_start().starts_with('#'))
    })?;
    let mut indent = 0usize;
    for ln in &lines[si + 1..] {
        let t = ln.trim();
        if t.is_empty() || t.starts_with('#') {
            continue;
        }
        indent = ln.len() - ln.trim_start().len();
        break;
    }
    if indent == 0 {
        return None;
    }
    let key_pfx = format!("{}{key}:", " ".repeat(indent));
    let mut out: Vec<String> = lines.iter().map(|s| (*s).to_string()).collect();
    let mut changed = false;
    for line in out.iter_mut().skip(si + 1) {
        let t = line.trim();
        if !t.is_empty() && !t.starts_with('#') && line.len() - line.trim_start().len() == 0 {
            break;
        }
        if line.starts_with(&key_pfx) {
            let tail = &line[key_pfx.len()..];
            let comment = tail
                .find('#')
                .map(|i| format!("  {}", &tail[i..]))
                .unwrap_or_default();
            *line = format!("{key_pfx} [{}]{comment}", items.join(", "));
            changed = true;
            break;
        }
    }
    if changed {
        let mut s = out.join("\n");
        if text.ends_with('\n') {
            s.push('\n');
        }
        Some(s)
    } else {
        None
    }
}

pub fn apply(cfg: &mut Config, store: &dyn Store, key: &str, raw_value: &str) -> Result<Value, String> {
    let Some(spec) = find_spec(key) else {
        let names: Vec<&str> = SPECS.iter().map(|s| s.key).collect();
        return Err(format!(
            "unknown setting '{key}'; I can change: {}",
            names.join(", ")
        ));
    };
    let before = current(cfg, store, key);
    let new_val = parse(cfg, key, raw_value)?;
    if new_val == before {
        return Ok(json!({
            "ok": true,
            "old": before,
            "new": new_val,
            "restart": false,
            "line": format!("{} is already {}.", cap_first(spec.what), show(key, &new_val)),
        }));
    }
    match spec.home {
        SettingHome::Yaml => {
            let path: &Path = cfg
                .loaded_from
                .as_deref()
                .ok_or_else(|| "this instance has no config file path, so I did not change anything".to_string())?;
            let text = fs::read_to_string(path).map_err(|e| {
                format!("the config file could not be read ({e}), so I did not change anything")
            })?;
            let updated = if key == "quiet_hours" {
                let arr = new_val.as_array().unwrap();
                let a = arr[0].as_u64().unwrap();
                let b = arr[1].as_u64().unwrap();
                add_top_scalar(&text, "quiet_start", a)
                    .and_then(|t| add_top_scalar(&t, "quiet_end", b))
            } else {
                let items: Vec<String> = new_val
                    .as_array()
                    .unwrap()
                    .iter()
                    .filter_map(|v| v.as_i64().map(|n| n.to_string()))
                    .collect();
                patch_section_list(&text, "telegram", "allowed_users", &items)
            }
            .ok_or_else(|| {
                "I read the config file and could not find the line for that setting, so I did not change anything"
                    .to_string()
            })?;
            atomic_write_text(path, &updated).map_err(|e| format!("failed to write config: {e}"))?;
        }
        SettingHome::Services => {
            let mut sv = load_services(cfg);
            sv.insert(key.to_string(), new_val.clone());
            let body = serde_json::to_string_pretty(&Value::Object(sv)).unwrap_or_default();
            atomic_write_text(&services_path(cfg), &body)
                .map_err(|e| format!("failed to save services.json: {e}"))?;
            if key == "browser" {
                cfg.browser_enabled = new_val.as_bool().unwrap_or(false);
            }
        }
        SettingHome::Store => match key {
            "voice" => {
                let _ = store.kv_set("voice_out", new_val.as_str().unwrap_or("on"));
            }
            "brief" => {
                let v = new_val.as_str().unwrap_or("on");
                let _ = store.kv_set("brief_on", if v == "off" { "0" } else { "1" });
                if !matches!(v, "on" | "off") {
                    if let Some((h, m)) = stick_core::dates::parse_clock_hm(v) {
                        cfg.brief_hour = h as u8;
                        cfg.brief_minute = m as u8;
                        let _ = store.kv_set("brief_at", v);
                    }
                }
                let _ = store.kv_set("brief_last", "");
            }
            "model" => {
                let mut obj = store
                    .kv_get("chat_settings")
                    .ok()
                    .flatten()
                    .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                    .and_then(|v| v.as_object().cloned())
                    .unwrap_or_default();
                obj.insert("model".to_string(), new_val.clone());
                let _ = store.kv_set("chat_settings", &Value::Object(obj).to_string());
            }
            "cap" => {
                let usd = new_val.as_f64().unwrap_or(0.0);
                let _ = store.kv_set("budget_usd", &usd.to_string());
                let mut cur = store
                    .kv_get("usage_budget")
                    .ok()
                    .flatten()
                    .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                    .and_then(|v| v.as_object().cloned())
                    .unwrap_or_default();
                cur.insert("usd".to_string(), json!(usd));
                cur.entry("tokens".to_string()).or_insert_with(|| json!(0));
                let _ = store.kv_set("usage_budget", &Value::Object(cur).to_string());
            }
            "unprompted" => {
                let n = new_val.as_u64().unwrap_or(0);
                let _ = store.kv_set("unprompted_per_day", &n.to_string());
            }
            _ => {}
        },
    }
    if key == "quiet_hours" {
        let arr = new_val.as_array().unwrap();
        cfg.quiet_start = arr[0].as_u64().unwrap() as u8;
        cfg.quiet_end = arr[1].as_u64().unwrap() as u8;
        let _ = store.kv_set("quiet_hours", &new_val.to_string());
    }
    if key == "allowlist" {
        cfg.allowed_users = new_val
            .as_array()
            .unwrap()
            .iter()
            .filter_map(Value::as_i64)
            .collect();
    }
    let _ = store.kv_set(
        "last_setting_change",
        &json!({ "key": key, "old": before, "new": new_val }).to_string(),
    );
    let mut line = format!(
        "{} is now {} (it was {}).",
        cap_first(spec.what),
        show(key, &new_val),
        show(key, &before)
    );
    if spec.restart {
        line.push_str(" It takes effect after a restart.");
    }
    if key == "whatsapp" && new_val.as_bool() == Some(true) {
        line.push_str(" Its four STICK_WA_ keys go on the server (WHATSAPP.md); I never take them in chat.");
    }
    Ok(json!({
        "ok": true,
        "old": before,
        "new": new_val,
        "restart": spec.restart,
        "line": line,
    }))
}

pub fn undo(cfg: &mut Config, store: &dyn Store) -> Result<Value, String> {
    let raw = store
        .kv_get("last_setting_change")
        .ok()
        .flatten()
        .ok_or_else(|| "nothing to undo".to_string())?;
    let obj: Value = serde_json::from_str(&raw).map_err(|_| "nothing to undo".to_string())?;
    let key = obj
        .get("key")
        .and_then(Value::as_str)
        .ok_or_else(|| "that change is not readable".to_string())?;
    let old = obj
        .get("old")
        .ok_or_else(|| "that change is not readable".to_string())?;
    let as_raw = match key {
        "quiet_hours" => {
            let a = old.as_array().ok_or("bad saved hours")?;
            format!("{}-{}", a[0].as_u64().unwrap_or(23), a[1].as_u64().unwrap_or(7))
        }
        "allowlist" => old
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_i64().map(|n| n.to_string()))
                    .collect::<Vec<_>>()
                    .join(",")
            })
            .unwrap_or_default(),
        "cap" => old.as_f64().unwrap_or(0.0).to_string(),
        "unprompted" => old.as_u64().unwrap_or(0).to_string(),
        "whatsapp_numbers" => old
            .as_array()
            .map(|a| a.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(","))
            .unwrap_or_default(),
        "shell" | "browser" | "whatsapp" => {
            if old.as_bool().unwrap_or(false) {
                "on".to_string()
            } else {
                "off".to_string()
            }
        }
        _ => old.as_str().unwrap_or("").to_string(),
    };
    let res = apply(cfg, store, key, &as_raw)?;
    let _ = store.kv_del("last_setting_change");
    let spec = find_spec(key).unwrap();
    Ok(json!({
        "ok": true,
        "line": format!("Undone - {} is back to {}.", spec.what, show(key, old)),
        "applied": res,
    }))
}

pub fn describe(cfg: &Config, store: &dyn Store) -> String {
    SPECS
        .iter()
        .map(|s| {
            let cur = current(cfg, store, s.key);
            format!("{}: {} ({})", s.key, show(s.key, &cur), s.what)
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn cap_first(s: &str) -> String {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) => format!("{}{}", c.to_ascii_uppercase(), chars.as_str()),
        None => String::new(),
    }
}

#[cfg(test)]
mod unprompted_tests {
    #[test]
    fn whatsapp_is_switched_by_chat_and_its_keys_never_are() {
        let on = serde_json::json!(true);
        assert_eq!(super::card_for("whatsapp", &serde_json::json!(false), &on).as_deref(), Some("turn WhatsApp as a second door on (it was off)"));
        assert!(super::card_for("whatsapp", &on, &serde_json::json!(false)).is_none(), "off never asks");
        let added = super::card_for("whatsapp_numbers", &serde_json::json!([]), &serde_json::json!(["919800000000"]));
        assert!(added.unwrap().contains("919800000000"));
        assert!(super::SPECS.iter().all(|s| !s.key.contains("token") && !s.key.contains("secret")));
    }

    use super::*;

    #[test]
    fn a_setting_with_no_line_yet_is_added() {
        assert_eq!(
            add_top_scalar("paths:\n  data: d", "quiet_start", 22).as_deref(),
            Some("paths:\n  data: d\nquiet_start: 22\n")
        );
        assert_eq!(add_top_scalar("quiet_start: 23\n", "quiet_start", 0).as_deref(), Some("quiet_start: 0\n"));
        assert_eq!(add_top_scalar("\"quiet_start\": 23\n", "quiet_start", 0), None);
    }

    #[test]
    fn count_from_words_accepts_plain_english_and_zero() {
        assert_eq!(count_from_words("three a day"), Some(3));
        assert_eq!(count_from_words("none"), Some(0));
        assert_eq!(count_from_words("5 messages per day"), Some(5));
        assert_eq!(count_from_words("lots"), None);
    }
}
