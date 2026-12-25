//! Backup snapshots, restore-point discovery, read-only integrity checking,
//! and auto-restore on confirmed database corruption (matching `backupcheck.py`
//! and `store.py::_restore_backup` / `restore_from_point`).
//!
//! Improvements over Python:
//! - Recognizes `stick-<stamp>.db` snapshots
//!   alongside `pre-migration-<tag>-<stamp>.db`.
//! - Parses snapshot stamps in UTC without local-clock drift.
//! - Uses SQLite's online backup API and opens snapshots strictly read-only
//!   (never copies a multi-GB DB into `/tmp`).

use crate::migrations;
use rusqlite::{backup::Backup, Connection, OpenFlags};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Duration;
use stick_core::dates::days_from_civil;
use stick_core::log::{log_line, stamp_utc};
use stick_core::{Store, StoreError};

pub const STALE_DAYS: f64 = 8.0;
pub const KEEP_WEEKLY: usize = 4;
pub const MAX_UPLOAD_BYTES: u64 = 45 * 1024 * 1024;
pub const KV_SAID: &str = "backup_check_said";

const PRE_MIG: &str = "pre-migration-";

#[derive(Debug, Clone, PartialEq)]
pub struct RestorePoint {
    pub name: String,
    pub path: PathBuf,
    pub kind: &'static str, // "snapshot" | "pre-migration"
    pub tag: String,
    pub stamp: String,
    pub at: f64,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct BackupCounts {
    pub schema: i64,
    pub tables: i64,
    pub messages: i64,
    pub memory: i64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct BackupVerify {
    pub ok: bool,
    pub snapshot: String,
    pub kind: String,
    pub tag: String,
    pub age_days: Option<f64>,
    pub size_mb: Option<f64>,
    pub rows: BackupCounts,
    pub memory_files: usize,
    pub count: usize,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum IntegrityVerdict {
    Ok,
    Failed(String),
    Unchecked(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CorruptVerdict {
    Ok,
    Corrupt(String),
    Unknown(String),
}

#[derive(Debug, Clone, PartialEq)]
pub enum SnapshotOutcome {
    Ok {
        name: String,
        path: PathBuf,
        size_bytes: u64,
        upload_allowed: bool,
        kept: usize,
    },
    BadIntegrity {
        name: String,
        reason: String,
    },
    Unchecked {
        name: String,
        path: PathBuf,
        reason: String,
    },
}

fn classify_name(name: &str) -> Option<(&'static str, String, String)> {
    let stem = name.strip_suffix(".db")?;
    if let Some(stamp) = stem.strip_prefix("stick-") {
        if stamp_to_epoch(stamp) > 0.0 {
            return Some(("snapshot", String::new(), stamp.to_string()));
        }
        return None;
    }
    if let Some(rest) = stem.strip_prefix(PRE_MIG) {
        let mut parts = rest.rsplitn(3, '-');
        let time_p = parts.next()?;
        let date_p = parts.next()?;
        let tag = parts.next()?;
        let stamp = format!("{date_p}-{time_p}");
        return Some(("pre-migration", tag.to_string(), stamp));
    }
    None
}

pub fn stamp_to_epoch(stamp: &str) -> f64 {
    let (d, t) = match stamp.split_once('-') {
        Some(pair) => pair,
        None => return 0.0,
    };
    if d.len() != 8 || t.len() != 6 || !d.bytes().chain(t.bytes()).all(|b| b.is_ascii_digit()) {
        return 0.0;
    }
    let y: i64 = d[0..4].parse().unwrap_or(0);
    let m: u32 = d[4..6].parse().unwrap_or(0);
    let day: u32 = d[6..8].parse().unwrap_or(0);
    let hh: i64 = t[0..2].parse().unwrap_or(0);
    let mm: i64 = t[2..4].parse().unwrap_or(0);
    let ss: i64 = t[4..6].parse().unwrap_or(0);
    if !(1..=12).contains(&m) || !(1..=31).contains(&day) || hh > 23 || mm > 59 || ss > 59 {
        return 0.0;
    }
    (days_from_civil(y, m, day) * 86_400 + hh * 3600 + mm * 60 + ss) as f64
}

pub fn restore_points(data_dir: &Path) -> Result<Vec<RestorePoint>, StoreError> {
    let bdir = data_dir.join("backups");
    let rd = match fs::read_dir(&bdir) {
        Ok(r) => r,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(StoreError::Io(format!("backups folder unreadable: {e}"))),
    };
    let mut out = Vec::new();
    for entry in rd.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if let Some((kind, tag, stamp)) = classify_name(&name) {
            let at = stamp_to_epoch(&stamp);
            out.push(RestorePoint {
                name,
                path: entry.path(),
                kind,
                tag,
                stamp,
                at,
            });
        }
    }
    out.sort_by(|a, b| {
        b.at.partial_cmp(&a.at)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.name.cmp(&a.name))
    });
    Ok(out)
}

pub fn snapshots(data_dir: &Path) -> Result<Vec<PathBuf>, StoreError> {
    Ok(restore_points(data_dir)?
        .into_iter()
        .filter(|r| r.kind == "snapshot")
        .map(|r| r.path)
        .collect())
}

/// Three-state integrity check matching `test_backups.py::test_the_verdict_tells_a_bad_snapshot_from_one_it_could_not_open`.
pub fn integrity_verdict(path: &Path) -> IntegrityVerdict {
    match File::open(path).and_then(|mut f| {
        let mut buf = [0u8; 16];
        let mut got = 0;
        while got < 16 {
            let n = f.read(&mut buf[got..])?;
            if n == 0 {
                break;
            }
            got += n;
        }
        Ok((got, buf))
    }) {
        Ok((got, buf)) if got < 16 || &buf != b"SQLite format 3\0" => {
            return IntegrityVerdict::Failed("file is not a SQLite database".to_string());
        }
        Ok(_) => {}
        Err(e) => return IntegrityVerdict::Unchecked(e.to_string()),
    }
    let con = match Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY) {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let low = msg.to_ascii_lowercase();
            if low.contains("not a database") || low.contains("malformed") || low.contains("corrupt") {
                return IntegrityVerdict::Failed(msg);
            }
            return IntegrityVerdict::Unchecked(msg);
        }
    };
    let _ = con.execute_batch("PRAGMA busy_timeout=1000");
    match con.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0)) {
        Ok(val) if val.trim().eq_ignore_ascii_case("ok") => IntegrityVerdict::Ok,
        Ok(val) => IntegrityVerdict::Failed(val),
        Err(e) => {
            let msg = e.to_string();
            let low = msg.to_ascii_lowercase();
            if low.contains("not a database") || low.contains("malformed") || low.contains("corrupt") {
                IntegrityVerdict::Failed(msg)
            } else {
                IntegrityVerdict::Unchecked(msg)
            }
        }
    }
}

