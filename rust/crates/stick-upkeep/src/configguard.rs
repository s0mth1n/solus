//! Last-good config snapshot and single-attempt rollback on unloadable edit,
//! mirroring `backend/stick/configguard.py`.

#![deny(unsafe_code)]

use regex::Regex;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use stick_core::atomicwrite::atomic_write_bytes;
use stick_core::log::stamp_utc;

pub const SNAPSHOT: &str = "config.last-good.yaml";
pub const NOTE: &str = "config_restored.json";

fn data_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"^\s*data:\s*["']?([^"'#\s]+)"#).unwrap())
}

/// Find `paths.data` without requiring the full config to parse cleanly.
pub fn data_dir_for(cfg_path: &Path) -> PathBuf {
    let mut found: Option<String> = None;
    if let Ok(text) = fs::read_to_string(cfg_path) {
        if text.trim_start().starts_with('{') {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                found = v
                    .get("paths")
                    .and_then(|p| p.get("data"))
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(ToString::to_string);
            }
        }
        if found.is_none() {
            for line in text.lines() {
                if let Some(caps) = data_line_re().captures(line) {
                    found = Some(caps[1].to_string());
                    break;
                }
            }
        }
    }
    let rel = PathBuf::from(found.unwrap_or_else(|| "./data".to_string()));
    if rel.is_absolute() {
        rel
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(&rel))
            .unwrap_or(rel)
    }
}

/// Atomically snapshot a config that just loaded cleanly. Silent on error.
pub fn snapshot(cfg_path: &Path, data_dir: &Path) -> bool {
    let Ok(bytes) = fs::read(cfg_path) else {
        return false;
    };
    let dest = data_dir.join(SNAPSHOT);
    atomic_write_bytes(&dest, &bytes).is_ok()
}

/// Restore last-good config once, archiving the rejected file in `data_dir`.
pub fn rollback(cfg_path: &Path, data_dir: &Path, why: &str, now: f64) -> Option<Value> {
    let snap = data_dir.join(SNAPSHOT);
    if !snap.is_file() {
        return None;
    }
    let rejected = data_dir.join(format!("config.rejected-{}.yaml", stamp_utc(now as i64)));
    let _ = fs::create_dir_all(data_dir);
    let res = (|| -> std::io::Result<()> {
        fs::copy(cfg_path, &rejected)?;
        let snap_bytes = fs::read(&snap)?;
        atomic_write_bytes(cfg_path, &snap_bytes)?;
        Ok(())
    })();
    if let Err(e) = res {
        let err_s: String = e.to_string().chars().take(160).collect();
        return Some(json!({
            "restored": false,
            "why": why,
            "error": err_s,
            "rejected": rejected.display().to_string(),
            "ts": now,
        }));
    }
    let why_clip: String = why.chars().take(300).collect();
    let note = json!({
        "restored": true,
        "why": why_clip,
        "rejected": rejected.display().to_string(),
        "snapshot": snap.display().to_string(),
        "ts": now,
    });
    let _ = atomic_write_bytes(&data_dir.join(NOTE), note.to_string().as_bytes());
    Some(note)
}

/// Read and remove the one-shot restore note at the next boot.
pub fn take_note(data_dir: &Path) -> Option<Value> {
    let path = data_dir.join(NOTE);
    let raw = fs::read_to_string(&path).ok()?;
    let _ = fs::remove_file(&path);
    serde_json::from_str::<Value>(&raw).ok().filter(Value::is_object)
}

pub fn line(note: &Value) -> String {
    let raw_why = note.get("why").and_then(Value::as_str).unwrap_or("").trim();
    let why = if raw_why.chars().count() > 160 {
        let head: String = raw_why.chars().take(160).collect();
        format!("{}...", head.trim_end())
    } else if raw_why.is_empty() {
        "no reason given".to_string()
    } else {
        raw_why.to_string()
    };
    let rejected_raw = note
        .get("rejected")
        .and_then(Value::as_str)
        .unwrap_or("the rejected file");
    let rejected = Path::new(rejected_raw)
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| rejected_raw.to_string());
    format!(
        "Your config didn't load ({why}), so I put back the last one that did and I'm running on it. What you edited is kept as {rejected} in the data folder."
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    #[test]
    fn snapshots_rolls_back_broken_yaml_and_reads_note_once() {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "stick-configguard-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let data = dir.join("data");
        let cfg = dir.join("config.yaml");
        let good = format!("paths:\n  data: {}\nproviders: []\n", data.display());
        fs::write(&cfg, &good).unwrap();

        assert!(snapshot(&cfg, &data));
        let broken = format!("paths:\n  data: {}\nbad: [unclosed\n", data.display());
        fs::write(&cfg, &broken).unwrap();
        assert_eq!(data_dir_for(&cfg), data);

        let note = rollback(&cfg, &data, "bad yaml", 1_766_664_000.0).unwrap();
        assert_eq!(note["restored"], true);
        assert_eq!(fs::read_to_string(&cfg).unwrap(), good);

        let taken = take_note(&data).unwrap();
        assert!(line(&taken).contains("bad yaml"));
        assert!(take_note(&data).is_none());
        let _ = fs::remove_dir_all(&dir);
    }
}
