//! Phase 7 SQLite backing for the loopback App API (`app_outbox`,
//! `app_history`, `app_history_fts`), sustained `goals` (VISION V63),
//! `commitments`, `constraints`, `summary_versions`, read-only `board`
//! (kanban), paged `memory` management (edit/delete/export/import), and
//! `pending_work`.
//!
//! `app_outbox`, `app_history`, `app_history_fts`, and `goals` are created
//! idempotently on open without bumping `PRAGMA user_version = 7`, matching
//! `backend/stick/appapi.py` and `backend/stick/goals.py`.

use crate::ftsquery;
use crate::memory_rules as mr;
use crate::SqliteStore;
use rusqlite::{params, Connection, OptionalExtension};
use stick_core::redact::redact_literals;
use stick_core::{
    AppEventRow, AppHistoryRow, BoardTaskRow, CommitmentRow, ConstraintRow, GoalRow, MemoryRow,
    MemoryWriteRequest, ProjectRow, Store, StoreError, SummaryVersionRow, TodoRow,
};

pub const MAX_OUTBOX: i64 = 5000;
pub const MAX_REASONING: i64 = 200;
pub const CONSTRAINT_LIMIT: usize = 50;
pub const CONSTRAINT_MAX_CHARS: usize = 300;

pub const APP_SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS app_outbox (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL,
  payload TEXT NOT NULL,
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS app_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  role TEXT NOT NULL,
  type TEXT NOT NULL,
  text TEXT,
  extra TEXT,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_app_history_ts ON app_history(ts);

CREATE VIRTUAL TABLE IF NOT EXISTS app_history_fts USING fts5(
  text, content='app_history', content_rowid='id');

CREATE TRIGGER IF NOT EXISTS app_history_fts_ai
  AFTER INSERT ON app_history BEGIN
    INSERT INTO app_history_fts(rowid, text) VALUES (new.id, new.text);
  END;

CREATE TRIGGER IF NOT EXISTS app_history_fts_ad
  AFTER DELETE ON app_history BEGIN
    INSERT INTO app_history_fts(app_history_fts, rowid, text)
      VALUES ('delete', old.id, old.text);
  END;

CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created REAL NOT NULL,
  updated REAL NOT NULL,
  steps_left INTEGER NOT NULL,
  secs_left REAL NOT NULL,
  task_id INTEGER,
  run_started REAL,
  note TEXT,
  full_tools INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_goals_status ON goals(status);
"#;

pub fn ensure_tables(conn: &Connection) -> Result<(), StoreError> {
    conn.execute_batch(APP_SCHEMA)
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    // Backfill FTS for any pre-existing app_history rows created without the index.
    let count: i64 = conn
        .query_row("SELECT COUNT(*) FROM app_history", [], |r| r.get(0))
        .unwrap_or(0);
    if count > 0 {
        let fts_count: i64 = conn
            .query_row("SELECT COUNT(*) FROM app_history_fts", [], |r| r.get(0))
            .unwrap_or(0);
        if fts_count == 0 {
            let _ = conn.execute(
                "INSERT INTO app_history_fts(app_history_fts) VALUES('rebuild')",
                [],
            );
        }
    }
    Ok(())
}

fn map_app_history(r: &rusqlite::Row<'_>) -> rusqlite::Result<AppHistoryRow> {
    Ok(AppHistoryRow {
        id: r.get(0)?,
        role: r.get(1)?,
        msg_type: r.get(2)?,
        text: r.get(3)?,
        extra_json: r.get(4)?,
        ts: r.get(5)?,
    })
}

fn map_goal(r: &rusqlite::Row<'_>) -> rusqlite::Result<GoalRow> {
    Ok(GoalRow {
        id: r.get(0)?,
        text: r.get(1)?,
        status: r.get(2)?,
        created: r.get(3)?,
        updated: r.get(4)?,
        steps_left: r.get(5)?,
        secs_left: r.get(6)?,
        task_id: r.get(7)?,
        run_started: r.get(8)?,
        note: r.get(9)?,
        full_tools: r.get::<_, i64>(10)? != 0,
    })
}

fn map_memory(r: &rusqlite::Row<'_>) -> rusqlite::Result<MemoryRow> {
    Ok(MemoryRow {
        id: r.get(0)?,
        kind: r.get(1)?,
        status: r.get(2)?,
        text: r.get(3)?,
        ts: r.get(4)?,
        source: r.get(5)?,
        last_used: r.get(6)?,
        pinned: r.get::<_, i64>(7)? != 0,
        trust: r.get(8)?,
        source_message_id: r.get(9)?,
        chat_id: r.get(10)?,
        words: r.get(11)?,
        superseded_by: r.get(12)?,
        valid_to: r.get(13)?,
        turn_seq: r.get(14)?,
        standing: r.get::<_, i64>(15)? != 0,
    })
}

fn map_commitment(r: &rusqlite::Row<'_>) -> rusqlite::Result<CommitmentRow> {
    Ok(CommitmentRow {
        id: r.get(0)?,
        text: r.get(1)?,
        due: r.get(2)?,
        source_message_id: r.get(3)?,
        status: r.get(4)?,
        created_at: r.get(5)?,
        origin: r.get(6)?,
    })
}

fn map_constraint(r: &rusqlite::Row<'_>) -> rusqlite::Result<ConstraintRow> {
    Ok(ConstraintRow {
        id: r.get(0)?,
        text: r.get(1)?,
        origin: r.get(2)?,
        created_at: r.get(3)?,
        active: r.get::<_, i64>(4)? != 0,
    })
}

fn push_tombstone(c: &Connection, text: &str) {
    let key = mr::fact_norm(text);
    if key.is_empty() {
        return;
    }
    let existing: Option<String> = c
        .query_row("SELECT v FROM kv WHERE k='memory_tombstones'", [], |r| r.get(0))
        .optional()
        .unwrap_or(None);
    let mut list: Vec<String> = existing
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    if !list.contains(&key) {
        list.push(key);
        if list.len() > 200 {
            let start = list.len() - 200;
            list = list[start..].to_vec();
        }
        if let Ok(ser) = serde_json::to_string(&list) {
            let _ = c.execute(
                "INSERT INTO kv(k, v) VALUES('memory_tombstones', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                [ser],
            );
        }
    }
}

impl SqliteStore {
    pub(crate) fn app_outbox_append_impl(
        &self,
        event_type: &str,
        payload_json: &str,
        ts: f64,
        record_history: bool,
        history_text: Option<&str>,
        history_extra_json: Option<&str>,
    ) -> Result<i64, StoreError> {
        let safe_payload = redact_literals(payload_json);
        let safe_text = history_text.map(redact_literals);
        let safe_extra = history_extra_json.map(redact_literals);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO app_outbox(type, payload, ts) VALUES (?, ?, ?)",
                params![event_type, safe_payload, ts],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let seq = c.last_insert_rowid();
            if record_history {
                c.execute(
                    "INSERT INTO app_history(role, type, text, extra, ts) VALUES ('agent', ?, ?, ?, ?)",
                    params![event_type, safe_text, safe_extra, ts],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            let _ = c.execute(
                "DELETE FROM app_outbox WHERE seq <= ? AND type != 'boundary'",
                [seq - MAX_OUTBOX],
            );
            if event_type == "reasoning" {
                let _ = c.execute(
                    "DELETE FROM app_outbox WHERE type='reasoning' AND seq <= \
                     (SELECT seq FROM app_outbox WHERE type='reasoning' ORDER BY seq DESC LIMIT 1 OFFSET ?)",
                    [MAX_REASONING],
                );
            }
            Ok(seq)
        })
    }

    pub(crate) fn app_events_since_impl(
        &self,
        since: i64,
        limit: usize,
    ) -> Result<Vec<AppEventRow>, StoreError> {
        let lim = limit.clamp(1, 500) as i64;
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT seq, type, payload, ts FROM app_outbox WHERE seq > ? ORDER BY seq ASC LIMIT ?")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map(params![since, lim], |r| {
                    Ok(AppEventRow {
                        seq: r.get(0)?,
                        event_type: r.get(1)?,
                        payload_json: r.get(2)?,
                        ts: r.get(3)?,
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

    pub(crate) fn app_last_seq_impl(&self) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            c.query_row("SELECT COALESCE(MAX(seq), 0) FROM app_outbox", [], |r| r.get(0))
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn app_history_add_user_impl(
        &self,
        text: &str,
        extra_json: Option<&str>,
        ts: f64,
    ) -> Result<i64, StoreError> {
        let safe_text = redact_literals(text);
        let safe_extra = extra_json.map(redact_literals);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO app_history(role, type, text, extra, ts) VALUES ('user', 'message', ?, ?, ?)",
                params![safe_text, safe_extra, ts],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn app_history_page_impl(
        &self,
        before: Option<i64>,
        limit: usize,
    ) -> Result<(Vec<AppHistoryRow>, bool), StoreError> {
        let lim = limit.clamp(1, 200);
        let fetch = (lim + 1) as i64;
        self.with_conn(|c| {
            let mut rows = Vec::new();
            if let Some(b) = before {
                let mut stmt = c
                    .prepare(
                        "SELECT id, role, type, text, extra, ts FROM app_history \
                         WHERE id < ? ORDER BY id DESC LIMIT ?",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let it = stmt
                    .query_map(params![b, fetch], map_app_history)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in it {
                    rows.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            } else {
                let mut stmt = c
                    .prepare(
                        "SELECT id, role, type, text, extra, ts FROM app_history \
                         ORDER BY id DESC LIMIT ?",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let it = stmt
                    .query_map([fetch], map_app_history)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in it {
                    rows.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            }
            let has_more = rows.len() > lim;
            rows.truncate(lim);
            rows.reverse();
            Ok((rows, has_more))
        })
    }

    pub(crate) fn app_history_search_impl(
        &self,
        query: &str,
        before: Option<i64>,
        limit: usize,
    ) -> Result<(Vec<AppHistoryRow>, bool), StoreError> {
        let fts = ftsquery::query(query, 0, "and");
        if fts.is_empty() {
            return Err(StoreError::Sqlite("missing q".to_string()));
        }
        let lim = limit.clamp(1, 200);
        let fetch = (lim + 1) as i64;
        self.with_conn(|c| {
            let mut rows = Vec::new();
            if let Some(b) = before {
                let mut stmt = c
                    .prepare(
                        "SELECT h.id, h.role, h.type, h.text, h.extra, h.ts \
                         FROM app_history_fts JOIN app_history h ON h.id = app_history_fts.rowid \
                         WHERE app_history_fts MATCH ? AND h.id < ? ORDER BY h.id DESC LIMIT ?",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let it = stmt
                    .query_map(params![fts, b, fetch], map_app_history)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in it {
                    rows.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            } else {
                let mut stmt = c
                    .prepare(
                        "SELECT h.id, h.role, h.type, h.text, h.extra, h.ts \
                         FROM app_history_fts JOIN app_history h ON h.id = app_history_fts.rowid \
                         WHERE app_history_fts MATCH ? ORDER BY h.id DESC LIMIT ?",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let it = stmt
                    .query_map(params![fts, fetch], map_app_history)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in it {
                    rows.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            }
            let has_more = rows.len() > lim;
            rows.truncate(lim);
            Ok((rows, has_more))
        })
    }

    pub(crate) fn app_history_delete_impl(&self, id: i64) -> Result<Vec<AppHistoryRow>, StoreError> {
        self.with_conn(|c| {
            let row = c
                .query_row(
                    "SELECT id, role, type, text, extra, ts FROM app_history WHERE id=?",
                    [id],
                    map_app_history,
                )
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let Some(found) = row else {
                return Ok(Vec::new());
            };
            c.execute("DELETE FROM app_history WHERE id=?", [id])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(vec![found])
        })
    }

    pub(crate) fn app_history_delete_range_impl(
        &self,
        lo_ts: f64,
        hi_ts: f64,
    ) -> Result<Vec<AppHistoryRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, role, type, text, extra, ts FROM app_history \
                     WHERE ts >= ? AND ts < ? ORDER BY id ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map(params![lo_ts, hi_ts], map_app_history)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut rows = Vec::new();
            for r in it {
                rows.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            drop(stmt);
            c.execute(
                "DELETE FROM app_history WHERE ts >= ? AND ts < ?",
                params![lo_ts, hi_ts],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(rows)
        })
    }

    pub(crate) fn app_history_restore_impl(
        &self,
        rows: &[AppHistoryRow],
    ) -> Result<usize, StoreError> {
        self.with_conn(|c| {
            let mut n = 0usize;
            for r in rows.iter().take(2000) {
                if !matches!(r.role.as_str(), "user" | "agent") {
                    continue;
                }
                if !matches!(
                    r.msg_type.as_str(),
                    "message" | "reply" | "file" | "proactive" | "boundary"
                ) {
                    continue;
                }
                let changed = c
                    .execute(
                        "INSERT OR IGNORE INTO app_history(id, role, type, text, extra, ts) \
                         VALUES (?, ?, ?, ?, ?, ?)",
                        params![r.id, r.role, r.msg_type, r.text, r.extra_json, r.ts],
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                n += changed;
            }
            Ok(n)
        })
    }

    pub(crate) fn app_history_clear_impl(&self) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute("DELETE FROM app_history", [])
                .map(|_| ())
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn goal_add_impl(
        &self,
        text: &str,
        steps_left: i64,
        secs_left: f64,
        full_tools: bool,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text.trim());
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO goals(text, status, created, updated, steps_left, secs_left, full_tools) \
                 VALUES (?, 'active', ?, ?, ?, ?, ?)",
                params![
                    safe,
                    now,
                    now,
                    steps_left,
                    secs_left,
                    if full_tools { 1i64 } else { 0i64 }
                ],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn goal_get_impl(&self, id: i64) -> Result<Option<GoalRow>, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT id, text, status, created, updated, steps_left, secs_left, task_id, run_started, note, full_tools \
                 FROM goals WHERE id=?",
                [id],
                map_goal,
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn goals_list_impl(&self, limit: usize) -> Result<Vec<GoalRow>, StoreError> {
        let lim = limit.clamp(1, 200) as i64;
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, text, status, created, updated, steps_left, secs_left, task_id, run_started, note, full_tools \
                     FROM goals ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, id DESC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map([lim], map_goal)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn goals_active_impl(&self) -> Result<Vec<GoalRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, text, status, created, updated, steps_left, secs_left, task_id, run_started, note, full_tools \
                     FROM goals WHERE status='active' ORDER BY id ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map([], map_goal)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn goal_update_impl(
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
        let safe_note = note.map(redact_literals);
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE goals SET status=?, steps_left=?, secs_left=?, task_id=?, run_started=?, note=?, updated=? WHERE id=?",
                    params![status, steps_left, secs_left, task_id, run_started, safe_note, now, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn commitment_add_impl(
        &self,
        text: &str,
        due: Option<f64>,
        source_message_id: Option<i64>,
        origin: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text.trim());
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO commitments(text, due, source_message_id, status, created_at, origin) \
                 VALUES (?, ?, ?, 'open', ?, ?)",
                params![safe, due, source_message_id, now, origin],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn commitments_list_impl(&self, status: &str) -> Result<Vec<CommitmentRow>, StoreError> {
        if !matches!(status, "open" | "done" | "cancelled" | "all") {
            return Err(StoreError::Sqlite(
                "status is open, done, cancelled or all".to_string(),
            ));
        }
        self.with_conn(|c| {
            let mut out = Vec::new();
            if status == "all" {
                let mut stmt = c
                    .prepare(
                        "SELECT id, text, due, source_message_id, status, created_at, origin \
                         FROM commitments ORDER BY CASE WHEN due IS NULL THEN 1 ELSE 0 END, due ASC, id DESC LIMIT 100",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let it = stmt
                    .query_map([], map_commitment)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in it {
                    out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            } else {
                let mut stmt = c
                    .prepare(
                        "SELECT id, text, due, source_message_id, status, created_at, origin \
                         FROM commitments WHERE status=? \
                         ORDER BY CASE WHEN due IS NULL THEN 1 ELSE 0 END, due ASC, id DESC LIMIT 100",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let it = stmt
                    .query_map([status], map_commitment)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in it {
                    out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            }
            Ok(out)
        })
    }

    pub(crate) fn commitment_set_status_impl(
        &self,
        id: i64,
        status: &str,
    ) -> Result<Option<CommitmentRow>, StoreError> {
        if !matches!(status, "open" | "done" | "cancelled") {
            return Err(StoreError::Sqlite(
                "status is open, done or cancelled".to_string(),
            ));
        }
        self.with_conn(|c| {
            let n = c
                .execute("UPDATE commitments SET status=? WHERE id=?", params![status, id])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            if n == 0 {
                return Ok(None);
            }
            c.query_row(
                "SELECT id, text, due, source_message_id, status, created_at, origin FROM commitments WHERE id=?",
                [id],
                map_commitment,
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn constraints_list_impl(&self) -> Result<Vec<ConstraintRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, text, origin, created_at, active FROM constraints \
                     WHERE active=1 ORDER BY id ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map([], map_constraint)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn constraint_add_impl(
        &self,
        text: &str,
        origin: &str,
        now: f64,
    ) -> Result<ConstraintRow, StoreError> {
        let cleaned: String = redact_literals(text.trim())
            .chars()
            .take(CONSTRAINT_MAX_CHARS)
            .collect();
        if cleaned.trim().is_empty() {
            return Err(StoreError::Sqlite("missing text".to_string()));
        }
        self.with_conn(|c| {
            if let Some(dup) = c
                .query_row(
                    "SELECT id, text, origin, created_at, active FROM constraints \
                     WHERE active=1 AND lower(text)=lower(?) LIMIT 1",
                    [cleaned.trim()],
                    map_constraint,
                )
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?
            {
                return Ok(dup);
            }
            let count: i64 = c
                .query_row("SELECT COUNT(*) FROM constraints WHERE active=1", [], |r| r.get(0))
                .unwrap_or(0);
            if count as usize >= CONSTRAINT_LIMIT {
                return Err(StoreError::Sqlite(format!(
                    "{CONSTRAINT_LIMIT} standing rules is the limit; remove one first"
                )));
            }
            c.execute(
                "INSERT INTO constraints(text, origin, created_at, active) VALUES (?, ?, ?, 1)",
                params![cleaned.trim(), origin, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let id = c.last_insert_rowid();
            Ok(ConstraintRow {
                id,
                text: cleaned.trim().to_string(),
                origin: origin.to_string(),
                created_at: now,
                active: true,
            })
        })
    }

    pub(crate) fn constraint_remove_impl(&self, id: i64, owner: bool) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = if owner {
                c.execute("UPDATE constraints SET active=0 WHERE id=? AND active=1", [id])
            } else {
                c.execute(
                    "UPDATE constraints SET active=0 WHERE id=? AND active=1 AND origin!='owner'",
                    [id],
                )
            }
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn memory_list_paged_impl(
        &self,
        kind: Option<&str>,
        query: Option<&str>,
        before: Option<i64>,
        limit: usize,
    ) -> Result<Vec<MemoryRow>, StoreError> {
        let lim = limit.clamp(1, 200) as i64;
        self.with_conn(|c| {
            let mut sql = String::from(
                "SELECT m.id, m.kind, m.status, m.text, m.ts, m.source, m.last_used, m.pinned, \
                 m.trust, m.source_message_id, m.chat_id, m.words, m.superseded_by, m.valid_to, \
                 m.turn_seq, m.standing FROM memory m",
            );
            let mut binds: Vec<rusqlite::types::Value> = Vec::new();
            let mut conds: Vec<String> = vec!["m.superseded_by IS NULL".to_string()];
            if let Some(q) = query.map(str::trim).filter(|s| !s.is_empty()) {
                let match_q = ftsquery::query(q, 0, "or");
                if match_q.is_empty() {
                    return Ok(Vec::new());
                }
                sql.push_str(" JOIN memory_fts ON memory_fts.rowid = m.id");
                conds.push("memory_fts MATCH ?".to_string());
                binds.push(rusqlite::types::Value::Text(match_q));
            }
            if let Some(k) = kind.map(str::trim).filter(|s| !s.is_empty()) {
                conds.push("m.kind = ?".to_string());
                binds.push(rusqlite::types::Value::Text(k.to_string()));
            }
            if let Some(b) = before {
                conds.push("m.id < ?".to_string());
                binds.push(rusqlite::types::Value::Integer(b));
            }
            sql.push_str(" WHERE ");
            sql.push_str(&conds.join(" AND "));
            sql.push_str(" ORDER BY m.pinned DESC, m.id DESC LIMIT ?");
            binds.push(rusqlite::types::Value::Integer(lim));
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map(rusqlite::params_from_iter(binds), map_memory)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn memory_edit_row_impl(
        &self,
        id: i64,
        text: Option<&str>,
        kind: Option<&str>,
        status: Option<&str>,
    ) -> Result<Option<MemoryRow>, StoreError> {
        if let Some(s) = status {
            if !matches!(s, "confirmed" | "tentative") {
                return Err(StoreError::Sqlite(
                    "status must be confirmed or tentative".to_string(),
                ));
            }
        }
        if let Some(t) = text {
            if t.trim().is_empty() {
                return Err(StoreError::Sqlite("text cannot be blank".to_string()));
            }
        }
        if let Some(k) = kind {
            if k.trim().is_empty() {
                return Err(StoreError::Sqlite("kind cannot be blank".to_string()));
            }
        }
        self.with_conn(|c| {
            let existing = c
                .query_row(
                    "SELECT id, kind, status, text, ts, source, last_used, pinned, trust, \
                     source_message_id, chat_id, words, superseded_by, valid_to, turn_seq, standing \
                     FROM memory WHERE id=?",
                    [id],
                    map_memory,
                )
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let Some(old) = existing else {
                return Ok(None);
            };
            let new_text = text.map(|t| redact_literals(t.trim())).unwrap_or_else(|| old.text.clone());
            let new_kind = kind.map(|k| k.trim().to_string()).unwrap_or_else(|| old.kind.clone());
            let new_status = status.map(ToString::to_string).unwrap_or_else(|| old.status.clone());
            if new_text != old.text {
                let _ = c.execute(
                    "INSERT INTO memory_fts(memory_fts, rowid, text) VALUES ('delete', ?, ?)",
                    params![id, old.text],
                );
            }
            c.execute(
                "UPDATE memory SET text=?, kind=?, status=? WHERE id=?",
                params![new_text, new_kind, new_status, id],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            if new_text != old.text {
                let _ = c.execute(
                    "INSERT INTO memory_fts(rowid, text) VALUES (?, ?)",
                    params![id, new_text],
                );
            }
            let updated = MemoryRow {
                text: new_text,
                kind: new_kind,
                status: new_status,
                ..old
            };
            Ok(Some(updated))
        })
    }

    pub(crate) fn memory_delete_row_impl(&self, id: i64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let old_text: Option<String> = c
                .query_row("SELECT text FROM memory WHERE id=?", [id], |r| r.get(0))
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let Some(txt) = old_text else {
                return Ok(false);
            };
            let _ = c.execute(
                "INSERT INTO memory_fts(memory_fts, rowid, text) VALUES ('delete', ?, ?)",
                params![id, txt],
            );
            c.execute("DELETE FROM memory WHERE id=?", [id])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            push_tombstone(c, &txt);
            Ok(true)
        })
    }

    pub(crate) fn memory_export_markdown_impl(&self) -> Result<String, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT kind, status, text, source, pinned, standing FROM memory \
                     WHERE superseded_by IS NULL ORDER BY kind ASC, pinned DESC, id ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, Option<String>>(3)?,
                        r.get::<_, i64>(4)? != 0,
                        r.get::<_, i64>(5)? != 0,
                    ))
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut by_kind: std::collections::BTreeMap<String, Vec<String>> =
                std::collections::BTreeMap::new();
            for r in rows {
                let (kind, status, text, source, pinned, standing) =
                    r.map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let mut tags = Vec::new();
                if status == "tentative" {
                    tags.push("tentative");
                }
                if pinned {
                    tags.push("pinned");
                }
                if standing {
                    tags.push("standing");
                }
                if let Some(ref src) = source {
                    if !src.is_empty() {
                        tags.push(src.as_str());
                    }
                }
                let suffix = if tags.is_empty() {
                    String::new()
                } else {
                    format!(" ({})", tags.join(", "))
                };
                by_kind.entry(kind).or_default().push(format!("- {text}{suffix}"));
            }
            let mut out = vec!["# Stick Memory Export".to_string()];
            for (kind, lines) in by_kind {
                out.push(format!("\n## {kind}"));
                out.extend(lines);
            }
            let mut nstmt = c
                .prepare("SELECT day, text FROM daily_notes ORDER BY day DESC, id ASC LIMIT 200")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let notes: Vec<(String, String)> = nstmt
                .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?
                .flatten()
                .collect();
            if !notes.is_empty() {
                out.push("\n## daily_notes".to_string());
                for (day, text) in notes {
                    out.push(format!("- [{day}] {text}"));
                }
            }
            Ok(out.join("\n"))
        })
    }

    pub(crate) fn memory_import_markdown_impl(
        &self,
        markdown: &str,
        now: f64,
    ) -> Result<usize, StoreError> {
        let mut kind = "fact".to_string();
        let mut staged = 0usize;
        for line in markdown.lines() {
            let t = line.trim();
            if let Some(h) = t.strip_prefix("## ").or_else(|| t.strip_prefix("# ")) {
                let k = h.trim().to_ascii_lowercase();
                if !k.is_empty() && k != "stick memory export" {
                    kind = k;
                }
                continue;
            }
            if kind == "daily_notes" {
                continue;
            }
            if let Some(item) = t.strip_prefix("- ").or_else(|| t.strip_prefix("* ")) {
                let body = item.trim();
                if body.is_empty() {
                    continue;
                }
                // Strip trailing provenance tag added by memory_export_markdown.
                let clean = match body.rfind(" (") {
                    Some(pos) if body.ends_with(')') => body[..pos].trim(),
                    _ => body,
                };
                if clean.is_empty() {
                    continue;
                }
                let req = MemoryWriteRequest {
                    kind: kind.clone(),
                    text: clean.to_string(),
                    status: "tentative".to_string(),
                    source: Some("import".to_string()),
                    trust: Some("agent".to_string()),
                    source_message_id: None,
                    ts: Some(now),
                    chat_id: None,
                    words: None,
                    now,
                };
                if let Ok(outcome) = self.remember(&req) {
                    if outcome.stored_id().is_some() {
                        staged += 1;
                    }
                }
            }
        }
        Ok(staged)
    }

    pub(crate) fn summary_versions_list_impl(
        &self,
        session: &str,
        limit: usize,
    ) -> Result<Vec<SummaryVersionRow>, StoreError> {
        let lim = limit.clamp(1, 200) as i64;
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, session, text, upto, ts, kind FROM summary_versions \
                     WHERE session=? ORDER BY id DESC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map(params![session, lim], |r| {
                    Ok(SummaryVersionRow {
                        id: r.get(0)?,
                        session: r.get(1)?,
                        text: r.get(2)?,
                        upto: r.get(3)?,
                        ts: r.get(4)?,
                        kind: r.get(5)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn summary_version_restore_impl(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let row: Option<(String, String)> = c
                .query_row(
                    "SELECT session, text FROM summary_versions WHERE id=?",
                    [id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let Some((session, text)) = row else {
                return Ok(false);
            };
            let key = format!("summary:{session}");
            c.execute(
                "INSERT INTO kv(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                params![key, text],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            c.execute(
                "INSERT INTO summary_versions(session, text, upto, ts, kind) VALUES (?, ?, 0, ?, 'restore')",
                params![session, text, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(true)
        })
    }

    pub(crate) fn board_tasks_impl(&self, limit: usize) -> Result<Vec<BoardTaskRow>, StoreError> {
        let lim = limit.clamp(1, 200) as i64;
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT id, title, status, created, finished FROM tasks ORDER BY id DESC LIMIT ?")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map([lim], |r| {
                    Ok(BoardTaskRow {
                        id: r.get(0)?,
                        title: r.get(1)?,
                        status: r.get(2)?,
                        created: r.get(3)?,
                        finished: r.get(4)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn todos_open_impl(&self) -> Result<Vec<TodoRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, text, done, created, task_id, project_id, priority \
                     FROM todos WHERE done=0 ORDER BY id DESC LIMIT 100",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map([], |r| {
                    Ok(TodoRow {
                        id: r.get(0)?,
                        text: r.get(1)?,
                        done: r.get::<_, i64>(2)? != 0,
                        created: r.get(3)?,
                        task_id: r.get(4)?,
                        project_id: r.get(5)?,
                        priority: r.get(6)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn todo_add_impl(
        &self,
        text: &str,
        priority: &str,
        project_id: Option<i64>,
        now: f64,
    ) -> Result<i64, StoreError> {
        let text: String = text.chars().take(500).collect();
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO todos(text, created, project_id, priority) VALUES (?, ?, ?, ?)",
                rusqlite::params![text, now, project_id, priority],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn todo_done_impl(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "UPDATE todos SET done=1, done_at=? WHERE id=? AND done=0",
                rusqlite::params![now, id],
            )
            .map(|n| n > 0)
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn todo_remove_impl(&self, id: i64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            c.execute("DELETE FROM todos WHERE id=? AND done=0", rusqlite::params![id])
                .map(|n| n > 0)
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn project_add_impl(&self, name: &str, now: f64) -> Result<i64, StoreError> {
        let name: String = name.trim().chars().take(80).collect();
        self.with_conn(|c| {
            let found = c.query_row(
                "SELECT id FROM projects WHERE lower(name)=lower(?) LIMIT 1",
                rusqlite::params![name],
                |r| r.get::<_, i64>(0),
            );
            if let Ok(id) = found {
                return Ok(id);
            }
            c.execute(
                "INSERT INTO projects(name, created) VALUES (?, ?)",
                rusqlite::params![name, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn projects_summary_impl(&self) -> Result<Vec<ProjectRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT p.id, p.name, \
                     (SELECT COUNT(*) FROM todos t WHERE t.project_id=p.id AND t.done=0), \
                     (SELECT COUNT(DISTINCT t.task_id) FROM todos t WHERE t.project_id=p.id AND t.task_id IS NOT NULL) \
                     FROM projects p ORDER BY p.name ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let it = stmt
                .query_map([], |r| {
                    Ok(ProjectRow {
                        id: r.get(0)?,
                        name: r.get(1)?,
                        open: r.get(2)?,
                        tasks: r.get(3)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in it {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn schedule_set_active_impl(&self, id: i64, active: bool) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE schedules SET active=? WHERE id=?",
                    params![if active { 1i64 } else { 0i64 }, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn schedule_delete_impl(&self, id: i64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute("DELETE FROM schedules WHERE id=?", [id])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn pending_work_add_impl(
        &self,
        text: &str,
        msg_id: Option<i64>,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text.trim());
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO pending_work(text, msg_id, created, tries, next_at, lease_until, status) \
                 VALUES (?, ?, ?, 0, ?, 0, 'queued')",
                params![safe, msg_id, now, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }
}