/// Three-state verdict before ever setting a live database aside.
pub fn corrupt_verdict(path: &Path) -> CorruptVerdict {
    match File::open(path).and_then(|mut f| {
        let mut buf = [0u8; 16];
        let _ = f.read(&mut buf)?;
        Ok(())
    }) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
            return CorruptVerdict::Unknown("this account may not read the file".to_string());
        }
        Err(e) => return CorruptVerdict::Unknown(e.to_string()),
    }
    let con = match Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY) {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let low = msg.to_ascii_lowercase();
            if low.contains("malformed") || low.contains("not a database") || low.contains("encrypted") {
                return CorruptVerdict::Corrupt(msg);
            }
            return CorruptVerdict::Unknown(msg);
        }
    };
    let _ = con.execute_batch("PRAGMA busy_timeout=2000");
    match con.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0)) {
        Ok(s) if s.trim().is_empty() || s.trim().eq_ignore_ascii_case("ok") => CorruptVerdict::Ok,
        Ok(s) => CorruptVerdict::Corrupt(s),
        Err(e) => {
            let msg = e.to_string();
            let low = msg.to_ascii_lowercase();
            if low.contains("malformed") || low.contains("not a database") || low.contains("encrypted") {
                CorruptVerdict::Corrupt(msg)
            } else {
                CorruptVerdict::Unknown(msg)
            }
        }
    }
}

