//! Resource budgets: bound every growing table and directory, rolling counts
//! into `kv["budget:rolled:<store>"]` before deleting anything.
//!
//! Improvement over Python `budget.py::_memory`: excludes BOTH `pinned=1` AND
//! `standing=1` rows so undated money, obligation, and quantity facts (VISION
//! V35) are never compacted away when the memory table exceeds its cap.

use crate::SqliteStore;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use std::fs;
use std::path::Path;
use stick_core::tz;
use stick_core::StoreError;

pub const KV_ROLLED: &str = "budget:rolled:";
const DAY: f64 = 86_400.0;

pub const MAX_MESSAGES: i64 = 5_000;
pub const MAX_MESSAGE_DAYS: f64 = 30.0;
pub const MAX_AUDIT: i64 = 20_000;
pub const MAX_AUDIT_DAYS: f64 = 90.0;
pub const MAX_USAGE_DAYS: i64 = 400;
pub const MAX_RUNS: i64 = 5_000;
pub const MAX_RUN_DAYS: f64 = 30.0;
pub const MAX_MEMORY_ROWS: i64 = 2_000;
pub const MAX_MEMORY_BYTES: i64 = 4 * 1024 * 1024;
pub const OUT_MAX_MB: u64 = 200;
pub const OUT_MAX_AGE_D: f64 = 14.0;
pub const INBOX_MAX_MB: u64 = 500;
pub const INBOX_MAX_AGE_D: f64 = 30.0;
pub const SPLIT_MAX_MB: u64 = 200;
pub const SPLIT_MAX_AGE_D: f64 = 7.0;
pub const LOG_MAX_BYTES: u64 = 4 * 1024 * 1024;
pub const LOG_KEEP: usize = 3;

#[derive(Debug, Clone, PartialEq)]
pub struct BudgetAction {
    pub store: &'static str,
    pub before: String,
    pub after: String,
    pub rolled: Value,
}

fn count_query(c: &Connection, sql: &str, p: impl rusqlite::Params) -> i64 {
    c.query_row(sql, p, |r| r.get::<_, i64>(0)).unwrap_or(0)
}

fn record_rolled_counts(c: &Connection, name: &str, add: &Map<String, Value>) {
    if add.is_empty() {
        return;
    }
    let key = format!("{KV_ROLLED}{name}");
    let mut cur: Map<String, Value> = c
        .query_row("SELECT v FROM kv WHERE k=?", [&key], |r| r.get::<_, String>(0))
        .optional()
        .unwrap_or(None)
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    for (k, v) in add {
        if let Some(n) = v.as_i64() {
            let prev = cur.get(k).and_then(Value::as_i64).unwrap_or(0);
            cur.insert(k.clone(), json!(prev + n));
        } else {
            cur.insert(k.clone(), v.clone());
        }
    }
    // Keep newest 60 keys sorted lexicographically.
    if cur.len() > 60 {
        let mut keys: Vec<String> = cur.keys().cloned().collect();
        keys.sort();
        let drop_n = keys.len() - 60;
        for k in keys.into_iter().take(drop_n) {
            cur.remove(&k);
        }
    }
    if let Ok(ser) = serde_json::to_string(&Value::Object(cur)) {
        let _ = c.execute(
            "INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            params![key, ser],
        );
    }
}

fn note_cleaned(c: &Connection, names: &[String], now: f64) {
    if names.is_empty() {
        return;
    }
    let mut kept: Vec<Value> = c
        .query_row("SELECT v FROM kv WHERE k='files_cleaned'", [], |r| r.get::<_, String>(0))
        .optional()
        .unwrap_or(None)
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let stamp = now as i64;
    for name in names {
        kept.push(json!({"name": name, "at": stamp}));
    }
    if kept.len() > 500 {
        let start = kept.len() - 500;
        kept = kept[start..].to_vec();
    }
    if let Ok(ser) = serde_json::to_string(&kept) {
        let _ = c.execute(
            "INSERT INTO kv(k, v) VALUES('files_cleaned', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            [ser],
        );
    }
}

