//! The nightly retention pass (Python `Store.prune`): old history and logs go,
//! memory, tasks and summaries stay.

use rusqlite::{params, Connection};
use stick_core::StoreError;

use crate::SqliteStore;

const DAY_S: f64 = 86_400.0;
const KEEP_DAYS: f64 = 365.0;
const ARCHIVE_MAX_ROWS: i64 = 10_000;
const RUNS_DAYS: f64 = 90.0;

#[derive(Debug, Default, PartialEq, Eq)]
pub struct Pruned {
    pub messages: usize,
    pub archived: usize,
    pub seen: usize,
    pub audit: usize,
    pub runs: usize,
}

fn run(c: &Connection, sql: &str, args: impl rusqlite::Params) -> Result<usize, StoreError> {
    c.execute(sql, args)
        .map_err(|e| StoreError::Sqlite(e.to_string()))
}

impl SqliteStore {
    pub fn prune(&self, now: f64) -> Result<Pruned, StoreError> {
        let cutoff = now - KEEP_DAYS * DAY_S;
        self.with_conn(|c| {
            // A message a live fact came from stays, and so does one no
            // summary covers yet.
            let messages = run(
                c,
                "DELETE FROM messages WHERE ts < ?1 \
                 AND id <= (SELECT COALESCE(MAX(v.upto), 0) FROM summary_versions v WHERE v.session = messages.session) \
                 AND NOT EXISTS (SELECT 1 FROM memory m WHERE m.source_message_id = messages.id \
                                 AND (m.superseded_by IS NULL OR m.pinned = 1))",
                params![cutoff],
            )?;
            const UNPROTECTED: &str = "NOT EXISTS (SELECT 1 FROM memory m WHERE m.source_message_id = history_archive.origin_id \
                                       AND (m.superseded_by IS NULL OR m.pinned = 1))";
            let mut archived = run(
                c,
                &format!("DELETE FROM history_archive WHERE ts < ?1 AND {UNPROTECTED}"),
                params![cutoff],
            )?;
            archived += run(
                c,
                &format!(
                    "DELETE FROM history_archive WHERE id IN (SELECT id FROM history_archive \
                     WHERE {UNPROTECTED} ORDER BY ts DESC, id DESC LIMIT -1 OFFSET ?1)"
                ),
                params![ARCHIVE_MAX_ROWS],
            )?;
            let seen = run(c, "DELETE FROM seen_messages WHERE ts < ?1", params![cutoff])?;
            let audit = run(c, "DELETE FROM audit WHERE ts < ?1", params![cutoff])?;
            let runs = run(
                c,
                "DELETE FROM schedule_runs WHERE ts < ?1",
                params![now - RUNS_DAYS * DAY_S],
            )?;
            let pages: i64 = c
                .query_row("PRAGMA page_count", [], |r| r.get(0))
                .unwrap_or(0);
            let free: i64 = c
                .query_row("PRAGMA freelist_count", [], |r| r.get(0))
                .unwrap_or(0);
            if pages > 0 && free * 4 > pages {
                let _ = c.execute_batch("VACUUM");
            }
            Ok(Pruned { messages, archived, seen, audit, runs })
        })
    }
}