/// Verify the newest snapshot (or `explicit`) read-only without copying it.
pub fn verify(data_dir: &Path, explicit: Option<&Path>, now: f64) -> BackupVerify {
    let points = match restore_points(data_dir) {
        Ok(p) => p,
        Err(e) => {
            return BackupVerify {
                ok: false,
                snapshot: String::new(),
                kind: String::new(),
                tag: String::new(),
                age_days: None,
                size_mb: None,
                rows: BackupCounts::default(),
                memory_files: 0,
                count: 0,
                error: e.to_string(),
            };
        }
    };
    let count = points.len();
    let target = explicit
        .map(PathBuf::from)
        .or_else(|| points.first().map(|p| p.path.clone()));
    let Some(snap) = target else {
        return BackupVerify {
            ok: false,
            snapshot: String::new(),
            kind: String::new(),
            tag: String::new(),
            age_days: None,
            size_mb: None,
            rows: BackupCounts::default(),
            memory_files: 0,
            count,
            error: "no backup has been taken yet".to_string(),
        };
    };
    let fname = snap
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_default();
    let (kind, tag, stamp) = classify_name(&fname).unwrap_or(("snapshot", String::new(), String::new()));
    if !snap.exists() {
        return BackupVerify {
            ok: false,
            snapshot: fname,
            kind: kind.to_string(),
            tag,
            age_days: None,
            size_mb: None,
            rows: BackupCounts::default(),
            memory_files: 0,
            count,
            error: "the newest snapshot is gone".to_string(),
        };
    }
    let meta = match fs::metadata(&snap) {
        Ok(m) => m,
        Err(e) => {
            return BackupVerify {
                ok: false,
                snapshot: fname,
                kind: kind.to_string(),
                tag,
                age_days: None,
                size_mb: None,
                rows: BackupCounts::default(),
                memory_files: 0,
                count,
                error: e.to_string(),
            };
        }
    };
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs_f64())
        .unwrap_or(now);
    let born = {
        let e = stamp_to_epoch(&stamp);
        if e > 0.0 { e } else { mtime }
    };
    let age_days = Some((((now - born) / 86_400.0) * 10.0).round() / 10.0);
    let size_mb = Some((((meta.len() as f64) / (1024.0 * 1024.0)) * 100.0).round() / 100.0);

    match integrity_verdict(&snap) {
        IntegrityVerdict::Ok => {}
        IntegrityVerdict::Failed(msg) => {
            return BackupVerify {
                ok: false,
                snapshot: fname,
                kind: kind.to_string(),
                tag,
                age_days,
                size_mb,
                rows: BackupCounts::default(),
                memory_files: 0,
                count,
                error: format!("its own integrity check failed: {msg}"),
            };
        }
        IntegrityVerdict::Unchecked(msg) => {
            let low = msg.to_ascii_lowercase();
            let err_txt = if low.contains("busy") || low.contains("locked") {
                "it is being written right now, so I cannot check it - ask again in a moment"
                    .to_string()
            } else {
                format!("could not open to check: {msg}")
            };
            return BackupVerify {
                ok: false,
                snapshot: fname,
                kind: kind.to_string(),
                tag,
                age_days,
                size_mb,
                rows: BackupCounts::default(),
                memory_files: 0,
                count,
                error: err_txt,
            };
        }
    }

    let mut rows = BackupCounts::default();
    if let Ok(con) = Connection::open_with_flags(&snap, OpenFlags::SQLITE_OPEN_READ_ONLY) {
        rows.schema = con
            .query_row("PRAGMA user_version", [], |r| r.get(0))
            .unwrap_or(0);
        rows.tables = con
            .query_row(
                "SELECT count(*) FROM sqlite_master WHERE type='table'",
                [],
                |r| r.get(0),
            )
            .unwrap_or(0);
        rows.messages = con
            .query_row("SELECT count(*) FROM messages", [], |r| r.get(0))
            .unwrap_or(0);
        rows.memory = con
            .query_row("SELECT count(*) FROM memory", [], |r| r.get(0))
            .unwrap_or(0);
    }

    let memory_files = if kind == "snapshot" && !stamp.is_empty() {
        let pfx = format!("{stamp}-");
        snap.parent()
            .and_then(|d| fs::read_dir(d).ok())
            .map(|rd| {
                rd.flatten()
                    .filter(|e| e.file_name().to_string_lossy().starts_with(&pfx))
                    .count()
            })
            .unwrap_or(0)
    } else {
        0
    };

    BackupVerify {
        ok: true,
        snapshot: fname,
        kind: kind.to_string(),
        tag,
        age_days,
        size_mb,
        rows,
        memory_files,
        count,
        error: String::new(),
    }
}

pub fn late(v: &BackupVerify, stale_days: f64) -> bool {
    !v.ok || v.age_days.unwrap_or(0.0) > stale_days
}

