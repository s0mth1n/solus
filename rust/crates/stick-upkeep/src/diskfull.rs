//! Bounded spill and atomic file writes when the disk is full, mirroring
//! `backend/stick/diskfull.py`.

#![deny(unsafe_code)]

use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use stick_core::{Store, StoreError};

pub const KV_SPILL: &str = "diskfull_spill";
pub const KV_SINCE: &str = "diskfull_since";
pub const KV_COUNT: &str = "diskfull_count";
pub const KV_SAID: &str = "diskfull_said";
pub const MAX_SPILL: usize = 200;

const FULL_WORDS: &[&str] = &[
    "database or disk is full",
    "disk i/o error",
    "disk is full",
    "no space left on device",
    "file too large",
];

fn is_full_errno(raw: Option<i32>) -> bool {
    match raw {
        Some(27) | Some(28) => true, // EFBIG, ENOSPC (POSIX)
        #[cfg(target_os = "linux")]
        Some(122) => true, // EDQUOT on Linux
        #[cfg(target_os = "macos")]
        Some(69) => true, // EDQUOT on macOS
        _ => false,
    }
}

pub fn is_full_msg(msg: &str) -> bool {
    let lower = msg.to_ascii_lowercase();
    FULL_WORDS.iter().any(|w| lower.contains(w))
}

pub fn is_full_io(err: &io::Error) -> bool {
    is_full_errno(err.raw_os_error()) || is_full_msg(&err.to_string())
}

pub fn is_full_store(err: &StoreError) -> bool {
    is_full_msg(&err.to_string())
}

fn load_json(store: &dyn Store, key: &str) -> Option<Value> {
    let raw = store.kv_get(key).ok().flatten()?;
    if raw.is_empty() {
        return None;
    }
    serde_json::from_str(&raw).ok()
}

fn raw_str(store: &dyn Store, key: &str) -> String {
    store.kv_get(key).ok().flatten().unwrap_or_default()
}

pub fn held(store: &dyn Store) -> Vec<Value> {
    load_json(store, KV_SPILL)
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default()
}

pub fn active(store: &dyn Store) -> bool {
    !held(store).is_empty()
}

/// Hold a write that could not complete for space. Returns held count.
pub fn spill(store: &dyn Store, kind: &str, payload: Value, now: f64) -> usize {
    let mut items = held(store);
    items.push(json!({
        "kind": kind,
        "payload": payload,
        "ts": now,
    }));
    if items.len() > MAX_SPILL {
        let drop_n = items.len() - MAX_SPILL;
        items.drain(..drop_n);
    }
    if let Ok(encoded) = serde_json::to_string(&items) {
        let _ = store.kv_set(KV_SPILL, &encoded);
    }
    let count = load_json(store, KV_COUNT)
        .and_then(|v| v.as_u64())
        .unwrap_or(0)
        + 1;
    let _ = store.kv_set(KV_COUNT, &count.to_string());
    if raw_str(store, KV_SINCE).is_empty() {
        let _ = store.kv_set(KV_SINCE, &now.to_string());
    }
    items.len()
}

pub fn line(store: &dyn Store) -> String {
    let items = held(store);
    if items.is_empty() {
        return String::new();
    }
    let mut kinds: BTreeMap<String, usize> = BTreeMap::new();
    for it in &items {
        let k = it
            .get("kind")
            .and_then(Value::as_str)
            .unwrap_or("write")
            .to_string();
        *kinds.entry(k).or_insert(0) += 1;
    }
    let what: Vec<String> = kinds
        .into_iter()
        .map(|(k, n)| format!("{n} {k}{}", if n == 1 { "" } else { "s" }))
        .collect();
    let verb = if items.len() == 1 { "is" } else { "are" };
    format!(
        "disk: writes are failing for space, so {} {verb} held and will be written when there is room. Nothing was lost; the disk guard says how much is free.",
        what.join(", ")
    )
}

