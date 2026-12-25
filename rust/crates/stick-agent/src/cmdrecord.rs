//! What was run or refused, newest first, so `command_history` has an answer.
//! Credentials are redacted before anything is stored.

use serde_json::{json, Value};
use std::sync::Mutex;
use stick_core::Store;

pub(crate) const KEY: &str = "cmdhist:recent";
const KEEP: usize = 50;

pub(crate) fn record(store: &dyn Store, data_dir: &str, cmd: &str, outcome: &str, detail: &str, now: f64) {
    static WRITING: Mutex<()> = Mutex::new(());
    let text = stick_safety::redact::redact(cmd);
    let said = stick_safety::effect::describe(&text, data_dir).unwrap_or_default();
    let _held = WRITING.lock().unwrap_or_else(|e| e.into_inner());
    let mut rows = rows(store);
    let id = rows.first().and_then(|r| r["id"].as_u64()).unwrap_or(0) + 1;
    let detail: String = stick_safety::redact::redact(detail).chars().take(300).collect();
    rows.insert(
        0,
        json!({"id": id, "ts": now, "text": text, "said": said, "outcome": outcome,
               "detail": detail, "redacted": text != cmd}),
    );
    rows.truncate(KEEP);
    let _ = store.kv_set(KEY, &Value::Array(rows).to_string());
}

pub(crate) fn rows(store: &dyn Store) -> Vec<Value> {
    store
        .kv_get(KEY)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}
