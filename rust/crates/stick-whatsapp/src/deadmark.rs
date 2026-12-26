//! Shared dead-target marker ported from `backend/stick/deadmark.py`.
//!
//! One record per `(bare_key, address)` under `"<key>:<who>"` with legacy
//! bare-key read fallback. The first failure timestamp and reason are kept
//! unchanged across repeated failures and cleared on a working send.

use serde_json::{json, Map, Value};
use stick_core::Store;

#[derive(Debug, Clone, PartialEq)]
pub struct DeadMark {
    pub who: String,
    pub ts: f64,
    pub why: String,
}

fn qualified(key: &str, who: &str) -> String {
    format!("{key}:{who}")
}

fn read_obj(store: &dyn Store, name: &str) -> Option<Map<String, Value>> {
    let raw = store.kv_get(name).ok().flatten()?;
    if raw.is_empty() {
        return None;
    }
    let val: Value = serde_json::from_str(&raw).ok()?;
    let obj = val.as_object()?;
    if obj.is_empty() {
        None
    } else {
        Some(obj.clone())
    }
}

fn legacy(store: &dyn Store, key: &str, who: &str) -> Option<Map<String, Value>> {
    let rec = read_obj(store, key)?;
    let recorded = rec
        .get("who")
        .or_else(|| rec.get("chat_id"))
        .or_else(|| rec.get("to"))
        .and_then(|v| match v {
            Value::String(s) => Some(s.clone()),
            Value::Number(n) => Some(n.to_string()),
            _ => None,
        })
        .unwrap_or_default();
    if recorded == who {
        Some(rec)
    } else {
        None
    }
}

pub fn info(store: &dyn Store, key: &str, who: &str) -> Option<DeadMark> {
    if who.is_empty() {
        return None;
    }
    let rec = read_obj(store, &qualified(key, who)).or_else(|| legacy(store, key, who))?;
    let ts = rec.get("ts").and_then(Value::as_f64).unwrap_or(0.0);
    let why = rec
        .get("why")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    Some(DeadMark {
        who: who.to_string(),
        ts,
        why,
    })
}

pub fn marked(store: &dyn Store, key: &str, who: &str) -> bool {
    info(store, key, who).is_some()
}

/// Write the mark for `who` once. Returns `true` only when this call wrote it.
pub fn mark(store: &dyn Store, key: &str, who: &str, why: &str, now: f64) -> bool {
    if who.is_empty() || marked(store, key, who) {
        return false;
    }
    let short_why: String = why.chars().take(200).collect();
    let payload = json!({
        "who": who,
        "ts": now,
        "why": short_why,
    });
    store.kv_set(&qualified(key, who), &payload.to_string()).is_ok()
}

/// Clear the mark once a send to `who` succeeds again.
pub fn clear(store: &dyn Store, key: &str, who: &str) {
    if who.is_empty() {
        return;
    }
    if read_obj(store, &qualified(key, who)).is_some() {
        let _ = store.kv_set(&qualified(key, who), "{}");
    }
    if legacy(store, key, who).is_some() {
        let _ = store.kv_set(key, "{}");
    }
}

pub fn line<F>(store: &dyn Store, key: &str, who: &str, fmt_time: F) -> String
where
    F: Fn(f64) -> String,
{
    let Some(rec) = info(store, key, who) else {
        return String::new();
    };
    let when = if rec.ts > 0.0 {
        fmt_time(rec.ts)
    } else {
        "earlier".to_string()
    };
    let reason = if rec.why.is_empty() {
        String::new()
    } else {
        let short: String = rec.why.chars().take(120).collect();
        format!(" ({short})")
    };
    format!(
        "marked dead since {when}{reason}. Nothing is being retried to it, and new messages are not queued for it. The mark clears itself the next time a message gets through."
    )
}