pub fn cleaned_lookup(store: &SqliteStore, name: &str) -> Option<f64> {
    let raw = store
        .with_conn(|c| {
            c.query_row("SELECT v FROM kv WHERE k='files_cleaned'", [], |r| r.get::<_, String>(0))
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
        .ok()??;
    let kept: Vec<Value> = serde_json::from_str(&raw).ok()?;
    for row in kept.iter().rev() {
        if row.get("name").and_then(Value::as_str) == Some(name) {
            return row.get("at").and_then(Value::as_f64);
        }
    }
    None
}

fn maybe_vacuum(c: &Connection, deleted: i64) {
    if deleted < 500 {
        return;
    }
    let free: i64 = c
        .query_row("PRAGMA freelist_count", [], |r| r.get(0))
        .unwrap_or(0);
    let pages: i64 = c
        .query_row("PRAGMA page_count", [], |r| r.get(0))
        .unwrap_or(0);
    if pages > 0 && (free as f64) / (pages as f64) >= 0.10 {
        let _ = c.execute_batch("VACUUM");
    }
}

fn dir_size_bytes(path: &Path) -> u64 {
    let Ok(rd) = fs::read_dir(path) else {
        return 0;
    };
    let mut total = 0u64;
    for entry in rd.flatten() {
        let p = entry.path();
        if p.is_dir() {
            total = total.saturating_add(dir_size_bytes(&p));
        } else if let Ok(m) = entry.metadata() {
            total = total.saturating_add(m.len());
        }
    }
    total
}

fn file_size_bytes(path: &Path) -> u64 {
    fs::metadata(path).map(|m| m.len()).unwrap_or(0)
}

fn file_count(path: &Path) -> usize {
    fs::read_dir(path).map(|rd| rd.flatten().count()).unwrap_or(0)
}

/// Enforce all table and folder bounds. When `dry` is true, reports what would
/// be rolled up/removed without mutating anything.
pub fn enforce(store: &SqliteStore, now: f64, dry: bool) -> Vec<BudgetAction> {
    let data_dir = store.data_dir.clone();
    let mut actions = Vec::new();
    let _ = store.with_conn(|c| {
        if let Some(a) = enforce_messages(c, now, dry) {
            actions.push(a);
        }
        if let Some(a) = enforce_audit(c, now, dry) {
            actions.push(a);
        }
        if let Some(a) = enforce_usage(c, now, dry) {
            actions.push(a);
        }
        if let Some(a) = enforce_runs(c, now, dry) {
            actions.push(a);
        }
        if let Some(a) = enforce_memory(c, now, dry) {
            actions.push(a);
        }
        if let Some(a) = sweep_dir(c, &data_dir.join("out"), "out", now, dry, OUT_MAX_AGE_D, OUT_MAX_MB, None) {
            actions.push(a);
        }
        if let Some(a) = sweep_dir(c, &data_dir.join("inbox"), "inbox", now, dry, INBOX_MAX_AGE_D, INBOX_MAX_MB, None) {
            actions.push(a);
        }
        if let Some(a) = sweep_dir(
            c,
            &data_dir.join("out").join("split"),
            "split",
            now,
            dry,
            SPLIT_MAX_AGE_D,
            SPLIT_MAX_MB,
            Some(".part"),
        ) {
            actions.push(a);
        }
        if let Some(a) = enforce_logs(c, &data_dir, dry) {
            actions.push(a);
        }
        Ok(())
    });
    actions
}

fn enforce_messages(c: &Connection, now: f64, dry: bool) -> Option<BudgetAction> {
    let before = count_query(c, "SELECT count(*) FROM messages", []);
    let cutoff = now - (MAX_MESSAGE_DAYS - 1.0) * DAY;
    let mut rolled = Map::new();
    let mut old_count = 0i64;
    if let Ok(mut stmt) = c.prepare(
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch'), count(*) FROM messages WHERE ts < ? GROUP BY 1",
    ) {
        if let Ok(rows) = stmt.query_map([cutoff], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))) {
            for (d, n) in rows.flatten() {
                old_count += n;
                rolled.insert(format!("messages:{d}"), json!(n));
            }
        }
    }
    let kept = count_query(c, "SELECT count(*) FROM messages WHERE ts >= ?", [cutoff]);
    let extra = (kept - MAX_MESSAGES).max(0);
    if old_count == 0 && extra == 0 {
        return None;
    }
    if extra > 0 {
        rolled.insert("messages:over_cap".to_string(), json!(extra));
    }
    if !dry {
        record_rolled_counts(c, "messages", &rolled);
        let _ = c.execute("DELETE FROM messages WHERE ts < ?", [cutoff]);
        if extra > 0 {
            let _ = c.execute(
                "DELETE FROM messages WHERE id IN (SELECT id FROM messages ORDER BY ts ASC, id ASC LIMIT ?)",
                [extra],
            );
        }
        maybe_vacuum(c, old_count + extra);
    }
    let after = if dry {
        before
    } else {
        count_query(c, "SELECT count(*) FROM messages", [])
    };
    Some(BudgetAction {
        store: "messages",
        before: before.to_string(),
        after: after.to_string(),
        rolled: Value::Object(rolled),
    })
}

