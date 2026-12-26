//! Drop-in SQLite store (`rusqlite` bundled with FTS5) implementing
//! `stick_core::Store` over the exact Python `stick.db` schema.

#![deny(unsafe_code)]

pub mod appstore;
pub mod backup;
pub mod budget;
pub mod decay;
mod recall_people;
pub mod ftsquery;
pub mod memory;
pub mod memory_rules;
pub mod migrations;
pub mod ops;
pub mod phase6;
pub mod provenance;
pub mod retention;
pub mod rollup;
pub mod schema;
pub mod usage;

use migrations::MigrationReport;
use rusqlite::{params, Connection, OptionalExtension};
use schema::SCHEMA;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use stick_core::redact::redact_literals;
use stick_core::{
    AppEventRow, AppHistoryRow, AuditRow, BoardTaskRow, CommitmentRow, ConstraintRow, DecisionRow,
    DeliveryRow, DocumentChunk, FactHistoryChain, GoalRow, HeldMessageRow, HistoryRow, MemoryRow,
    MemoryWriteOutcome, MemoryWriteRequest, PhotoCacheRow, ProjectRow, RecallExplain,
    RecallOptions, ReminderRow, ScheduleIncidentRow, ScheduleRow, ScheduleRunRow, SentFileRow,
    Store, StoreError, SummaryVersionRow, TaskEvent, TaskNote, TaskRow, TodoRow, UsageDayRow,
    UsageDayTotal, UsageProviderRow, WatchRow,
};

const WAL_AUTOCHECKPOINT_PAGES: i64 = 1000;

pub struct SqliteStore {
    data_dir: PathBuf,
    db_path: PathBuf,
    conn: Mutex<Connection>,
    /// His timezone: the day a fact was told is his day.
    timezone: std::sync::RwLock<String>,
    pub migration: MigrationReport,
    pub recovered_from: Option<String>,
    pub restored_backup: Option<String>,
}

impl SqliteStore {
    /// Open or create `<data_dir>/stick.db` following Python's exact open order:
    /// 1. Check `PRAGMA user_version` (`TooNew` before any DDL runs).
    /// 2. Execute `SCHEMA`.
    /// 3. Apply numbered migrations `1..=7`.
    /// 4. Run idempotent `add_missing_columns`.
    /// 5. Build post-adoption indexes.
    /// 6. Verify `missing_columns` is empty.
    /// 7. Install `vault_fts` unindex triggers.
    pub fn set_timezone(&self, tz: &str) {
        *self.timezone.write().unwrap_or_else(|e| e.into_inner()) = tz.to_string();
    }

    pub fn open(data_dir: impl AsRef<Path>) -> Result<Self, StoreError> {
        let data_dir = data_dir.as_ref().to_path_buf();
        fs::create_dir_all(&data_dir).map_err(|e| StoreError::Io(e.to_string()))?;
        fs::create_dir_all(data_dir.join("out")).map_err(|e| StoreError::Io(e.to_string()))?;

        let db_path = data_dir.join("stick.db");
        let mut recovered_from: Option<String> = None;
        let mut restored_backup: Option<String> = None;

        // Detect confirmed corruption before opening for DDL; never rename on
        // permission or transient I/O errors.
        if db_path.exists() {
            if let backup::CorruptVerdict::Corrupt(why) = backup::corrupt_verdict(&db_path) {
                let now_secs = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.as_secs() as i64)
                    .unwrap_or(0);
                let stamp = stick_core::log::stamp_utc(now_secs);
                let aside = format!("{}.corrupt-{stamp}", db_path.display());
                for suf in ["", "-wal", "-shm"] {
                    let src = PathBuf::from(format!("{}{suf}", db_path.display()));
                    if src.exists() {
                        let dst = PathBuf::from(format!("{aside}{suf}"));
                        let _ = fs::rename(&src, &dst);
                    }
                }
                recovered_from = Some(aside.clone());
                restored_backup = backup::restore_newest_good(&data_dir, &db_path);
                let mut fields = serde_json::Map::new();
                fields.insert("aside".to_string(), serde_json::json!(aside));
                fields.insert("why".to_string(), serde_json::json!(why));
                fields.insert(
                    "restored".to_string(),
                    serde_json::json!(restored_backup.as_deref().unwrap_or("empty")),
                );
                stick_core::log::log_line(
                    &data_dir,
                    "store_corruption_set_aside",
                    now_secs as f64,
                    fields,
                );
            }
        }

        let conn = Connection::open(&db_path).map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let _ = conn.execute_batch(&format!(
            "PRAGMA journal_mode=WAL; PRAGMA busy_timeout=3000; PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES};"
        ));

        // 1. Refuse newer schema BEFORE executing any DDL.
        let found = migrations::version(&conn)?;
        if found > migrations::CURRENT {
            return Err(StoreError::TooNew {
                found,
                known: migrations::CURRENT,
            });
        }

        // 2. Ensure schema tables/indexes/FTS5 virtual tables exist.
        conn.execute_batch(SCHEMA)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;

        // 3. Apply numbered migrations 1..=7.
        let mut report = migrations::apply(&conn, &db_path, &data_dir, SCHEMA)?;

        // 4. Adopt any column added to SCHEMA without a version bump.
        for col in migrations::add_missing_columns(&conn, SCHEMA)? {
            if !report.columns_added.contains(&col) {
                report.columns_added.push(col);
            }
        }

        // 5. Build indexes that depend on adopted columns.
        migrations::ensure_post_adoption_indexes(&conn)?;

        // 6. Fail fast if any declared column is still missing.
        let missing = migrations::missing_columns(&conn, SCHEMA)?;
        if !missing.is_empty() {
            return Err(StoreError::SchemaIncomplete {
                missing: missing.join(", "),
            });
        }

        // 7. Keep vault_fts in sync on deletes.
        migrations::ensure_vault_triggers(&conn)?;

        // 8. Ensure app_outbox, app_history (+FTS5), and goals exist without bumping user_version.
        appstore::ensure_tables(&conn)?;