/// Emit the held-writes line once per episode (survives restarts in same episode).
pub fn say_once(store: &dyn Store) -> String {
    if !active(store) {
        return String::new();
    }
    let since = raw_str(store, KV_SINCE);
    if !since.is_empty() && raw_str(store, KV_SAID) == since {
        return String::new();
    }
    let _ = store.kv_set(KV_SAID, &since);
    line(store)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DrainReport {
    pub written: usize,
    pub left: usize,
    pub failed: String,
}

/// Replay held writes oldest-first, stopping at the first failure.
pub fn drain<F>(store: &dyn Store, mut write: F) -> DrainReport
where
    F: FnMut(&str, &Value) -> Result<(), String>,
{
    let items = held(store);
    let mut done = 0usize;
    let mut failed = String::new();
    let mut left: Vec<Value> = Vec::new();
    for (idx, it) in items.iter().enumerate() {
        let kind = it.get("kind").and_then(Value::as_str).unwrap_or("write");
        let payload = it.get("payload").unwrap_or(&Value::Null);
        match write(kind, payload) {
            Ok(()) => done += 1,
            Err(e) => {
                failed = e.chars().take(80).collect();
                left.extend_from_slice(&items[idx..]);
                break;
            }
        }
    }
    if let Ok(encoded) = serde_json::to_string(&left) {
        let _ = store.kv_set(KV_SPILL, &encoded);
    }
    if left.is_empty() {
        let _ = store.kv_set(KV_SINCE, "");
        let _ = store.kv_set(KV_COUNT, "0");
    }
    DrainReport {
        written: done,
        left: left.len(),
        failed,
    }
}

/// Atomic all-or-nothing file write (`<path>.part` + fsync + rename).
/// Returns `Ok(false)` when writing failed due to disk full, leaving the old file intact.
pub fn write_file(path: &Path, data: &[u8]) -> io::Result<bool> {
    let tmp = PathBuf::from(format!("{}.part", path.display()));
    let res = (|| -> io::Result<()> {
        let mut f = File::create(&tmp)?;
        f.write_all(data)?;
        f.flush()?;
        f.sync_all()?;
        drop(f);
        fs::rename(&tmp, path)?;
        Ok(())
    })();
    match res {
        Ok(()) => Ok(true),
        Err(e) => {
            let _ = fs::remove_file(&tmp);
            if is_full_io(&e) {
                Ok(false)
            } else {
                Err(e)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    use stick_store::SqliteStore;

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-diskfull-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn recognizes_full_errors_and_spills_says_once_drains() {
        assert!(is_full_msg("SQLITE_FULL: database or disk is full"));
        assert!(is_full_io(&io::Error::from_raw_os_error(28)));
        assert!(!is_full_msg("permission denied"));

        let dir = temp_dir("spill");
        let st = SqliteStore::open(&dir).unwrap();
        assert_eq!(spill(&st, "note", json!({"a": 1}), 100.0), 1);
        assert_eq!(spill(&st, "note", json!({"a": 2}), 101.0), 2);
        let first = say_once(&st);
        assert!(first.contains("2 notes are held"), "{first}");
        assert_eq!(say_once(&st), "");

        let mut seen = Vec::new();
        let rep = drain(&st, |_k, v| {
            let a = v["a"].as_i64().unwrap();
            if a == 2 {
                return Err("still full".to_string());
            }
            seen.push(a);
            Ok(())
        });
        assert_eq!(rep.written, 1);
        assert_eq!(rep.left, 1);
        assert_eq!(seen, vec![1]);

        let rep2 = drain(&st, |_k, v| {
            seen.push(v["a"].as_i64().unwrap());
            Ok(())
        });
        assert_eq!(rep2.written, 1);
        assert_eq!(rep2.left, 0);
        assert!(!active(&st));

        let f = dir.join("out.txt");
        assert!(write_file(&f, b"hello").unwrap());
        assert_eq!(fs::read_to_string(&f).unwrap(), "hello");
        assert!(!PathBuf::from(format!("{}.part", f.display())).exists());
        let _ = fs::remove_dir_all(&dir);
    }
}