fn enforce_audit(c: &Connection, now: f64, dry: bool) -> Option<BudgetAction> {
    let before = count_query(c, "SELECT count(*) FROM audit", []);
    let cutoff = now - (MAX_AUDIT_DAYS - 1.0) * DAY;
    let mut rolled = Map::new();
    let mut old_count = 0i64;
    if let Ok(mut stmt) = c.prepare(
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch'), action, count(*) FROM audit WHERE ts < ? GROUP BY 1, 2",
    ) {
        if let Ok(rows) = stmt.query_map([cutoff], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?, r.get::<_, i64>(2)?))
        }) {
            for (d, act, n) in rows.flatten() {
                old_count += n;
                rolled.insert(format!("audit:{d}:{act}"), json!(n));
            }
        }
    }
    let kept = count_query(c, "SELECT count(*) FROM audit WHERE ts >= ?", [cutoff]);
    let extra = (kept - MAX_AUDIT).max(0);
    if old_count == 0 && extra == 0 {
        return None;
    }
    if extra > 0 {
        rolled.insert("audit:over_cap".to_string(), json!(extra));
    }
    if !dry {
        record_rolled_counts(c, "audit", &rolled);
        let _ = c.execute("DELETE FROM audit WHERE ts < ?", [cutoff]);
        if extra > 0 {
            let _ = c.execute(
                "DELETE FROM audit WHERE id IN (SELECT id FROM audit ORDER BY ts ASC, id ASC LIMIT ?)",
                [extra],
            );
        }
        maybe_vacuum(c, old_count + extra);
    }
    let after = if dry {
        before
    } else {
        count_query(c, "SELECT count(*) FROM audit", [])
    };
    Some(BudgetAction {
        store: "audit",
        before: before.to_string(),
        after: after.to_string(),
        rolled: Value::Object(rolled),
    })
}

fn enforce_usage(c: &Connection, now: f64, dry: bool) -> Option<BudgetAction> {
    let before = count_query(c, "SELECT count(*) FROM usage", []);
    let keep = tz::day_offset("UTC", now, MAX_USAGE_DAYS - 1).ok()?;
    let mut rolled = Map::new();
    let mut row_count = 0i64;
    if let Ok(mut stmt) = c.prepare(
        "SELECT substr(day,1,7), SUM(calls), SUM(prompt), SUM(completion), SUM(cost) \
         FROM usage WHERE day < ? GROUP BY 1",
    ) {
        if let Ok(rows) = stmt.query_map([&keep], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, i64>(1)?,
                r.get::<_, i64>(2)?,
                r.get::<_, i64>(3)?,
                r.get::<_, f64>(4)?,
            ))
        }) {
            for (m, calls, prompt, completion, cost) in rows.flatten() {
                row_count += 1;
                rolled.insert(
                    format!("usage:{m}"),
                    json!({
                        "calls": calls,
                        "prompt": prompt,
                        "completion": completion,
                        "cost": (cost * 10_000.0).round() / 10_000.0,
                    }),
                );
            }
        }
    }
    if row_count == 0 {
        return None;
    }
    if !dry {
        record_rolled_counts(c, "usage", &rolled);
        let _ = c.execute("DELETE FROM usage WHERE day < ?", [&keep]);
        maybe_vacuum(c, row_count);
    }
    let after = if dry {
        before
    } else {
        count_query(c, "SELECT count(*) FROM usage", [])
    };
    Some(BudgetAction {
        store: "usage",
        before: before.to_string(),
        after: after.to_string(),
        rolled: Value::Object(rolled),
    })
}

