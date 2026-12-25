//! Phase 6 SQLite operations: page watches, persistent search cache,
//! live-message-safe photo cache, and document chunk maintenance.

use crate::SqliteStore;
use rusqlite::{params, OptionalExtension};
use stick_core::redact::redact_literals;
use stick_core::{PhotoCacheRow, StoreError, WatchRow};

fn map_watch(r: &rusqlite::Row<'_>) -> rusqlite::Result<WatchRow> {
    Ok(WatchRow {
        id: r.get(0)?,
        action: r.get(1)?,
        url: r.get(2)?,
        mode: r.get(3)?,
        pattern: r.get(4)?,
        state: r.get(5)?,
        failures: r.get(6)?,
        every_seconds: r.get(7)?,
        next_due: r.get(8)?,
        active: r.get::<_, i64>(9)? != 0,
        cooldown_seconds: r.get(10)?,
        last_fired: r.get(11)?,
        fire_each: r.get::<_, i64>(12)? != 0,
        kind: r.get(13)?,
        topic: r.get(14)?,
        last_text: r.get(15)?,
        last_status: r.get(16)?,
        ignore_text: r.get(17)?,
        focus_text: r.get(18)?,
        created: r.get(19)?,
    })
}

const WATCH_COLS: &str = "id, action, url, mode, pattern, state, failures, every_seconds, next_due, active, cooldown_seconds, last_fired, fire_each, kind, topic, last_text, last_status, ignore_text, focus_text, created";

