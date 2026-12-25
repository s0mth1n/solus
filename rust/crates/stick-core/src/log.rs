//! Lightweight JSONL trace writer matching `data/log.jsonl` in Python.

use crate::redact::redact_literals;
use serde_json::{Map, Value};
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
    let raw = Value::Object(obj).to_string();
    let scrubbed = redact_literals(&raw);
    let capped: String = scrubbed.chars().take(MAX_LINE_CHARS).collect();
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "{capped}");
    }
}

/// Format unix seconds as `YYYYMMDD-HHMMSS` (UTC) without pulling in `chrono`.
pub fn stamp_utc(unix_secs: i64) -> String {
    let days = unix_secs.div_euclid(86_400);
    let sod = unix_secs.rem_euclid(86_400);
    let (y, m, d) = civil_from_days(days);
    let hh = sod / 3600;
    let mm = (sod % 3600) / 60;
    let ss = sod % 60;
    format!("{y:04}{m:02}{d:02}-{hh:02}{mm:02}{ss:02}")
}

/// Howard Hinnant's public-domain Gregorian date conversion from Unix day count.
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (y, m as u32, d as u32)
}