fn enforce_runs(c: &Connection, now: f64, dry: bool) -> Option<BudgetAction> {
    let before = count_query(c, "SELECT count(*) FROM schedule_runs", []);
    let cutoff = now - (MAX_RUN_DAYS - 1.0) * DAY;
    let mut rolled = Map::new();
    let mut old_count = 0i64;
    if let Ok(mut stmt) = c.prepare(
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch'), status, count(*) FROM schedule_runs WHERE ts < ? GROUP BY 1, 2",
    ) {
        if let Ok(rows) = stmt.query_map([cutoff], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?, r.get::<_, i64>(2)?))
        }) {
            for (d, st, n) in rows.flatten() {
                old_count += n;
                rolled.insert(format!("runs:{d}:{st}"), json!(n));
            }
        }
    }
    let kept = count_query(c, "SELECT count(*) FROM schedule_runs WHERE ts >= ?", [cutoff]);
    let extra = (kept - MAX_RUNS).max(0);
    if old_count == 0 && extra == 0 {
        return None;
    }
    if extra > 0 {
        rolled.insert("runs:over_cap".to_string(), json!(extra));
    }
    if !dry {
        record_rolled_counts(c, "schedule_runs", &rolled);
        let _ = c.execute("DELETE FROM schedule_runs WHERE ts < ?", [cutoff]);
        if extra > 0 {
            let _ = c.execute(
                "DELETE FROM schedule_runs WHERE id IN (SELECT id FROM schedule_runs ORDER BY ts ASC, id ASC LIMIT ?)",
                [extra],
            );
        }
        maybe_vacuum(c, old_count + extra);
    }
    let after = if dry {
        before
    } else {
        count_query(c, "SELECT count(*) FROM schedule_runs", [])
    };
    Some(BudgetAction {
        store: "schedule_runs",
        before: before.to_string(),
        after: after.to_string(),
        rolled: Value::Object(rolled),
    })
}