pub fn format_line(v: &BackupVerify) -> String {
    if v.snapshot.is_empty() {
        return "backup: none has been taken yet - the weekly job makes the first one.".to_string();
    }
    let age = v.age_days.unwrap_or(0.0);
    let size = v.size_mb.unwrap_or(0.0);
    let head = if v.kind == "pre-migration" {
        let tag = if v.tag.is_empty() {
            "a migration"
        } else {
            &v.tag
        };
        format!(
            "backup: newest is a pre-migration copy ({}), taken before {tag}, {age} days old, {size} MB",
            v.snapshot
        )
    } else {
        format!(
            "backup: newest {}, {age} days old, {size} MB",
            v.snapshot
        )
    };
    if v.ok {
        format!(
            "{head}, opens and passes its own integrity check (schema {}, {} messages, {} facts, {} memory files); {} kept.",
            v.rows.schema, v.rows.messages, v.rows.memory, v.memory_files, v.count
        )
    } else {
        let why = if v.error.is_empty() {
            "it did not verify"
        } else {
            &v.error
        };
        format!("{head}, but it did not verify: {why}. {} kept.", v.count)
    }
}

/// At boot: report missing/broken/stale backup at most once per day.
pub fn boot_line(store: &dyn Store, data_dir: &Path, now: f64, stale_days: f64) -> String {
    let v = verify(data_dir, None, now);
    if !late(&v, stale_days) {
        return String::new();
    }
    let today = stick_core::tz::day_in("UTC", now).unwrap_or_default();
    if store.kv_get(KV_SAID).ok().flatten().as_deref() == Some(today.as_str()) {
        return String::new();
    }
    let _ = store.kv_set(KV_SAID, &today);
    format_line(&v)
}

/// Whether a weekly snapshot should be taken now. A week after the newest
/// one, and at most one try in six hours so a failing disk is not hammered.
pub fn weekly_due(store: &dyn Store, data_dir: &Path, now: f64) -> bool {
    const WEEK_S: f64 = 7.0 * 86_400.0;
    const RETRY_S: f64 = 6.0 * 3600.0;
    let newest = restore_points(data_dir)
        .unwrap_or_default()
        .into_iter()
        .filter(|r| r.kind == "snapshot")
        .map(|r| stamp_to_epoch(&r.stamp))
        .fold(0.0, f64::max);
    if newest > 0.0 && now - newest < WEEK_S {
        return false;
    }
    let tried = store
        .kv_get("backup_tried_ts")
        .ok()
        .flatten()
        .and_then(|s| s.parse::<f64>().ok())
        .unwrap_or(0.0);
    if now - tried < RETRY_S {
        return false;
    }
    let _ = store.kv_set("backup_tried_ts", &now.to_string());
    true
}