impl SqliteStore {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn watch_add_impl(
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
        let safe_url = redact_literals(url);
        let safe_action = action.map(redact_literals);
        let safe_topic = topic.map(redact_literals);
        let safe_pattern = pattern.map(redact_literals);
        let every = every_seconds.max(60);
        let cooldown = cooldown_seconds.max(0);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO watches(action, url, mode, pattern, state, failures, every_seconds, next_due, active, cooldown_seconds, last_fired, fire_each, kind, topic, last_text, last_status, ignore_text, focus_text, created) \
                 VALUES (?, ?, ?, ?, NULL, 0, ?, ?, 1, ?, 0, ?, ?, ?, NULL, 0, ?, ?, ?)",
                params![
                    safe_action,
                    safe_url,
                    mode,
                    safe_pattern,
                    every,
                    next_due,
                    cooldown,
                    if fire_each { 1i64 } else { 0i64 },
                    kind,
                    safe_topic,
                    ignore_text,
                    focus_text,
                    now,
                ],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn watch_get_impl(&self, id: i64) -> Result<Option<WatchRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {WATCH_COLS} FROM watches WHERE id=?");
            c.query_row(&sql, [id], map_watch)
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn watches_active_impl(&self) -> Result<Vec<WatchRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {WATCH_COLS} FROM watches WHERE active=1 ORDER BY id ASC");
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_watch)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn watches_due_impl(&self, now: f64) -> Result<Vec<WatchRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!(
                "SELECT {WATCH_COLS} FROM watches WHERE active=1 AND next_due <= ? ORDER BY next_due ASC, id ASC"
            );
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([now], map_watch)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn watch_update_state_impl(
        &self,
        id: i64,
        state: Option<&str>,
        last_text: Option<&str>,
        last_status: i64,
        failures: i64,
        next_due: f64,
        last_fired: Option<f64>,
    ) -> Result<(), StoreError> {
        let safe_text = last_text.map(redact_literals);
        self.with_conn(|c| {
            if let Some(lf) = last_fired {
                c.execute(
                    "UPDATE watches SET state=?, last_text=?, last_status=?, failures=?, next_due=?, last_fired=? WHERE id=?",
                    params![state, safe_text, last_status, failures, next_due, lf, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            } else {
                c.execute(
                    "UPDATE watches SET state=?, last_text=?, last_status=?, failures=?, next_due=? WHERE id=?",
                    params![state, safe_text, last_status, failures, next_due, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            Ok(())
        })
    }

    pub(crate) fn watch_stop_impl(&self, id: i64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute("UPDATE watches SET active=0 WHERE id=? AND active=1", [id])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn search_cache_get_impl(
        &self,
        qkey: &str,
        min_ts: f64,
    ) -> Result<Option<String>, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT body FROM search_cache WHERE qkey=? AND ts >= ?",
                params![qkey, min_ts],
                |r| r.get::<_, Option<String>>(0),
            )
            .optional()
            .map(|o| o.flatten())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn search_cache_put_impl(
        &self,
        qkey: &str,
        body: &str,
        now: f64,
    ) -> Result<(), StoreError> {
        let safe = redact_literals(body);
        self.with_conn(|c| {
            c.execute(
                "INSERT OR REPLACE INTO search_cache(qkey, ts, body) VALUES (?, ?, ?)",
                params![qkey, now, safe],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn search_cache_prune_impl(
        &self,
        max_age_s: f64,
        max_rows: usize,
        now: f64,
    ) -> Result<usize, StoreError> {
        self.with_conn(|c| {
            let cutoff = now - max_age_s.max(0.0);
            let mut removed = c
                .execute("DELETE FROM search_cache WHERE ts IS NULL OR ts < ?", [cutoff])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let count: i64 = c
                .query_row("SELECT COUNT(*) FROM search_cache", [], |r| r.get(0))
                .unwrap_or(0);
            let excess = count - max_rows as i64;
            if excess > 0 {
                removed += c
                    .execute(
                        "DELETE FROM search_cache WHERE qkey IN (SELECT qkey FROM search_cache ORDER BY ts ASC LIMIT ?)",
                        [excess],
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            Ok(removed)
        })
    }

    pub(crate) fn photo_cache_keep_impl(
        &self,
        path: &str,
        conversation: &str,
        message_id: Option<&str>,
        bytes: i64,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO photo_cache(path, conversation, message_id, bytes, added) \
                 VALUES (?, ?, ?, ?, ?) \
                 ON CONFLICT(path) DO UPDATE SET conversation=excluded.conversation, \
                 message_id=excluded.message_id, bytes=excluded.bytes, added=excluded.added",
                params![path, conversation, message_id, bytes.max(0), now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn photo_cache_list_impl(
        &self,
        conversation: Option<&str>,
    ) -> Result<Vec<PhotoCacheRow>, StoreError> {
        self.with_conn(|c| {
            let map = |r: &rusqlite::Row<'_>| -> rusqlite::Result<PhotoCacheRow> {
                Ok(PhotoCacheRow {
                    id: r.get(0)?,
                    path: r.get(1)?,
                    conversation: r.get(2)?,
                    message_id: r.get(3)?,
                    bytes: r.get(4)?,
                    added: r.get(5)?,
                })
            };
            let mut out = Vec::new();
            if let Some(conv) = conversation {
                let mut stmt = c
                    .prepare("SELECT id, path, conversation, message_id, bytes, added FROM photo_cache WHERE conversation=? ORDER BY added ASC, id ASC")
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows = stmt
                    .query_map([conv], map)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in rows {
                    out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            } else {
                let mut stmt = c
                    .prepare("SELECT id, path, conversation, message_id, bytes, added FROM photo_cache ORDER BY added ASC, id ASC")
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows = stmt
                    .query_map([], map)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in rows {
                    out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            }
            Ok(out)
        })
    }

    pub(crate) fn photo_cache_delete_impl(&self, path: &str) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute("DELETE FROM photo_cache WHERE path=?", [path])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn photo_message_live_impl(&self, message_id: &str) -> Result<bool, StoreError> {
        if message_id.trim().is_empty() {
            return Ok(false);
        }
        self.with_conn(|c| {
            let mid_int = message_id.trim().parse::<i64>().ok();
            if let Some(mid) = mid_int {
                let found: Option<i64> = c
                    .query_row(
                        "SELECT 1 FROM messages WHERE msg_id=? LIMIT 1",
                        [mid],
                        |r| r.get(0),
                    )
                    .optional()
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                if found.is_some() {
                    return Ok(true);
                }
            }
            Ok(false)
        })
    }

    pub(crate) fn delete_document_chunks_impl(&self, document: &str) -> Result<usize, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT id, text FROM document_chunks WHERE document=?")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([document], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut ids = Vec::new();
            for r in rows {
                ids.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            drop(stmt);
            for (id, txt) in &ids {
                let _ = c.execute(
                    "INSERT INTO document_fts(document_fts, rowid, text) VALUES ('delete', ?, ?)",
                    params![id, txt],
                );
            }
            let n = c
                .execute("DELETE FROM document_chunks WHERE document=?", [document])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n)
        })
    }

    pub(crate) fn document_all_names_impl(&self) -> Result<Vec<(String, String, f64)>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT document, path, MAX(ts) FROM document_chunks GROUP BY document ORDER BY MAX(ts) DESC")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, f64>(2)?,
                    ))
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }
}