fn enforce_memory(c: &Connection, now: f64, dry: bool) -> Option<BudgetAction> {
    let before = count_query(c, "SELECT count(*) FROM memory", []);
    // Protect BOTH pinned AND standing rows (VISION V35).
    let total = count_query(
        c,
        "SELECT count(*) FROM memory WHERE pinned=0 AND standing=0",
        [],
    );
    let bytes = count_query(
        c,
        "SELECT COALESCE(SUM(length(text)), 0) FROM memory WHERE pinned=0 AND standing=0",
        [],
    );
    if total <= MAX_MEMORY_ROWS && bytes <= MAX_MEMORY_BYTES {
        return None;
    }
    let over = (total - MAX_MEMORY_ROWS).max(0);
    let take = over.max(total / 4);
    let mut rows = Vec::new();
    if let Ok(mut stmt) = c.prepare(
        "SELECT id, text FROM memory WHERE pinned=0 AND standing=0 ORDER BY id ASC LIMIT ?",
    ) {
        if let Ok(iter) = stmt.query_map([take], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))) {
            for item in iter.flatten() {
                rows.push(item);
            }
        }
    }
    if rows.is_empty() {
        return None;
    }
    let month = tz::day_in("UTC", now)
        .map(|d| d[..7].to_string())
        .unwrap_or_else(|_| "unknown".to_string());
    let key_name = format!("memory:{month}");
    let mut rolled = Map::new();
    rolled.insert(key_name.clone(), json!(rows.len()));
    if !dry {
        let kv_key = format!("{KV_ROLLED}memory");
        let mut cur: Map<String, Value> = c
            .query_row("SELECT v FROM kv WHERE k=?", [&kv_key], |r| r.get::<_, String>(0))
            .optional()
            .unwrap_or(None)
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default();
        let mut items: Vec<Value> = cur
            .get(&key_name)
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        for (rid, txt) in &rows {
            let short: String = txt.trim().chars().take(120).collect();
            items.push(json!({"id": rid, "text": short}));
        }
        cur.insert(key_name, Value::Array(items));
        if let Ok(ser) = serde_json::to_string(&Value::Object(cur)) {
            let _ = c.execute(
                "INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                params![kv_key, ser],
            );
        }
        for (rid, txt) in &rows {
            let _ = c.execute(
                "INSERT INTO memory_fts(memory_fts, rowid, text) VALUES ('delete', ?, ?)",
                params![rid, txt],
            );
            let _ = c.execute("DELETE FROM memory WHERE id=?", [rid]);
        }
    }
    let after = if dry {
        before
    } else {
        count_query(c, "SELECT count(*) FROM memory", [])
    };
    Some(BudgetAction {
        store: "memory",
        before: before.to_string(),
        after: after.to_string(),
        rolled: Value::Object(rolled),
    })
}

#[allow(clippy::too_many_arguments)]
fn sweep_dir(
    c: &Connection,
    dir: &Path,
    name: &'static str,
    now: f64,
    dry: bool,
    max_age_d: f64,
    max_mb: u64,
    only_contains: Option<&str>,
) -> Option<BudgetAction> {
    if !dir.is_dir() {
        return None;
    }
    let cutoff = now - max_age_d * DAY;
    let before = format!("{} files", file_count(dir));
    let mut files = Vec::new();
    if let Ok(rd) = fs::read_dir(dir) {
        for entry in rd.flatten() {
            let p = entry.path();
            if !p.is_file() {
                continue;
            }
            let fname = entry.file_name().to_string_lossy().to_string();
            if let Some(sub) = only_contains {
                if !fname.contains(sub) {
                    continue;
                }
            }
            let Ok(meta) = entry.metadata() else {
                continue;
            };
            let mtime = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_secs_f64())
                .unwrap_or(now);
            files.push((mtime, meta.len(), p, fname));
        }
    }
    let mut gone = 0u64;
    let mut freed = 0u64;
    let mut names = Vec::new();
    let mut remaining = Vec::new();
    for (mtime, size, p, fname) in files {
        if mtime < cutoff {
            if !dry {
                if fs::remove_file(&p).is_ok() {
                    names.push(fname);
                    gone += 1;
                    freed += size;
                } else {
                    remaining.push((mtime, size, p, fname));
                }
            } else {
                gone += 1;
                freed += size;
            }
        } else {
            remaining.push((mtime, size, p, fname));
        }
    }
    let mut total: u64 = remaining.iter().map(|(_, s, _, _)| *s).sum();
    let cap = max_mb * 1024 * 1024;
    remaining.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    for (_mtime, size, p, fname) in remaining {
        if total <= cap {
            break;
        }
        if dry {
            total = total.saturating_sub(size);
            gone += 1;
            freed += size;
        } else if fs::remove_file(&p).is_ok() {
            names.push(fname);
            total = total.saturating_sub(size);
            gone += 1;
            freed += size;
        }
    }
    if gone == 0 {
        return None;
    }
    let mut rolled = Map::new();
    rolled.insert("files".to_string(), json!(gone));
    rolled.insert("bytes".to_string(), json!(freed));
    if !dry {
        note_cleaned(c, &names, now);
        record_rolled_counts(c, name, &rolled);
    }
    let after = format!("{} files", file_count(dir));
    Some(BudgetAction {
        store: name,
        before,
        after,
        rolled: Value::Object(rolled),
    })
}