        Ok(Self {
            data_dir,
            db_path,
            conn: Mutex::new(conn),
            timezone: std::sync::RwLock::new("UTC".to_string()),
            migration: report,
            recovered_from,
            restored_backup,
        })
    }

    /// Take an integrity-checked online snapshot of the live store.
    pub fn take_backup_snapshot(&self, now: f64) -> Result<backup::SnapshotOutcome, StoreError> {
        backup::take_snapshot(&self.db_path, &self.data_dir, now)
    }

    fn restore_from_point_inner(
        &self,
        name: &str,
    ) -> Result<(String, String, MigrationReport), StoreError> {
        let mut g = self.conn.lock().unwrap_or_else(|e| e.into_inner());
        // Close the live WAL connection before replacing stick.db and deleting -wal/-shm.
        let placeholder =
            Connection::open_in_memory().map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let old = std::mem::replace(&mut *g, placeholder);
        drop(old);
        let (from, safety) = match backup::restore_named_point(&self.data_dir, &self.db_path, name) {
            Ok(pair) => pair,
            Err(e) => {
                if let Ok(reopened) = Connection::open(&self.db_path) {
                    let _ = reopened.execute_batch(&format!(
                        "PRAGMA journal_mode=WAL; PRAGMA busy_timeout=3000; PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES};"
                    ));
                    *g = reopened;
                }
                return Err(e);
            }
        };
        let fresh =
            Connection::open(&self.db_path).map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let _ = fresh.execute_batch(&format!(
            "PRAGMA journal_mode=WAL; PRAGMA busy_timeout=3000; PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES};"
        ));
        fresh
            .execute_batch(SCHEMA)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let report = migrations::apply(&fresh, &self.db_path, &self.data_dir, SCHEMA)?;
        let _ = migrations::add_missing_columns(&fresh, SCHEMA)?;
        migrations::ensure_post_adoption_indexes(&fresh)?;
        migrations::ensure_vault_triggers(&fresh)?;
        appstore::ensure_tables(&fresh)?;
        *g = fresh;
        Ok((from, safety, report))
    }

    /// Undoable manual restore from a named restore point in `data/backups`.
    pub fn restore_from_point(&mut self, name: &str) -> Result<(String, String), StoreError> {
        let (from, safety, report) = self.restore_from_point_inner(name)?;
        self.migration = report;
        self.restored_backup = Some(from.clone());
        Ok((from, safety))
    }

    pub fn db_path(&self) -> &Path {
        &self.db_path
    }

    /// Run a closure with direct access to the guarded SQLite connection (used
    /// by migration/parity tests and future store subsystems).
    pub fn with_conn<T>(&self, f: impl FnOnce(&Connection) -> Result<T, StoreError>) -> Result<T, StoreError> {
        let g = self.conn.lock().unwrap_or_else(|e| e.into_inner());
        f(&g)
    }

    /// Verify FTS5 works by querying `memory_fts`.
    pub fn fts5_available(&self) -> bool {
        self.with_conn(|c| {
            c.query_row("SELECT count(*) FROM memory_fts", [], |r| r.get::<_, i64>(0))
                .map(|_| true)
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
        .unwrap_or(false)
    }

    /// Undo the newest migration (delegates to `migrations::downgrade`).
    pub fn downgrade_last(&self) -> Result<(i64, i64, String, String), StoreError> {
        self.with_conn(|c| migrations::downgrade(c, &self.db_path, &self.data_dir))
    }
}

impl Store for SqliteStore {
    fn data_dir(&self) -> &Path {
        &self.data_dir
    }

    fn db_path(&self) -> Option<std::path::PathBuf> {
        Some(self.db_path.clone())
    }

    fn restore_from_point(&self, name: &str) -> Result<(String, String), StoreError> {
        let (from, safety, _report) = self.restore_from_point_inner(name)?;
        Ok((from, safety))
    }

    fn schema_version(&self) -> Result<i64, StoreError> {
        self.with_conn(migrations::version)
    }

    fn kv_get(&self, key: &str) -> Result<Option<String>, StoreError> {
        self.with_conn(|c| {
            c.query_row("SELECT v FROM kv WHERE k=?", [key], |row| row.get(0))
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn kv_set(&self, key: &str, value: &str) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                params![key, value],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn kv_del(&self, key: &str) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute("DELETE FROM kv WHERE k=?", [key])
                .map(|_| ())
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn add_message(
        &self,
        session: &str,
        role: &str,
        content: &str,
        msg_id: Option<i64>,
        now: f64,
    ) -> Result<Option<i64>, StoreError> {
        let content = redact_literals(content);
        self.with_conn(|c| {
            if role == "assistant" {
                let last: Option<(String, String, f64)> = c
                    .query_row(
                        "SELECT role, content, ts FROM messages WHERE session=? ORDER BY id DESC LIMIT 1",
                        [session],
                        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                    )
                    .optional()
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                if let Some((lr, lc, lts)) = last {
                    if lr == "assistant" && lc == content && (now - lts) < 5.0 {
                        return Ok(None);
                    }
                }
            }
            if role == "user" {
                if let Some(mid) = msg_id {
                    let existing: Option<i64> = c
                        .query_row(
                            "SELECT id FROM messages WHERE session=? AND role='user' AND msg_id=? ORDER BY id LIMIT 1",
                            params![session, mid],
                            |r| r.get(0),
                        )
                        .optional()
                        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                    if existing.is_some() {
                        return Ok(existing);
                    }
                }
            }
            c.execute(
                "INSERT INTO messages(session, role, content, ts, msg_id) VALUES (?, ?, ?, ?, ?)",
                params![session, role, content, now, msg_id],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let id = c.last_insert_rowid();
            let idx_text: String = content
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .chars()
                .take(2000)
                .collect();
            if !idx_text.is_empty() {
                c.execute(
                    "INSERT INTO vault_fts(source, ref, text) VALUES ('message', ?, ?)",
                    params![id.to_string(), idx_text],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            Ok(Some(id))
        })
    }

    fn history(&self, session: &str, limit: usize) -> Result<Vec<HistoryRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT role, content FROM (SELECT id, role, content FROM messages WHERE session=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map(params![session, limit as i64], |r| {
                    Ok(HistoryRow {
                        role: r.get(0)?,
                        content: r.get(1)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn task_create(
        &self,
        title: &str,
        brief: &str,
        origin_msg: Option<i64>,
        depth: i64,
        parent_id: Option<i64>,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO tasks(origin_msg, depth, parent_id, title, brief, created) VALUES (?,?,?,?,?,?)",
                params![origin_msg, depth, parent_id, title, brief, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    fn task_finish(
        &self,
        task_id: i64,
        status: &str,
        result: &str,
        files_json: &str,
        result_kind: &str,
        now: f64,
    ) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                // A new result is owed to him even if an earlier report (a blocker,
                // a wait) already went out for this job.
                "UPDATE tasks SET status=?, result=?, files=?, finished=?, result_kind=?, delivered=0 WHERE id=?",
                params![status, result, files_json, now, result_kind, task_id],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            c.execute("DELETE FROM kv WHERE k=?", [format!("task_ckpt_{task_id}")])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(())
        })
    }

    fn running_tasks(&self) -> Result<Vec<TaskRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                     FROM tasks WHERE status='running' ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_task_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn cancel_running_tasks(&self, now: f64) -> Result<Vec<TaskRow>, StoreError> {
        let active = self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                     FROM tasks WHERE status IN ('running', 'waiting', 'stuck') ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_task_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })?;
        if active.is_empty() {
            return Ok(Vec::new());
        }
        self.with_conn(|c| {
            c.execute(
                "UPDATE tasks SET status='cancelled', result='stopped by owner', finished=? WHERE status IN ('running', 'waiting', 'stuck')",
                [now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            for t in &active {
                let _ = c.execute("DELETE FROM kv WHERE k=?", [format!("task_ckpt_{}", t.id)]);
            }
            Ok(())
        })?;
        Ok(active)
    }

    fn park_running_tasks(&self, _now: f64) -> Result<Vec<TaskRow>, StoreError> {
        let active = self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                     FROM tasks WHERE status IN ('running', 'waiting', 'stuck') ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_task_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })?;
        if active.is_empty() {
            return Ok(Vec::new());
        }
        self.with_conn(|c| {
            c.execute(
                "UPDATE tasks SET status='parked', result='paused by owner' WHERE status IN ('running', 'waiting', 'stuck')",
                [],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(())
        })?;
        Ok(active)
    }

    fn task_get(&self, task_id: i64) -> Result<Option<TaskRow>, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                 FROM tasks WHERE id=?",
                [task_id],
                map_task_row,
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn recent_tasks(&self, limit: usize) -> Result<Vec<TaskRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                     FROM tasks ORDER BY id DESC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([limit as i64], map_task_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn tasks_by_status(&self, status: &str) -> Result<Vec<TaskRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                     FROM tasks WHERE status=? ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([status], map_task_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn task_set_status(
        &self,
        task_id: i64,
        status: &str,
        result: Option<&str>,
    ) -> Result<(), StoreError> {
        self.with_conn(|c| {
            if let Some(res) = result {
                c.execute(
                    "UPDATE tasks SET status=?, result=? WHERE id=?",
                    params![status, redact_literals(res), task_id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            } else {
                c.execute(
                    "UPDATE tasks SET status=? WHERE id=?",
                    params![status, task_id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            Ok(())
        })
    }

    fn task_mark_delivered(&self, task_id: i64) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute("UPDATE tasks SET delivered=1 WHERE id=?", [task_id])
                .map(|_| ())
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn task_mark_ack_sent(&self, task_id: i64) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute("UPDATE tasks SET ack_sent=1 WHERE id=?", [task_id])
                .map(|_| ())
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn undelivered_finished_tasks(&self) -> Result<Vec<TaskRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, origin_msg, depth, parent_id, title, brief, status, files, result, result_kind, created, finished, delivered, ack_sent \
                     FROM tasks WHERE status IN ('done', 'partial', 'blocked', 'failed') AND delivered=0 ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_task_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn cancel_task(
        &self,
        task_id: i64,
        reason: &str,
        now: f64,
    ) -> Result<Option<TaskRow>, StoreError> {
        let existing = self.task_get(task_id)?;
        let Some(row) = existing else {
            return Ok(None);
        };
        if !matches!(row.status.as_str(), "running" | "waiting" | "stuck" | "parked") {
            return Ok(None);
        }
        self.with_conn(|c| {
            c.execute(
                "UPDATE tasks SET status='cancelled', result=?, finished=? WHERE id=?",
                params![reason, now, task_id],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let _ = c.execute("DELETE FROM kv WHERE k=?", [format!("task_ckpt_{task_id}")]);
            Ok(())
        })?;
        Ok(Some(row))
    }

    fn task_note_add(
        &self,
        task_id: i64,
        text: &str,
        kind: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO task_notes(task_id, text, ts, consumed, kind) VALUES (?, ?, ?, 0, ?)",
                params![task_id, safe, now, kind],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    fn task_notes_take(&self, task_id: i64) -> Result<Vec<TaskNote>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, task_id, text, ts, consumed, kind FROM task_notes \
                     WHERE task_id=? AND consumed=0 AND kind IN ('owner', 'steer', 'child') ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([task_id], map_task_note)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            for n in &out {
                let _ = c.execute("UPDATE task_notes SET consumed=1 WHERE id=?", [n.id]);
            }
            Ok(out)
        })
    }

    fn task_notes_of(&self, task_id: i64, kind: &str) -> Result<Vec<TaskNote>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, task_id, text, ts, consumed, kind FROM task_notes \
                     WHERE task_id=? AND kind=? ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map(params![task_id, kind], map_task_note)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn task_event_add(
        &self,
        task_id: i64,
        kind: &str,
        name: &str,
        ok: bool,
        detail: Option<&str>,
        now: f64,
    ) -> Result<i64, StoreError> {
        let scrubbed_detail = detail.map(redact_literals);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO task_events(task_id, ts, kind, name, ok, detail) VALUES (?, ?, ?, ?, ?, ?)",
                params![task_id, now, kind, name, if ok { 1i64 } else { 0i64 }, scrubbed_detail],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    fn task_events(&self, task_id: i64) -> Result<Vec<TaskEvent>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, task_id, ts, kind, name, ok, detail FROM task_events WHERE task_id=? ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([task_id], |r| {
                    Ok(TaskEvent {
                        id: r.get(0)?,
                        task_id: r.get(1)?,
                        ts: r.get(2)?,
                        kind: r.get(3)?,
                        name: r.get(4)?,
                        ok: r.get::<_, i64>(5)? != 0,
                        detail: r.get(6)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn claim_message(&self, message_id: i64, now: f64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let changed = c
                .execute(
                    "INSERT OR IGNORE INTO seen_messages(message_id, ts) VALUES (?, ?)",
                    params![message_id, now],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(changed > 0)
        })
    }

    fn sent_file_add(
        &self,
        kind: &str,
        name: &str,
        path: &str,
        mid: Option<&str>,
        task_id: Option<i64>,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO sent_files(ts, kind, name, path, mid, task_id) VALUES (?, ?, ?, ?, ?, ?)",
                params![now, kind, name, path, mid, task_id],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    fn recent_sent_files(&self, limit: usize) -> Result<Vec<SentFileRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, ts, kind, name, path, mid, task_id FROM sent_files ORDER BY id DESC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([limit as i64], |r| {
                    Ok(SentFileRow {
                        id: r.get(0)?,
                        ts: r.get(1)?,
                        kind: r.get(2)?,
                        name: r.get(3)?,
                        path: r.get(4)?,
                        mid: r.get(5)?,
                        task_id: r.get(6)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn add_document_chunk(
        &self,
        document: &str,
        path: &str,
        page: i64,
        idx: i64,
        text: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO document_chunks(document, path, page, idx, text, ts) VALUES (?, ?, ?, ?, ?, ?)",
                params![document, path, page, idx, safe, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let id = c.last_insert_rowid();
            c.execute(
                "INSERT INTO document_fts(rowid, text) VALUES (?, ?)",
                params![id, safe],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(id)
        })
    }

    fn search_documents(&self, fts_query: &str, limit: usize) -> Result<Vec<DocumentChunk>, StoreError> {
        if fts_query.trim().is_empty() {
            return Ok(Vec::new());
        }
        self.with_conn(|c| {
            let mut stmt = match c.prepare(
                "SELECT c.id, c.document, c.path, c.page, c.idx, c.text, c.ts \
                 FROM document_fts f JOIN document_chunks c ON c.id = f.rowid \
                 WHERE document_fts MATCH ? ORDER BY bm25(document_fts) LIMIT ?",
            ) {
                Ok(s) => s,
                Err(e) => return Err(StoreError::Sqlite(e.to_string())),
            };
            let rows = match stmt.query_map(params![fts_query, limit as i64], map_doc_chunk) {
                Ok(r) => r,
                Err(_) => return Ok(Vec::new()),
            };
            let mut out = Vec::new();
            for r in rows {
                if let Ok(chunk) = r {
                    out.push(chunk);
                }
            }
            Ok(out)
        })
    }

    fn recent_document_chunks(
        &self,
        document: &str,
        limit: usize,
    ) -> Result<Vec<DocumentChunk>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, document, path, page, idx, text, ts FROM document_chunks \
                     WHERE document=? ORDER BY page ASC, idx ASC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map(params![document, limit as i64], map_doc_chunk)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn turn_start(
        &self,
        msg_id: Option<i64>,
        chat: &str,
        text: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            let since: i64 = c
                .query_row(
                    "SELECT COALESCE(MAX(id), 0) FROM messages",
                    [],
                    |r| r.get(0),
                )
                .unwrap_or(0);
            c.execute(
                "INSERT INTO turns(msg_id, chat, text, ts, stage, since_msg) VALUES (?,?,?,?, 'running', ?)",
                params![msg_id, chat, redact_literals(text), now, since],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    fn turn_finish(&self, turn_id: i64, stage: &str) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                "UPDATE turns SET stage=? WHERE id=?",
                params![stage, turn_id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn said_add(&self, mid: i64, asked: Option<i64>, text: &str, now: f64) -> Result<(), StoreError> {
        let kept: String = redact_literals(text).chars().take(2000).collect();
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO said(mid, turn_id, text, ts) VALUES (?1, \
                 (SELECT id FROM turns WHERE msg_id=?2 ORDER BY id DESC LIMIT 1), ?3, ?4)",
                params![mid.to_string(), asked, kept, now],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn said_find(&self, mid: Option<i64>) -> Result<Option<(String, Option<i64>)>, StoreError> {
        let mid = mid.map(|m| m.to_string());
        self.with_conn(|c| {
            c.query_row(
                "SELECT s.text, t.msg_id FROM said s LEFT JOIN turns t ON t.id = s.turn_id \
                 WHERE (?1 IS NULL AND s.turn_id IS NOT NULL) OR s.mid = ?1 ORDER BY s.id DESC LIMIT 1",
                params![mid],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, Option<i64>>(1)?)),
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn delivery_add(
        &self,
        transport: &str,
        kind: &str,
        summary: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let short: String = summary.chars().take(120).collect();
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO delivery(ts, transport, kind, summary, state) VALUES (?,?,?,?,'pending')",
                params![now, transport, kind, short],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    fn delivery_sent(&self, id: i64, now: f64) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                "UPDATE delivery SET state='sent', done_ts=? WHERE id=?",
                params![now, id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn delivery_attempt(
        &self,
        id: i64,
        error: &str,
        kind: &str,
        wait_s: Option<f64>,
        now: f64,
    ) -> Result<(), StoreError> {
        let err_short: String = error.chars().take(200).collect();
        self.with_conn(|c| {
            c.execute(
                "UPDATE delivery SET attempts=attempts+1, error=?, error_kind=?, wait_s=?, last_try=? WHERE id=?",
                params![err_short, kind, wait_s, now, id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn delivery_get(&self, id: i64) -> Result<Option<DeliveryRow>, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT id, ts, transport, kind, summary, state, attempts, error, error_kind, wait_s, last_try, done_ts FROM delivery WHERE id=?",
                [id],
                |r| {
                    Ok(DeliveryRow {
                        id: r.get(0)?,
                        ts: r.get(1)?,
                        transport: r.get(2)?,
                        kind: r.get(3)?,
                        summary: r.get(4)?,
                        state: r.get(5)?,
                        attempts: r.get(6)?,
                        error: r.get(7)?,
                        error_kind: r.get(8)?,
                        wait_s: r.get(9)?,
                        last_try: r.get(10)?,
                        done_ts: r.get(11)?,
                    })
                },
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn remember(&self, req: &MemoryWriteRequest) -> Result<MemoryWriteOutcome, StoreError> {
        self.remember_impl(req)
    }

    fn memory_get(&self, id: i64) -> Result<Option<MemoryRow>, StoreError> {
        self.memory_get_impl(id)
    }

    fn memory_get_any(&self, id: i64) -> Result<Option<MemoryRow>, StoreError> {
        self.memory_get_any_impl(id)
    }

    fn memory_all_live(&self, limit: usize) -> Result<Vec<MemoryRow>, StoreError> {
        self.memory_all_live_impl(limit)
    }

    fn memory_all_raw(&self, limit: usize) -> Result<Vec<MemoryRow>, StoreError> {
        self.memory_all_raw_impl(limit)
    }

    fn memory_pin(&self, id: i64, pinned: bool) -> Result<bool, StoreError> {
        self.memory_pin_impl(id, pinned)
    }

    fn memory_supersede(
        &self,
        old_id: i64,
        new_id: i64,
        valid_to: f64,
    ) -> Result<bool, StoreError> {
        self.memory_supersede_impl(old_id, new_id, valid_to)
    }

    fn memory_forget(&self, query: &str, now: f64) -> Result<usize, StoreError> {
        self.memory_forget_impl(query, now)
    }

    fn memory_recall(
        &self,
        query: &str,
        opts: &RecallOptions,
    ) -> Result<(Vec<String>, RecallExplain), StoreError> {
        self.memory_recall_impl(query, opts)
    }

    fn memory_recall_rows(
        &self,
        query: &str,
        opts: &RecallOptions,
    ) -> Result<(Vec<MemoryRow>, RecallExplain), StoreError> {
        self.memory_recall_rows_impl(query, opts)
    }

    fn memory_dump(&self, limit: usize, now: f64) -> Result<Vec<String>, StoreError> {
        self.memory_dump_impl(limit, now)
    }

    fn fact_history(&self, id: i64) -> Result<Option<FactHistoryChain>, StoreError> {
        self.fact_history_impl(id)
    }

    fn decision_add(
        &self,
        decision: &str,
        why: Option<&str>,
        about: Option<&str>,
        made_at: f64,
        source_message_id: Option<i64>,
        task_id: Option<i64>,
        origin: Option<&str>,
    ) -> Result<i64, StoreError> {
        self.decision_add_impl(decision, why, about, made_at, source_message_id, task_id, origin)
    }

    fn decisions(
        &self,
        about: Option<&str>,
        include_superseded: bool,
        limit: usize,
    ) -> Result<Vec<DecisionRow>, StoreError> {
        self.decisions_impl(about, include_superseded, limit)
    }

    fn decision_supersede(&self, old_id: i64, new_id: i64) -> Result<bool, StoreError> {
        self.decision_supersede_impl(old_id, new_id)
    }

    fn audit_add(
        &self,
        actor: &str,
        action: &str,
        detail: Option<&str>,
        ok: bool,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.audit_add_impl(actor, action, detail, ok, now)
    }

    fn audit_list(&self, limit: usize) -> Result<Vec<AuditRow>, StoreError> {
        self.audit_list_impl(limit)
    }

    fn messages_after(
        &self,
        session: &str,
        after_id: i64,
        limit: usize,
    ) -> Result<Vec<(i64, String, String, f64)>, StoreError> {
        self.messages_after_impl(session, after_id, limit)
    }

    fn replace_history(
        &self,
        session: &str,
        summary_text: &str,
        keep_tail: usize,
        now: f64,
    ) -> Result<usize, StoreError> {
        self.replace_history_impl(session, summary_text, keep_tail, now)
    }

    fn summary_save(&self, session: &str, summary: &str, now: f64) -> Result<i64, StoreError> {
        self.summary_save_impl(session, summary, now)
    }

    fn unsummarized(&self, session: &str) -> Result<Vec<(i64, String, String)>, StoreError> {
        self.unsummarized_impl(session)
    }

    fn summary_fold(
        &self,
        session: &str,
        summary: &str,
        upto: i64,
        now: f64,
    ) -> Result<(), StoreError> {
        self.summary_fold_impl(session, summary, upto, now)
    }

    fn summary_get(&self, session: &str) -> Result<Option<String>, StoreError> {
        self.summary_get_impl(session)
    }

    fn history_search(&self, query: &str, limit: usize) -> Result<Vec<HistoryRow>, StoreError> {
        self.history_search_impl(query, limit)
    }

    fn begin_turn_seq(&self) -> Result<i64, StoreError> {
        self.begin_turn_seq_impl()
    }

    fn current_turn_seq(&self) -> Result<i64, StoreError> {
        self.current_turn_seq_impl()
    }

    fn reminder_add(&self, due: f64, text: &str, msg_id: Option<i64>) -> Result<i64, StoreError> {
        self.reminder_add_impl(due, text, msg_id)
    }

    fn reminders_due(&self, now: f64) -> Result<Vec<ReminderRow>, StoreError> {
        self.reminders_due_impl(now)
    }

    fn reminders_upcoming(&self, limit: usize) -> Result<Vec<ReminderRow>, StoreError> {
        self.reminders_upcoming_impl(limit)
    }

    fn reminder_mark_fired(&self, id: i64) -> Result<(), StoreError> {
        self.reminder_mark_fired_impl(id)
    }

    fn reminder_attempt_failed(&self, id: i64, now: f64) -> Result<(), StoreError> {
        self.reminder_attempt_failed_impl(id, now)
    }

    fn reminder_delete(&self, id: i64) -> Result<bool, StoreError> {
        self.reminder_delete_impl(id)
    }

    fn reminder_move(&self, id: i64, due: f64) -> Result<bool, StoreError> {
        self.reminder_move_impl(id, due)
    }

    fn schedule_set_cadence(
        &self,
        id: i64,
        every_seconds: Option<i64>,
        cron: Option<&str>,
        next_due: f64,
    ) -> Result<bool, StoreError> {
        self.schedule_set_cadence_impl(id, every_seconds, cron, next_due)
    }

    fn schedule_add(
        &self,
        every_seconds: Option<i64>,
        next_due: f64,
        text: &str,
        cron: Option<&str>,
        delete_after_run: bool,
        creator: &str,
        time_from: &str,
        full_tools: bool,
    ) -> Result<i64, StoreError> {
        self.schedule_add_impl(
            every_seconds,
            next_due,
            text,
            cron,
            delete_after_run,
            creator,
            time_from,
            full_tools,
        )
    }

    fn schedule_get(&self, id: i64) -> Result<Option<ScheduleRow>, StoreError> {
        self.schedule_get_impl(id)
    }

    fn schedules_active(&self) -> Result<Vec<ScheduleRow>, StoreError> {
        self.schedules_active_impl()
    }

    fn schedules_due(&self, now: f64) -> Result<Vec<ScheduleRow>, StoreError> {
        self.schedules_due_impl(now)
    }

    fn schedule_set_options(
        &self,
        id: i64,
        precheck: &str,
        deliver: &str,
    ) -> Result<bool, StoreError> {
        self.schedule_set_options_impl(id, precheck, deliver)
    }

    fn schedule_advance(
        &self,
        id: i64,
        next_due: f64,
        last_run_at: f64,
        last_status: &str,
        fired_pending: bool,
    ) -> Result<(), StoreError> {
        self.schedule_advance_impl(id, next_due, last_run_at, last_status, fired_pending)
    }

    fn schedule_deactivate(&self, id: i64, last_status: &str, now: f64) -> Result<(), StoreError> {
        self.schedule_deactivate_impl(id, last_status, now)
    }

    fn schedule_record_fire(&self, id: i64, day: &str) -> Result<i64, StoreError> {
        self.schedule_record_fire_impl(id, day)
    }

    fn schedule_run_start(&self, schedule_id: i64, ts: f64) -> Result<i64, StoreError> {
        self.schedule_run_start_impl(schedule_id, ts)
    }

    fn schedule_run_finish(
        &self,
        run_id: i64,
        status: &str,
        note: &str,
        ms: i64,
    ) -> Result<(), StoreError> {
        self.schedule_run_finish_impl(run_id, status, note, ms)
    }

    fn schedule_run_add(
        &self,
        schedule_id: i64,
        status: &str,
        note: &str,
        ms: i64,
        ts: f64,
    ) -> Result<i64, StoreError> {
        self.schedule_run_add_impl(schedule_id, status, note, ms, ts)
    }

    fn schedule_runs(
        &self,
        schedule_id: i64,
        limit: usize,
    ) -> Result<Vec<ScheduleRunRow>, StoreError> {
        self.schedule_runs_impl(schedule_id, limit)
    }

    fn schedule_run_sweep(&self) -> Result<usize, StoreError> {
        self.schedule_run_sweep_impl()
    }

    fn incident_record(
        &self,
        schedule_id: i64,
        sig: &str,
        failure_type: &str,
        error: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.incident_record_impl(schedule_id, sig, failure_type, error, now)
    }

    fn incidents_open(&self) -> Result<Vec<ScheduleIncidentRow>, StoreError> {
        self.incidents_open_impl()
    }

    fn incident_ack(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.incident_ack_impl(id, now)
    }

    fn incident_close(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.incident_close_impl(id, now)
    }

    fn held_add(
        &self,
        text: &str,
        reply_to: Option<i64>,
        kind: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.held_add_impl(text, reply_to, kind, now)
    }

    fn held_all(&self) -> Result<Vec<HeldMessageRow>, StoreError> {
        self.held_all_impl()
    }

    fn held_clear(&self) -> Result<usize, StoreError> {
        self.held_clear_impl()
    }

    fn held_drop(&self, ids: &[i64]) -> Result<usize, StoreError> {
        self.held_drop_impl(ids)
    }

    fn usage_record(
        &self,
        day: &str,
        provider: &str,
        task_id: Option<i64>,
        owner: bool,
        prompt: i64,
        completion: i64,
        cost: f64,
        unpriced: bool,
        estimated: bool,
        prune_before_day: Option<&str>,
    ) -> Result<(), StoreError> {
        self.usage_record_impl(
            day,
            provider,
            task_id,
            owner,
            prompt,
            completion,
            cost,
            unpriced,
            estimated,
            prune_before_day,
        )
    }

    fn usage_day_total(&self, day: &str) -> Result<UsageDayTotal, StoreError> {
        self.usage_day_total_impl(day)
    }

    fn usage_span_total(&self, start_day: &str, end_day: &str) -> Result<UsageDayTotal, StoreError> {
        self.usage_span_total_impl(start_day, end_day)
    }

    fn usage_by_day(&self, since_day: &str) -> Result<Vec<UsageDayRow>, StoreError> {
        self.usage_by_day_impl(since_day)
    }

    fn usage_by_provider(&self, since_day: &str) -> Result<Vec<UsageProviderRow>, StoreError> {
        self.usage_by_provider_impl(since_day)
    }

    fn usage_unpriced_providers(&self, day: &str) -> Result<Vec<String>, StoreError> {
        self.usage_unpriced_providers_impl(day)
    }

    fn usage_prune(&self, before_day: &str) -> Result<usize, StoreError> {
        self.usage_prune_impl(before_day)
    }

    fn agent_job_get(
        &self,
        name: &str,
    ) -> Result<Option<(Option<f64>, Option<String>, f64, Option<f64>)>, StoreError> {
        self.agent_job_get_impl(name)
    }

    fn agent_job_mark_run(
        &self,
        name: &str,
        interval_s: Option<f64>,
        cron: Option<&str>,
        grace_s: f64,
        last_run: f64,
    ) -> Result<(), StoreError> {
        self.agent_job_mark_run_impl(name, interval_s, cron, grace_s, last_run)
    }

    fn kv_prefix(&self, prefix: &str) -> Result<Vec<(String, String)>, StoreError> {
        self.kv_prefix_impl(prefix)
    }

    fn kv_del_prefix_before(&self, prefix: &str, before_suffix: &str) -> Result<usize, StoreError> {
        self.kv_del_prefix_before_impl(prefix, before_suffix)
    }

    fn rule_add(&self, action_key: &str, granted: f64) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT OR REPLACE INTO rules (action_key, granted) VALUES (?1, ?2)",
                params![action_key, granted],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    fn rule_list(&self) -> Result<Vec<(String, f64)>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT action_key, granted FROM rules ORDER BY granted DESC")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, f64>(1)?)))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    fn rule_revoke(&self, action_key: &str) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let changed = c
                .execute("DELETE FROM rules WHERE action_key=?1", params![action_key])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(changed > 0)
        })
    }

    fn watch_add(
        &self,
        url: &str,
        mode: &str,
        pattern: Option<&str>,
        every_seconds: i64,
        next_due: f64,
        action: Option<&str>,
        cooldown_seconds: i64,
        fire_each: bool,
        kind: &str,
        topic: Option<&str>,
        ignore_text: Option<&str>,
        focus_text: Option<&str>,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.watch_add_impl(
            url,
            mode,
            pattern,
            every_seconds,
            next_due,
            action,
            cooldown_seconds,
            fire_each,
            kind,
            topic,
            ignore_text,
            focus_text,
            now,
        )
    }

    fn watch_get(&self, id: i64) -> Result<Option<WatchRow>, StoreError> {
        self.watch_get_impl(id)
    }

    fn watches_active(&self) -> Result<Vec<WatchRow>, StoreError> {
        self.watches_active_impl()
    }

    fn watches_due(&self, now: f64) -> Result<Vec<WatchRow>, StoreError> {
        self.watches_due_impl(now)
    }

    fn watch_update_state(
        &self,
        id: i64,
        state: Option<&str>,
        last_text: Option<&str>,
        last_status: i64,
        failures: i64,
        next_due: f64,
        last_fired: Option<f64>,
    ) -> Result<(), StoreError> {
        self.watch_update_state_impl(id, state, last_text, last_status, failures, next_due, last_fired)
    }

    fn watch_stop(&self, id: i64) -> Result<bool, StoreError> {
        self.watch_stop_impl(id)
    }

    fn search_cache_get(&self, qkey: &str, min_ts: f64) -> Result<Option<String>, StoreError> {
        self.search_cache_get_impl(qkey, min_ts)
    }

    fn search_cache_put(&self, qkey: &str, body: &str, now: f64) -> Result<(), StoreError> {
        self.search_cache_put_impl(qkey, body, now)
    }

    fn search_cache_prune(
        &self,
        max_age_s: f64,
        max_rows: usize,
        now: f64,
    ) -> Result<usize, StoreError> {
        self.search_cache_prune_impl(max_age_s, max_rows, now)
    }

    fn photo_cache_keep(
        &self,
        path: &str,
        conversation: &str,
        message_id: Option<&str>,
        bytes: i64,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.photo_cache_keep_impl(path, conversation, message_id, bytes, now)
    }

    fn photo_cache_list(&self, conversation: Option<&str>) -> Result<Vec<PhotoCacheRow>, StoreError> {
        self.photo_cache_list_impl(conversation)
    }

    fn photo_cache_delete(&self, path: &str) -> Result<bool, StoreError> {
        self.photo_cache_delete_impl(path)
    }

    fn photo_message_live(&self, message_id: &str) -> Result<bool, StoreError> {
        self.photo_message_live_impl(message_id)
    }

    fn delete_document_chunks(&self, document: &str) -> Result<usize, StoreError> {
        self.delete_document_chunks_impl(document)
    }

    fn document_all_names(&self) -> Result<Vec<(String, String, f64)>, StoreError> {
        self.document_all_names_impl()
    }

    fn app_outbox_append(
        &self,
        event_type: &str,
        payload_json: &str,
        ts: f64,
        record_history: bool,
        history_text: Option<&str>,
        history_extra_json: Option<&str>,
    ) -> Result<i64, StoreError> {
        self.app_outbox_append_impl(
            event_type,
            payload_json,
            ts,
            record_history,
            history_text,
            history_extra_json,
        )
    }

    fn app_events_since(&self, since: i64, limit: usize) -> Result<Vec<AppEventRow>, StoreError> {
        self.app_events_since_impl(since, limit)
    }

    fn app_last_seq(&self) -> Result<i64, StoreError> {
        self.app_last_seq_impl()
    }

    fn app_history_add_user(
        &self,
        text: &str,
        extra_json: Option<&str>,
        ts: f64,
    ) -> Result<i64, StoreError> {
        self.app_history_add_user_impl(text, extra_json, ts)
    }

    fn app_history_page(
        &self,
        before: Option<i64>,
        limit: usize,
    ) -> Result<(Vec<AppHistoryRow>, bool), StoreError> {
        self.app_history_page_impl(before, limit)
    }

    fn app_history_search(
        &self,
        query: &str,
        before: Option<i64>,
        limit: usize,
    ) -> Result<(Vec<AppHistoryRow>, bool), StoreError> {
        self.app_history_search_impl(query, before, limit)
    }

    fn app_history_delete(&self, id: i64) -> Result<Vec<AppHistoryRow>, StoreError> {
        self.app_history_delete_impl(id)
    }

    fn app_history_delete_range(
        &self,
        lo_ts: f64,
        hi_ts: f64,
    ) -> Result<Vec<AppHistoryRow>, StoreError> {
        self.app_history_delete_range_impl(lo_ts, hi_ts)
    }

    fn app_history_restore(&self, rows: &[AppHistoryRow]) -> Result<usize, StoreError> {
        self.app_history_restore_impl(rows)
    }

    fn app_history_clear(&self) -> Result<(), StoreError> {
        self.app_history_clear_impl()
    }

    fn goal_add(
        &self,
        text: &str,
        steps_left: i64,
        secs_left: f64,
        full_tools: bool,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.goal_add_impl(text, steps_left, secs_left, full_tools, now)
    }

    fn goal_get(&self, id: i64) -> Result<Option<GoalRow>, StoreError> {
        self.goal_get_impl(id)
    }

    fn goals_list(&self, limit: usize) -> Result<Vec<GoalRow>, StoreError> {
        self.goals_list_impl(limit)
    }

    fn goals_active(&self) -> Result<Vec<GoalRow>, StoreError> {
        self.goals_active_impl()
    }

    fn goal_update(
        &self,
        id: i64,
        status: &str,
        steps_left: i64,
        secs_left: f64,
        task_id: Option<i64>,
        run_started: Option<f64>,
        note: Option<&str>,
        now: f64,
    ) -> Result<bool, StoreError> {
        self.goal_update_impl(id, status, steps_left, secs_left, task_id, run_started, note, now)
    }

    fn commitment_add(
        &self,
        text: &str,
        due: Option<f64>,
        source_message_id: Option<i64>,
        origin: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.commitment_add_impl(text, due, source_message_id, origin, now)
    }

    fn commitments_list(&self, status: &str) -> Result<Vec<CommitmentRow>, StoreError> {
        self.commitments_list_impl(status)
    }

    fn commitment_set_status(
        &self,
        id: i64,
        status: &str,
    ) -> Result<Option<CommitmentRow>, StoreError> {
        self.commitment_set_status_impl(id, status)
    }

    fn constraints_list(&self) -> Result<Vec<ConstraintRow>, StoreError> {
        self.constraints_list_impl()
    }

    fn constraint_add(
        &self,
        text: &str,
        origin: &str,
        now: f64,
    ) -> Result<ConstraintRow, StoreError> {
        self.constraint_add_impl(text, origin, now)
    }

    fn constraint_remove(&self, id: i64, owner: bool) -> Result<bool, StoreError> {
        self.constraint_remove_impl(id, owner)
    }

    fn memory_list_paged(
        &self,
        kind: Option<&str>,
        query: Option<&str>,
        before: Option<i64>,
        limit: usize,
    ) -> Result<Vec<MemoryRow>, StoreError> {
        self.memory_list_paged_impl(kind, query, before, limit)
    }

    fn memory_edit_row(
        &self,
        id: i64,
        text: Option<&str>,
        kind: Option<&str>,
        status: Option<&str>,
    ) -> Result<Option<MemoryRow>, StoreError> {
        self.memory_edit_row_impl(id, text, kind, status)
    }

    fn memory_delete_row(&self, id: i64) -> Result<bool, StoreError> {
        self.memory_delete_row_impl(id)
    }

    fn memory_export_markdown(&self) -> Result<String, StoreError> {
        self.memory_export_markdown_impl()
    }

    fn memory_import_markdown(&self, markdown: &str, now: f64) -> Result<usize, StoreError> {
        self.memory_import_markdown_impl(markdown, now)
    }

    fn summary_versions_list(
        &self,
        session: &str,
        limit: usize,
    ) -> Result<Vec<SummaryVersionRow>, StoreError> {
        self.summary_versions_list_impl(session, limit)
    }

    fn summary_version_restore(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.summary_version_restore_impl(id, now)
    }

    fn board_tasks(&self, limit: usize) -> Result<Vec<BoardTaskRow>, StoreError> {
        self.board_tasks_impl(limit)
    }

    fn todos_open(&self) -> Result<Vec<TodoRow>, StoreError> {
        self.todos_open_impl()
    }

    fn projects_summary(&self) -> Result<Vec<ProjectRow>, StoreError> {
        self.projects_summary_impl()
    }

    fn todo_add(&self, text: &str, priority: &str, project_id: Option<i64>, now: f64) -> Result<i64, StoreError> {
        self.todo_add_impl(text, priority, project_id, now)
    }

    fn todo_done(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.todo_done_impl(id, now)
    }

    fn todo_remove(&self, id: i64) -> Result<bool, StoreError> {
        self.todo_remove_impl(id)
    }

    fn project_add(&self, name: &str, now: f64) -> Result<i64, StoreError> {
        self.project_add_impl(name, now)
    }

    fn schedule_set_active(&self, id: i64, active: bool) -> Result<bool, StoreError> {
        self.schedule_set_active_impl(id, active)
    }

    fn schedule_delete(&self, id: i64) -> Result<bool, StoreError> {
        self.schedule_delete_impl(id)
    }

    fn pending_work_add(&self, text: &str, msg_id: Option<i64>, now: f64) -> Result<i64, StoreError> {
        self.pending_work_add_impl(text, msg_id, now)
    }
}

fn map_task_note(r: &rusqlite::Row<'_>) -> rusqlite::Result<TaskNote> {
    Ok(TaskNote {
        id: r.get(0)?,
        task_id: r.get(1)?,
        text: r.get(2)?,
        ts: r.get(3)?,
        consumed: r.get::<_, i64>(4)? != 0,
        kind: r.get(5)?,
    })
}

fn map_doc_chunk(r: &rusqlite::Row<'_>) -> rusqlite::Result<DocumentChunk> {
    Ok(DocumentChunk {
        id: r.get(0)?,
        document: r.get(1)?,
        path: r.get(2)?,
        page: r.get(3)?,
        idx: r.get(4)?,
        text: r.get(5)?,
        ts: r.get(6)?,
    })
}

fn map_task_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<TaskRow> {
    Ok(TaskRow {
        id: r.get(0)?,
        origin_msg: r.get(1)?,
        depth: r.get(2)?,
        parent_id: r.get(3)?,
        title: r.get(4)?,
        brief: r.get(5)?,
        status: r.get(6)?,
        files: r.get(7)?,
        result: r.get(8)?,
        result_kind: r.get(9)?,
        created: r.get(10)?,
        finished: r.get(11)?,
        delivered: r.get::<_, i64>(12)? != 0,
        ack_sent: r.get::<_, i64>(13)? != 0,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(1);

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(label: &str) -> Self {
            let id = COUNTER.fetch_add(1, Ordering::Relaxed);
            let p = std::env::temp_dir().join(format!(
                "stick-store-test-{label}-{}-{id}",
                std::process::id()
            ));
            let _ = fs::remove_dir_all(&p);
            fs::create_dir_all(&p).unwrap();
            Self(p)
        }
        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn fresh_open_creates_python_schema_with_fts5_at_current_version() {
        let dir = TempDir::new("fresh");
        let st = SqliteStore::open(dir.path()).unwrap();
        assert_eq!(st.schema_version().unwrap(), migrations::CURRENT);
        assert!(st.fts5_available());
        // Second open is a no-op with zero migrations applied.
        drop(st);
        let again = SqliteStore::open(dir.path()).unwrap();
        assert!(again.migration.applied.is_empty());
        assert_eq!(again.migration.from, migrations::CURRENT);
    }

    #[test]
    fn upgrades_legacy_pre_migration_db_with_backup_and_backfills() {
        let dir = TempDir::new("legacy");
        let db_path = dir.path().join("stick.db");
        let con = Connection::open(&db_path).unwrap();
        con.execute_batch(
            r#"
            CREATE TABLE messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
              role TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL);
            CREATE TABLE tasks (
              id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
              prompt TEXT, status TEXT NOT NULL DEFAULT 'queued',
              created REAL NOT NULL, result TEXT);
            CREATE TABLE memory (
              id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'confirmed', text TEXT NOT NULL,
              ts REAL NOT NULL, source TEXT);
            INSERT INTO messages(session, role, content, ts) VALUES ('chat', 'user', 'hi', 1.0);
            INSERT INTO tasks(title, prompt, status, created) VALUES ('done0', 'p', 'done', 1.0);
            INSERT INTO tasks(title, prompt, status, created) VALUES ('q0', 'p', 'queued', 1.0);
            INSERT INTO memory(kind, text, ts) VALUES ('fact', 'likes tea', 1.0);
            "#,
        )
        .unwrap();
        drop(con);

        let st = SqliteStore::open(dir.path()).unwrap();
        assert_eq!(st.schema_version().unwrap(), migrations::CURRENT);
        assert_eq!(st.migration.applied.len(), migrations::CURRENT as usize);
        assert!(!st.migration.backup.is_empty());
        assert!(Path::new(&st.migration.backup).exists());

        let (done_deliv, acked): (i64, i64) = st
            .with_conn(|c| {
                let d = c
                    .query_row(
                        "SELECT count(*) FROM tasks WHERE status='done' AND delivered=1",
                        [],
                        |r| r.get(0),
                    )
                    .unwrap();
                let a = c
                    .query_row("SELECT count(*) FROM tasks WHERE ack_sent=1", [], |r| r.get(0))
                    .unwrap();
                Ok((d, a))
            })
            .unwrap();
        assert_eq!(done_deliv, 1);
        assert_eq!(acked, 2);

        let (from, to, _bk, undone) = st.downgrade_last().unwrap();
        assert_eq!((from, to, undone.as_str()), (7, 6, "watches.created"));
        let err = st.downgrade_last().unwrap_err();
        assert!(matches!(err, StoreError::NeedRestore { .. }));
    }

    #[test]
    fn refuses_newer_schema_without_touching_it() {
        let dir = TempDir::new("toonew");
        let db_path = dir.path().join("stick.db");
        let con = Connection::open(&db_path).unwrap();
        con.execute_batch(&format!(
            "CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL); PRAGMA user_version={};",
            migrations::CURRENT + 3
        ))
        .unwrap();
        drop(con);

        let err = match SqliteStore::open(dir.path()) {
            Ok(_) => panic!("expected TooNew error"),
            Err(e) => e,
        };
        assert!(matches!(err, StoreError::TooNew { found, known } if found == migrations::CURRENT + 3 && known == migrations::CURRENT));
    }

    #[test]
    fn adopts_missing_column_even_at_current_version() {
        let dir = TempDir::new("adopt");
        let st = SqliteStore::open(dir.path()).unwrap();
        st.with_conn(|c| {
            c.execute_batch(
                r#"
                CREATE TABLE tasks_old (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  origin_msg INTEGER,
                  title TEXT NOT NULL,
                  brief TEXT NOT NULL,
                  status TEXT NOT NULL DEFAULT 'running',
                  files TEXT NOT NULL DEFAULT '[]',
                  result TEXT,
                  result_kind TEXT NOT NULL DEFAULT 'result',
                  created REAL NOT NULL,
                  finished REAL,
                  delivered INTEGER NOT NULL DEFAULT 0,
                  ack_sent INTEGER NOT NULL DEFAULT 0);
                DROP TABLE tasks;
                ALTER TABLE tasks_old RENAME TO tasks;
                PRAGMA user_version=7;
                "#,
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
        .unwrap();
        drop(st);

        let reopened = SqliteStore::open(dir.path()).unwrap();
        let tid = reopened.task_create("t", "b", Some(1), 2, None, 10.0).unwrap();
        let running = reopened.running_tasks().unwrap();
        assert_eq!(running.len(), 1);
        assert_eq!(running[0].id, tid);
        assert_eq!(running[0].depth, 2);
    }

    #[test]
    fn dedupes_messages_and_delivery_on_a_store_that_already_had_rows() {
        let dir = TempDir::new("dedupe");
        let old = dir.path().join("stick.db");
        let con = Connection::open(&old).unwrap();
        con.execute_batch(
            "CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL); INSERT INTO kv VALUES ('k1','v1');",
        )
        .unwrap();
        drop(con);

        let st = SqliteStore::open(dir.path()).unwrap();
        assert_eq!(st.kv_get("k1").unwrap().as_deref(), Some("v1"));

        let u1 = st.add_message("chat", "user", "hello", Some(42), 100.0).unwrap();
        let u2 = st.add_message("chat", "user", "hello", Some(42), 101.0).unwrap();
        assert_eq!(u1, u2);
        let a1 = st.add_message("chat", "assistant", "hi", None, 102.0).unwrap();
        let a2 = st.add_message("chat", "assistant", "hi", None, 104.0).unwrap();
        assert!(a1.is_some());
        assert!(a2.is_none());

        let did = st.delivery_add("telegram", "text", "hi there", 102.0).unwrap();
        st.delivery_sent(did, 103.0).unwrap();
        assert_eq!(st.delivery_get(did).unwrap().unwrap().state, "sent");

        let _tid = st.task_create("job", "brief", Some(42), 1, None, 100.0).unwrap();
        let cancelled = st.cancel_running_tasks(105.0).unwrap();
        assert_eq!(cancelled.len(), 1);
        assert!(st.running_tasks().unwrap().is_empty());
    }
}
