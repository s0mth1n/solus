//! Lightweight JSONL trace writer matching `data/log.jsonl` in Python.

use crate::redact::redact_literals;
use serde_json::{json, Map, Value};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;

const MAX_LOG_BYTES: u64 = 4 * 1024 * 1024;
const MAX_LINE_CHARS: usize = 1400;

/// Append one redacted JSON line to `<data_dir>/log.jsonl` (best effort).
pub fn log_line(data_dir: &Path, event: &str, ts: f64, fields: Map<String, Value>) {
    let path = data_dir.join("log.jsonl");
    if let Ok(meta) = fs::metadata(&path) {
        if meta.len() > MAX_LOG_BYTES {
            let _ = fs::rename(&path, data_dir.join("log.jsonl.1"));
        }
    }
    let mut obj = Map::new();
    obj.insert("ts".to_string(), serde_json::json!(ts));
    obj.insert("event".to_string(), Value::String(event.to_string()));
    obj.insert("pid".to_string(), serde_json::json!(std::process::id()));
    let thread_name = std::thread::current().name().unwrap_or("main").to_string();
    obj.insert("thread".to_string(), Value::String(thread_name));
    for (k, v) in fields {
        obj.insert(k, v);
    }
    // Credentials by their shape, then the values this box knows.
    let (obj, _) = stick_safety::redact::scrub_log_obj(&Value::Object(obj));
    let scrubbed = redact_literals(&obj.to_string());
    let capped = fit(scrubbed);
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "{capped}");
    }
}

/// Shorten a long line field by field, so that it still parses: cutting the
/// finished JSON broke exactly the lines that carried a long error.
fn fit(line: String) -> String {
    let long = |s: &str| s.chars().count() > MAX_LINE_CHARS;
    if !long(&line) {
        return line;
    }
    let Ok(Value::Object(mut obj)) = serde_json::from_str::<Value>(&line) else {
        return json!({"event": "unreadable_log_line"}).to_string();
    };
    for v in obj.values_mut() {
        let text = match v {
            Value::String(s) => s.clone(),
            Value::Array(_) | Value::Object(_) => v.to_string(),
            _ => continue,
        };
        if text.chars().count() > 80 {
            *v = Value::String(cut(&text, 80));
        }
    }
    let mut out = Value::Object(obj);
    // Very many fields may not fit at any readable length; stop there.
    while long(&out.to_string()) {
        let Some(obj) = out.as_object_mut() else { break };
        let longest = obj
            .values_mut()
            .filter(|v| v.as_str().is_some_and(|s| s.chars().count() > 40))
            .max_by_key(|v| v.as_str().map_or(0, |s| s.chars().count()));
        let Some(v) = longest else { break };
        let text = v.as_str().unwrap_or_default().to_string();
        *v = Value::String(cut(&text, (text.chars().count() / 2).max(40)));
    }
    out.to_string()
}

fn cut(text: &str, keep: usize) -> String {
    let mut short: String = text.chars().take(keep.saturating_sub(1)).collect();
    short.push('\u{2026}');
    short
}

/// Format unix seconds as `YYYYMMDD-HHMMSS` (UTC) without pulling in `chrono`.
pub fn stamp_utc(unix_secs: i64) -> String {
    let days = unix_secs.div_euclid(86_400);
    let sod = unix_secs.rem_euclid(86_400);
    let (y, m, d) = crate::dates::civil_from_days(days);
    let hh = sod / 3600;
    let mm = (sod % 3600) / 60;
    let ss = sod % 60;
    format!("{y:04}{m:02}{d:02}-{hh:02}{mm:02}{ss:02}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_long_line_is_shortened_and_still_parses() {
        let dir = std::env::temp_dir().join(format!("stick-log-long-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let mut fields = Map::new();
        fields.insert("err".to_string(), json!("boom \"quoted\" ".repeat(600)));
        fields.insert("args".to_string(), json!(vec!["x".repeat(50); 40]));
        fields.insert("task".to_string(), json!(7));
        log_line(&dir, "turn_error", 1.0, fields);
        let written = fs::read_to_string(dir.join("log.jsonl")).unwrap();
        assert!(written.len() <= MAX_LINE_CHARS + 1, "{}", written.len());
        let row: Value = serde_json::from_str(written.trim()).unwrap();
        assert_eq!(row["event"], "turn_error");
        assert_eq!(row["task"], 7);
        assert!(row["err"].as_str().unwrap().starts_with("boom"), "{row}");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_credential_nobody_registered_is_not_written_to_the_log() {
        let dir = std::env::temp_dir().join(format!("stick-log-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let token = concat!("gh", "p_ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210");
        let mut fields = Map::new();
        fields.insert("err".to_string(), serde_json::json!([format!("bad token {token}")]));
        log_line(&dir, "x", 1.0, fields);
        let written = fs::read_to_string(dir.join("log.jsonl")).unwrap();
        assert!(!written.contains(token), "{written}");
        let _ = fs::remove_dir_all(&dir);
    }
}
