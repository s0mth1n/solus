//! Drop-in SQLite store (`rusqlite` bundled with FTS5) implementing
//! `stick_core::Store` over the exact Python `stick.db` schema.

#![deny(unsafe_code)]

pub mod migrations;
pub mod schema;

use migrations::MigrationReport;
use rusqlite::{params, Connection, OptionalExtension};
use schema::SCHEMA;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use stick_core::redact::redact_literals;
use stick_core::{DeliveryRow, HistoryRow, Store, StoreError, TaskRow};

const WAL_AUTOCHECKPOINT_PAGES: i64 = 1000;

/// Move legacy `solus.db` (plus `-wal` and `-shm`) to `stick.db` when only the
/// old name exists. Never overwrites an existing `stick.db`.
pub fn carry_old_db(data_dir: &Path) -> Result<bool, StoreError> {
    let old = data_dir.join("solus.db");
    let new = data_dir.join("stick.db");
    if new.exists() || !old.exists() {
        return Ok(false);
    }
    for suf in ["", "-wal", "-shm"] {
        let src = PathBuf::from(format!("{}{}", old.display(), suf));
        let dst = PathBuf::from(format!("{}{}", new.display(), suf));
        if src.exists() {
            fs::rename(&src, &dst).map_err(|e| StoreError::Io(e.to_string()))?;
        }
    }
    Ok(true)
}

pub struct SqliteStore {
    data_dir: PathBuf,
    db_path: PathBuf,
    conn: Mutex<Connection>,
    pub migration: MigrationReport,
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
    pub fn open(data_dir: impl AsRef<Path>) -> Result<Self, StoreError> {
        let data_dir = data_dir.as_ref().to_path_buf();
        fs::create_dir_all(&data_dir).map_err(|e| StoreError::Io(e.to_string()))?;
        fs::create_dir_all(data_dir.join("out")).map_err(|e| StoreError::Io(e.to_string()))?;
        let _ = carry_old_db(&data_dir)?;

        let db_path = data_dir.join("stick.db");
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

        Ok(Self {
            data_dir,
            db_path,
            conn: Mutex::new(conn),
            migration: report,
        })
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
                "UPDATE tasks SET status=?, result=?, files=?, finished=?, result_kind=? WHERE id=?",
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
        let running = self.running_tasks()?;
        if running.is_empty() {
            return Ok(Vec::new());
        }
        self.with_conn(|c| {
            c.execute(
                "UPDATE tasks SET status='cancelled', result='stopped by owner', finished=? WHERE status='running'",
                [now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            for t in &running {
                let _ = c.execute("DELETE FROM kv WHERE k=?", [format!("task_ckpt_{}", t.id)]);
            }
            Ok(())
        })?;
        Ok(running)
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
    fn carries_solus_db_and_dedupes_messages_and_delivery() {
        let dir = TempDir::new("carry");
        let old = dir.path().join("solus.db");
        let con = Connection::open(&old).unwrap();
        con.execute_batch(
            "CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL); INSERT INTO kv VALUES ('k1','v1');",
        )
        .unwrap();
        drop(con);

        let st = SqliteStore::open(dir.path()).unwrap();
        assert!(!old.exists());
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
