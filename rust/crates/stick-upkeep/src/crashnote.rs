//! File-based crash note and clean-stop marker mirroring
//! `backend/stick/crashnote.py`. Lives outside SQLite so a broken store never
//! hides whether the previous shutdown was clean or killed.

#![deny(unsafe_code)]

use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use stick_core::atomicwrite::atomic_write_text;

pub const NAME: &str = "last_crash.json";
pub const CLEAN: &str = "last_stop.json";

#[derive(Debug, Clone, PartialEq)]
pub struct CrashNote {
    pub ts: f64,
    pub kind: String,
    pub msg: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct CleanStop {
    pub ts: f64,
    pub reason: String,
}

pub fn write(data_dir: &Path, kind: &str, msg: &str, now: f64) -> std::path::PathBuf {
    let path = data_dir.join(NAME);
    let msg_clip: String = msg.chars().take(300).collect();
    let body = json!({
        "ts": now,
        "type": kind,
        "msg": msg_clip,
    })
    .to_string();
    let _ = atomic_write_text(&path, &body);
    path
}

pub fn read(data_dir: &Path) -> Option<CrashNote> {
    let raw = fs::read_to_string(data_dir.join(NAME)).ok()?;
    let v: Value = serde_json::from_str(&raw).ok()?;
    let ts = v.get("ts").and_then(Value::as_f64)?;
    if ts == 0.0 {
        return None;
    }
    Some(CrashNote {
        ts,
        kind: v
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or("an error")
            .to_string(),
        msg: v
            .get("msg")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string(),
    })
}

pub fn clear(data_dir: &Path) {
    let _ = fs::remove_file(data_dir.join(NAME));
}

pub fn write_clean(data_dir: &Path, reason: &str, now: f64) {
    let reason_clip: String = reason.chars().take(60).collect();
    let body = json!({
        "ts": now,
        "reason": reason_clip,
    })
    .to_string();
    let _ = atomic_write_text(&data_dir.join(CLEAN), &body);
}

pub fn read_clean(data_dir: &Path) -> Option<CleanStop> {
    let raw = fs::read_to_string(data_dir.join(CLEAN)).ok()?;
    let v: Value = serde_json::from_str(&raw).ok()?;
    let ts = v.get("ts").and_then(Value::as_f64)?;
    if ts == 0.0 {
        return None;
    }
    Some(CleanStop {
        ts,
        reason: v
            .get("reason")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string(),
    })
}

pub fn clear_clean(data_dir: &Path) {
    let _ = fs::remove_file(data_dir.join(CLEAN));
}

pub fn line(note: &CrashNote, restarts_in_hour: usize) -> String {
    let name = if note.kind.is_empty() {
        "an error"
    } else {
        &note.kind
    };
    let msg: String = note
        .msg
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(160)
        .collect();
    let mut said = if msg.is_empty() {
        format!(
            "I restarted because something inside me broke: {name}. That is a fault in Stick, not in anything you asked for."
        )
    } else {
        format!(
            "I restarted because something inside me broke: {name} ({msg}). That is a fault in Stick, not in anything you asked for."
        )
    };
    if restarts_in_hour >= 3 {
        said.push_str(&format!(
            " That is {restarts_in_hour} restarts in the last hour, so something is wrong with me rather than with the box."
        ));
    }
    said
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    #[test]
    fn round_trips_crash_and_clean_markers() {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "stick-crashnote-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();

        write(&dir, "panic", "boom  here", 100.0);
        let note = read(&dir).unwrap();
        assert!(line(&note, 3).contains("panic (boom here)"));
        assert!(line(&note, 3).contains("3 restarts in the last hour"));
        clear(&dir);
        assert!(read(&dir).is_none());

        write_clean(&dir, "shutdown", 101.0);
        assert_eq!(read_clean(&dir).unwrap().reason, "shutdown");
        clear_clean(&dir);
        assert!(read_clean(&dir).is_none());
        let _ = fs::remove_dir_all(&dir);
    }
}