fn rotate_one_log(data_dir: &Path, file_name: &str) -> u64 {
    let path = data_dir.join(file_name);
    let size = file_size_bytes(&path);
    if size <= LOG_MAX_BYTES {
        return 0;
    }
    for i in (1..LOG_KEEP).rev() {
        let src = data_dir.join(format!("{file_name}.{i}"));
        let dst = data_dir.join(format!("{file_name}.{}", i + 1));
        if src.exists() {
            let _ = fs::rename(&src, &dst);
        }
    }
    let first = data_dir.join(format!("{file_name}.1"));
    if fs::rename(&path, &first).is_err() {
        return 0;
    }
    let _ = fs::write(&path, b"");
    size
}

fn enforce_logs(c: &Connection, data_dir: &Path, dry: bool) -> Option<BudgetAction> {
    let before = format!("{} KB", file_size_bytes(&data_dir.join("log.jsonl")) / 1024);
    let mut total = 0u64;
    let mut files = Map::new();
    for name in ["log.jsonl", "crash.log"] {
        let p = data_dir.join(name);
        let sz = file_size_bytes(&p);
        if sz > LOG_MAX_BYTES {
            if dry {
                total += sz;
                files.insert(name.to_string(), json!(sz));
            } else {
                let r = rotate_one_log(data_dir, name);
                if r > 0 {
                    total += r;
                    files.insert(name.to_string(), json!(r));
                }
            }
        }
    }
    if total == 0 {
        return None;
    }
    let mut rolled = Map::new();
    rolled.insert("rotated_bytes".to_string(), json!(total));
    if !dry {
        record_rolled_counts(c, "log", &rolled);
        record_rolled_counts(c, "log_files", &files);
    }
    rolled.insert("files".to_string(), Value::Object(files));
    let after = format!("{} KB", file_size_bytes(&data_dir.join("log.jsonl")) / 1024);
    Some(BudgetAction {
        store: "log",
        before,
        after,
        rolled: Value::Object(rolled),
    })
}

pub fn report(store: &SqliteStore, _now: f64) -> Vec<String> {
    let data_dir = &store.data_dir;
    let mut lines = Vec::new();
    let _ = store.with_conn(|c| {
        lines.push(format!(
            "messages: {} rows (rule: 30 days, max {MAX_MESSAGES})",
            count_query(c, "SELECT count(*) FROM messages", [])
        ));
        lines.push(format!(
            "audit: {} rows (rule: 90 days, max {MAX_AUDIT})",
            count_query(c, "SELECT count(*) FROM audit", [])
        ));
        lines.push(format!(
            "usage: {} rows (rule: {MAX_USAGE_DAYS} days, older months rolled into kv)",
            count_query(c, "SELECT count(*) FROM usage", [])
        ));
        lines.push(format!(
            "schedule_runs: {} rows (rule: 30 days, max {MAX_RUNS})",
            count_query(c, "SELECT count(*) FROM schedule_runs", [])
        ));
        lines.push(format!(
            "memory: {} rows (rule: max {MAX_MEMORY_ROWS} unpinned non-standing / 4 MB)",
            count_query(c, "SELECT count(*) FROM memory", [])
        ));
        Ok(())
    });
    let out_dir = data_dir.join("out");
    lines.push(format!(
        "out: {} files, {} MB (rule: 14 days, max {OUT_MAX_MB} MB)",
        file_count(&out_dir),
        dir_size_bytes(&out_dir) / (1024 * 1024)
    ));
    lines.push(format!(
        "log: {} KB (rule: 4 MB each, {LOG_KEEP} kept)",
        file_size_bytes(&data_dir.join("log.jsonl")) / 1024
    ));
    lines.push(format!(
        "db: {} KB, data dir: {} MB",
        file_size_bytes(store.db_path()) / 1024,
        dir_size_bytes(data_dir) / (1024 * 1024)
    ));
    lines
}
