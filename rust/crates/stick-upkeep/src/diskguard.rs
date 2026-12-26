//! Disk-space measurement and reclaim advice, mirroring
//! `backend/stick/diskguard.py`. Never deletes anything.

#![deny(unsafe_code)]

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::process::Command;
use stick_core::Store;

pub const KV_STATE: &str = "diskguard_state";
pub const KV_BOOT_SAID: &str = "diskguard_boot_said";
pub const PARTS: &[&str] = &["database", "backups", "archive", "logs", "out", "other"];

#[derive(Debug, Clone, PartialEq)]
pub struct DiskMeasure {
    pub ok: bool,
    pub total_mb: u64,
    pub free_mb: Option<u64>,
    pub used_percent: Option<f64>,
    pub parts: BTreeMap<String, u64>,
    pub biggest: String,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReclaimItem {
    pub what: &'static str,
    pub mb: u64,
    pub safe: bool,
    pub how: &'static str,
}

fn mb(bytes: u64) -> u64 {
    bytes / (1024 * 1024)
}

fn file_size(path: &Path) -> u64 {
    fs::metadata(path).map(|m| if m.is_file() { m.len() } else { 0 }).unwrap_or(0)
}

fn tree_bytes(path: &Path) -> u64 {
    let mut total = 0u64;
    let Ok(rd) = fs::read_dir(path) else {
        return 0;
    };
    for entry in rd.flatten() {
        let p = entry.path();
        let Ok(meta) = fs::symlink_metadata(&p) else {
            continue;
        };
        if meta.is_dir() {
            total = total.saturating_add(tree_bytes(&p));
        } else if meta.is_file() {
            total = total.saturating_add(meta.len());
        }
    }
    total
}

/// Measure filesystem usage via portable `df -Pk` (1 KiB POSIX blocks).
fn df_usage(path: &Path) -> Result<(u64, u64, u64), String> {
    let out = Command::new("df")
        .args(["-Pk"])
        .arg(path)
        .output()
        .map_err(|e| format!("df failed: {e}"))?;
    if !out.status.success() {
        let msg = String::from_utf8_lossy(&out.stderr);
        return Err(msg.trim().to_string());
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let line = text
        .lines()
        .nth(1)
        .ok_or_else(|| "df printed no data row".to_string())?;
    let cols: Vec<&str> = line.split_whitespace().collect();
    if cols.len() < 4 {
        return Err("df row too short".to_string());
    }
    let total_kb = cols[1].parse::<u64>().map_err(|e| e.to_string())?;
    let used_kb = cols[2].parse::<u64>().map_err(|e| e.to_string())?;
    let avail_kb = cols[3].parse::<u64>().map_err(|e| e.to_string())?;
    Ok((total_kb, used_kb, avail_kb))
}

pub fn measure(data_dir: &Path) -> DiskMeasure {
    let mut parts = BTreeMap::new();
    for p in PARTS {
        parts.insert((*p).to_string(), 0u64);
    }
    let (total_kb, used_kb, avail_kb) = match df_usage(data_dir) {
        Ok(vals) => vals,
        Err(error) => {
            return DiskMeasure {
                ok: false,
                total_mb: 0,
                free_mb: None,
                used_percent: None,
                parts,
                biggest: String::new(),
                error,
            };
        }
    };
    let used_percent = if total_kb > 0 {
        Some(((100.0 * used_kb as f64 / total_kb as f64) * 10.0).round() / 10.0)
    } else {
        None
    };
    let db_bytes = file_size(&data_dir.join("stick.db"))
        + file_size(&data_dir.join("stick.db-wal"))
        + file_size(&data_dir.join("stick.db-shm"));
    let backups_bytes = tree_bytes(&data_dir.join("backups"));
    let out_bytes = tree_bytes(&data_dir.join("out"));
    let logs_bytes =
        file_size(&data_dir.join("log.jsonl")) + file_size(&data_dir.join("log.jsonl.1"));
    let archive_bytes = tree_bytes(&data_dir.join("archive"));

    parts.insert("database".to_string(), mb(db_bytes));
    parts.insert("backups".to_string(), mb(backups_bytes));
    parts.insert("out".to_string(), mb(out_bytes));
    parts.insert("logs".to_string(), mb(logs_bytes));
    parts.insert("archive".to_string(), mb(archive_bytes));

    let everything = tree_bytes(data_dir);
    let known_mb: u64 = PARTS
        .iter()
        .filter(|&&k| k != "other")
        .map(|&k| parts.get(k).copied().unwrap_or(0))
        .sum();
    let known_bytes = known_mb.saturating_mul(1024 * 1024);
    parts.insert("other".to_string(), mb(everything.saturating_sub(known_bytes)));

    let biggest = parts
        .iter()
        .max_by(|a, b| a.1.cmp(b.1).then_with(|| b.0.cmp(a.0)))
        .map(|(k, _)| k.clone())
        .unwrap_or_default();

    DiskMeasure {
        ok: true,
        total_mb: mb(everything),
        free_mb: Some(avail_kb / 1024),
        used_percent,
        parts,
        biggest,
        error: String::new(),
    }
}

pub fn over(m: &DiskMeasure, warn_percent: i64) -> bool {
    match (m.ok, m.used_percent) {
        (true, Some(pct)) => pct >= warn_percent as f64,
        _ => false,
    }
}

pub fn reclaimable(m: &DiskMeasure) -> Vec<ReclaimItem> {
    let mut rows = Vec::new();
    let get = |k: &str| m.parts.get(k).copied().unwrap_or(0);
    if get("backups") > 0 {
        rows.push(ReclaimItem {
            what: "old backups",
            mb: get("backups"),
            safe: true,
            how: "keep the newest two and delete the rest from data/backups: the budget keeps what it can, and a backup older than the last good restore is not worth the space",
        });
    }
    if get("out") > 0 {
        rows.push(ReclaimItem {
            what: "job output files",
            mb: get("out"),
            safe: true,
            how: "data/out is job output the budget already ages out at 14 days; anything older can go",
        });
    }
    if get("logs") > 0 {
        rows.push(ReclaimItem {
            what: "rotated logs",
            mb: get("logs"),
            safe: true,
            how: "log.jsonl.1 can go; the journal rotates itself",
        });
    }
    if get("archive") > 0 {
        rows.push(ReclaimItem {
            what: "an exported archive",
            mb: get("archive"),
            safe: false,
            how: "data/archive holds an export, not live state: it can go, but only he can say it is not wanted",
        });
    }
    if get("database") > 0 {
        rows.push(ReclaimItem {
            what: "the database",
            mb: get("database"),
            safe: false,
            how: "the database is his memory: the budget rules already prune it, and nothing else may",
        });
    }
    rows
}

pub fn line(m: &DiskMeasure, warn_percent: i64) -> String {
    if !m.ok {
        let why = if m.error.is_empty() {
            "no reading"
        } else {
            &m.error
        };
        return format!(
            "disk: cannot measure the data dir ({why}), so this is not a healthy reading"
        );
    }
    let bits: Vec<String> = PARTS
        .iter()
        .filter_map(|&k| {
            let v = m.parts.get(k).copied().unwrap_or(0);
            if v > 0 {
                Some(format!("{k} {v} MB"))
            } else {
                None
            }
        })
        .collect();
    let rec = reclaimable(m);
    let safe: Vec<String> = rec
        .iter()
        .filter(|r| r.safe)
        .map(|r| format!("{} ({} MB)", r.what, r.mb))
        .collect();
    let keep: Vec<&str> = rec.iter().filter(|r| !r.safe).map(|r| r.what).collect();
    let used_s = m
        .used_percent
        .map(|p| format!("{p:.1}"))
        .unwrap_or_else(|| "?".to_string());
    let free_s = m
        .free_mb
        .map(|f| f.to_string())
        .unwrap_or_else(|| "?".to_string());
    let mut text = format!(
        "disk: {used_s}% used, {free_s} MB free, data dir {} MB ({})",
        m.total_mb,
        bits.join(", ")
    );
    if !safe.is_empty() {
        text.push_str(" - can go: ");
        text.push_str(&safe.join("; "));
    }
    if !keep.is_empty() {
        text.push_str("; I will not delete: ");
        text.push_str(&keep.join(", "));
    }
    text.push_str(&format!(". Warn threshold {warn_percent}%."));
    text
}

/// Say once at boot if already over `warn_percent`; stays silent on restarts
/// until disk usage has dropped below the threshold in between.
pub fn boot_line(store: &dyn Store, data_dir: &Path, warn_percent: i64) -> String {
    let m = measure(data_dir);
    let state = if over(&m, warn_percent) {
        "over"
    } else {
        "under"
    };
    let was = store.kv_get(KV_STATE).ok().flatten().unwrap_or_default();
    let said = store.kv_get(KV_BOOT_SAID).ok().flatten().unwrap_or_default();
    let _ = store.kv_set(KV_STATE, state);
    if state != "over" {
        return String::new();
    }
    if said == warn_percent.to_string() && was == "over" {
        return String::new();
    }
    let _ = store.kv_set(KV_BOOT_SAID, &warn_percent.to_string());
    line(&m, warn_percent)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> std::path::PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-diskguard-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn line_and_reclaimable_separate_safe_and_unsafe() {
        let mut parts = BTreeMap::new();
        parts.insert("backups".to_string(), 12);
        parts.insert("database".to_string(), 50);
        let m = DiskMeasure {
            ok: true,
            total_mb: 62,
            free_mb: Some(100),
            used_percent: Some(90.5),
            parts,
            biggest: "database".to_string(),
            error: String::new(),
        };
        assert!(over(&m, 85));
        assert!(!over(&m, 95));
        let txt = line(&m, 85);
        assert!(txt.contains("90.5% used") && txt.contains("old backups (12 MB)"), "{txt}");
        assert!(txt.contains("I will not delete: the database"), "{txt}");

        let dir = temp_dir("real");
        let real = measure(&dir);
        assert!(real.ok, "{}", real.error);
        let missing = measure(&dir.join("nope"));
        assert!(!missing.ok);
        assert!(line(&missing, 85).contains("cannot measure"));
        let _ = fs::remove_dir_all(&dir);
    }
}