/// Take a weekly online snapshot, verify its integrity (deleting only if the
/// check RAN and FAILED, keeping if unchecked), rotate to `KEEP_WEEKLY`, and
/// report whether off-host Telegram upload fits within `MAX_UPLOAD_BYTES`.
pub fn take_snapshot(db_path: &Path, data_dir: &Path, now: f64) -> Result<SnapshotOutcome, StoreError> {
    let bdir = data_dir.join("backups");
    fs::create_dir_all(&bdir).map_err(|e| StoreError::Io(e.to_string()))?;
    let stamp = stamp_utc(now as i64);
    let name = format!("stick-{stamp}.db");
    let dst = bdir.join(&name);

    let src = Connection::open_with_flags(db_path, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let mut out = Connection::open(&dst).map_err(|e| StoreError::Sqlite(e.to_string()))?;
    {
        let b = Backup::new(&src, &mut out).map_err(|e| StoreError::Sqlite(e.to_string()))?;
        b.run_to_completion(100, Duration::from_millis(5), None::<fn(rusqlite::backup::Progress)>)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    drop(out);
    drop(src);

    match integrity_verdict(&dst) {
        IntegrityVerdict::Failed(reason) => {
            let _ = fs::remove_file(&dst);
            let mut fields = serde_json::Map::new();
            fields.insert("file".to_string(), serde_json::json!(name));
            fields.insert("err".to_string(), serde_json::json!(reason));
            log_line(data_dir, "weekly_backup_bad", now, fields);
            Ok(SnapshotOutcome::BadIntegrity { name, reason })
        }
        IntegrityVerdict::Unchecked(reason) => {
            let mut fields = serde_json::Map::new();
            fields.insert("file".to_string(), serde_json::json!(name));
            fields.insert("err".to_string(), serde_json::json!(reason));
            log_line(data_dir, "weekly_backup_unchecked", now, fields);
            Ok(SnapshotOutcome::Unchecked { name, path: dst, reason })
        }
        IntegrityVerdict::Ok => {
            // Rotate weekly snapshots to KEEP_WEEKLY (keeping pre-migration copies intact).
            let mut snaps = restore_points(data_dir)?
                .into_iter()
                .filter(|r| r.kind == "snapshot")
                .collect::<Vec<_>>();
            if snaps.len() > KEEP_WEEKLY {
                for old in snaps.drain(KEEP_WEEKLY..) {
                    let _ = fs::remove_file(&old.path);
                    let pfx = format!("{}-", old.stamp);
                    if let Ok(rd) = fs::read_dir(&bdir) {
                        for e in rd.flatten() {
                            if e.file_name().to_string_lossy().starts_with(&pfx) {
                                let _ = fs::remove_file(e.path());
                            }
                        }
                    }
                }
            }
            let size_bytes = fs::metadata(&dst).map(|m| m.len()).unwrap_or(0);
            let upload_allowed = size_bytes <= MAX_UPLOAD_BYTES;
            if !upload_allowed {
                let mut fields = serde_json::Map::new();
                fields.insert("file".to_string(), serde_json::json!(name));
                fields.insert("size_mb".to_string(), serde_json::json!(size_bytes / (1024 * 1024)));
                log_line(data_dir, "backup_offhost_skip", now, fields);
            }
            Ok(SnapshotOutcome::Ok {
                name,
                path: dst,
                size_bytes,
                upload_allowed,
                kept: snaps.len(),
            })
        }
    }
}

/// Auto-restore up to 4 newest valid restore points into `db_path`.
/// Returns the restored filename when a good copy was put back, else `None`.
pub fn restore_newest_good(data_dir: &Path, db_path: &Path) -> Option<String> {
    let points = restore_points(data_dir).ok()?;
    let bdir = data_dir.join("backups");
    for r in points.into_iter().take(4) {
        if integrity_verdict(&r.path) != IntegrityVerdict::Ok {
            continue;
        }
        if fs::copy(&r.path, db_path).is_err() {
            continue;
        }
        if r.kind == "snapshot" {
            let pfx = format!("{}-", r.stamp);
            if let Ok(rd) = fs::read_dir(&bdir) {
                for entry in rd.flatten() {
                    let fname = entry.file_name().to_string_lossy().to_string();
                    if let Some(rest) = fname.strip_prefix(&pfx) {
                        let _ = fs::copy(entry.path(), data_dir.join(rest));
                    }
                }
            }
        }
        return Some(r.name);
    }
    None
}

/// Undoable manual restore from a named restore point: takes a safety copy of
/// the live DB first, verifies target integrity, copies files, and returns
/// `(from_name, safety_name)`.
pub fn restore_named_point(
    data_dir: &Path,
    db_path: &Path,
    wanted: &str,
) -> Result<(String, String), StoreError> {
    let points = restore_points(data_dir)?;
    let target = points
        .into_iter()
        .find(|r| r.name == wanted || r.name.eq_ignore_ascii_case(wanted))
        .ok_or_else(|| StoreError::Io("there is no copy by that name".to_string()))?;
    match integrity_verdict(&target.path) {
        IntegrityVerdict::Ok => {}
        IntegrityVerdict::Failed(msg) => {
            return Err(StoreError::Sqlite(format!(
                "its own integrity check fails: {msg}"
            )));
        }
        IntegrityVerdict::Unchecked(msg) => {
            return Err(StoreError::Io(format!("it will not open: {msg}")));
        }
    }
    let safety = migrations::backup(db_path, data_dir, "before-restore")?
        .ok_or_else(|| StoreError::Io("could not take safety copy before restore".to_string()))?;
    let safety_name = safety
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_default();
    for suf in ["-wal", "-shm"] {
        let p = PathBuf::from(format!("{}{suf}", db_path.display()));
        if p.exists() {
            let _ = fs::remove_file(p);
        }
    }
    fs::copy(&target.path, db_path).map_err(|e| StoreError::Io(e.to_string()))?;
    if target.kind == "snapshot" {
        let pfx = format!("{}-", target.stamp);
        if let Ok(rd) = fs::read_dir(data_dir.join("backups")) {
            for entry in rd.flatten() {
                let fname = entry.file_name().to_string_lossy().to_string();
                if let Some(rest) = fname.strip_prefix(&pfx) {
                    let _ = fs::copy(entry.path(), data_dir.join(rest));
                }
            }
        }
    }
    Ok((target.name, safety_name))
}
