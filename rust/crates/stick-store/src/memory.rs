//! SQLite implementations for Phase 3 Memory, Supersede, Standing facts,
//! Decisions ledger, Audit log, Recall (ranking + respell + bridge + conflict
//! pairing + decay/provenance notes), Fact history, and Archive/Compaction.

use crate::decay;
use crate::ftsquery;
use crate::memory_rules as mr;
use crate::recall_people;
use crate::provenance;
use crate::SqliteStore;
use rusqlite::{params, Connection, OptionalExtension};
use std::collections::{HashMap, HashSet};
use stick_core::redact::redact_literals;
use stick_core::{
    AuditRow, DecisionRow, FactHistoryChain, FactHistoryEntry, HistoryRow, MemoryRow,
    MemoryWriteOutcome, MemoryWriteRequest, RecallConflict, RecallExplain, RecallOptions,
    ScoredFact, StoreError,
};

fn trust_weight(trust: Option<&str>, status: &str) -> f64 {
    let base: f64 = match trust.unwrap_or("").trim().to_ascii_lowercase().as_str() {
        "owner" => 1.0,
        "agent" => 0.6,
        "peer" => 0.4,
        "web" => 0.3,
        _ => 0.6,
    };
    if status.eq_ignore_ascii_case("tentative") {
        base.min(0.3)
    } else {
        base
    }
}

pub(crate) fn map_memory_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<MemoryRow> {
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

pub(crate) const MEM_COLS: &str = "id, kind, status, text, ts, source, last_used, pinned, trust, source_message_id, chat_id, words, superseded_by, valid_to, turn_seq, standing";

fn is_tombstoned(c: &Connection, text: &str) -> bool {
    let key = mr::fact_norm(text);
    if key.is_empty() {
        return false;
    }
    let found: Option<String> = c
        .query_row(
            "SELECT v FROM kv WHERE k='memory_tombstones'",
            [],
            |r| r.get(0),
        )
        .optional()
        .unwrap_or(None);
    let Some(json_str) = found else {
        return false;
    };
    let list: Vec<String> = serde_json::from_str(&json_str).unwrap_or_default();
    list.iter().any(|t| t == &key)
}

fn add_tombstone(c: &Connection, text: &str) {
    let key = mr::fact_norm(text);
    if key.is_empty() {
        return;
    }
    let existing: Option<String> = c
        .query_row(
            "SELECT v FROM kv WHERE k='memory_tombstones'",
            [],
            |r| r.get(0),
        )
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

fn lift_tombstone(c: &Connection, text: &str) {
    let key = mr::fact_norm(text);
    if key.is_empty() {
        return;
    }
    let existing: Option<String> = c
        .query_row(
            "SELECT v FROM kv WHERE k='memory_tombstones'",
            [],
            |r| r.get(0),
        )
        .optional()
        .unwrap_or(None);
    let Some(json_str) = existing else {
        return;
    };
    let mut list: Vec<String> = serde_json::from_str(&json_str).unwrap_or_default();
    let before = list.len();
    list.retain(|t| t != &key);
    if list.len() != before {
        if let Ok(ser) = serde_json::to_string(&list) {
            let _ = c.execute(
                "INSERT INTO kv(k, v) VALUES('memory_tombstones', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                [ser],
            );
        }
    }
}

fn load_memory_vocab(c: &Connection) -> HashSet<String> {
    let mut vocab = HashSet::new();
    // Preferred path: FTS5 vocabulary table limited strictly to memory rows
    // (never `messages`, so typos in user chat do not suppress respelling).
    if let Ok(mut stmt) = c.prepare("SELECT text FROM memory WHERE superseded_by IS NULL") {
        if let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) {
            for r in rows.flatten() {
                for tok in ftsquery::terms(&r, 0) {
                    let low = tok.to_ascii_lowercase();
                    if low.chars().count() >= 3 && !low.chars().all(|ch| ch.is_ascii_digit()) {
                        vocab.insert(low);
                    }
                }
            }
        }
    }
    vocab
}

fn index_memory_row(c: &Connection, id: i64, text: &str) -> Result<(), StoreError> {
    c.execute(
        "INSERT INTO memory_fts(rowid, text) VALUES (?, ?)",
        params![id, text],
    )
    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let _ = c.execute(
        "DELETE FROM vault_fts WHERE source='memory' AND ref=?",
        [id.to_string()],
    );
    let idx_text: String = text
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(2000)
        .collect();
    if !idx_text.is_empty() {
        c.execute(
            "INSERT INTO vault_fts(source, ref, text) VALUES ('memory', ?, ?)",
            params![id.to_string(), idx_text],
        )
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    Ok(())
}

fn unindex_memory_row(c: &Connection, id: i64, old_text: &str) {
    let _ = c.execute(
        "INSERT INTO memory_fts(memory_fts, rowid, text) VALUES ('delete', ?, ?)",
        params![id, old_text],
    );
    let _ = c.execute(
        "DELETE FROM vault_fts WHERE source='memory' AND ref=?",
        [id.to_string()],
    );
}

fn current_turn_seq_conn(c: &Connection) -> i64 {
    c.query_row("SELECT v FROM kv WHERE k='turn_seq'", [], |r| r.get::<_, String>(0))
        .optional()
        .unwrap_or(None)
        .and_then(|s| s.parse::<i64>().ok())
        .unwrap_or(0)
}

fn audit_conn(
    c: &Connection,
    actor: &str,
    action: &str,
    detail: Option<&str>,
    ok: bool,
    now: f64,
) -> Result<i64, StoreError> {
    let safe = detail.map(redact_literals);
    c.execute(
        "INSERT INTO audit(ts, actor, action, detail, ok) VALUES (?, ?, ?, ?, ?)",
        params![now, actor, action, safe, if ok { 1i64 } else { 0i64 }],
    )
    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    Ok(c.last_insert_rowid())
}

fn insert_single_fact(
    c: &Connection,
    req: &MemoryWriteRequest,
    raw_text: &str,
    owner_write: bool,
    today: &str,
) -> Result<MemoryWriteOutcome, StoreError> {
    let cleaned = mr::neutralize_boundaries(&redact_literals(raw_text));
    if cleaned.is_empty() {
        return Ok(MemoryWriteOutcome::Deduplicated);
    }

    // Memory floor (VISION V36):
    // 1. Refuse injection patterns on non-owner paths (strict scope).
    if !owner_write && mr::looks_injection(&cleaned) {
        let _ = audit_conn(c, "memory", "refuse_injection", Some(&cleaned), false, req.now);
        return Ok(MemoryWriteOutcome::RefusedInjection);
    }
    // 2. Questions (incl. tag questions with or without '?') NEVER write.
    if mr::is_question(&cleaned) {
        let _ = audit_conn(c, "memory", "refuse_question", Some(&cleaned), false, req.now);
        return Ok(MemoryWriteOutcome::RefusedQuestion);
    }
    // 3. Refuse imperative instructions on non-owner/auto-extract paths.
    if !owner_write && mr::is_instruction(&cleaned) {
        let _ = audit_conn(c, "memory", "refuse_instruction", Some(&cleaned), false, req.now);
        return Ok(MemoryWriteOutcome::RefusedInstruction);
    }

    let text = if owner_write {
        mr::first_person_fact(&mr::strip_imperative(&cleaned))
    } else {
        mr::strip_imperative(&cleaned)
    };
    if text.is_empty() {
        return Ok(MemoryWriteOutcome::Deduplicated);
    }
    // "Tomorrow" means nothing next week: keep his words and add the date.
    let text = stick_web::dates::annotate_day(&text, today);

    // Tombstone check: owner restating a forgotten fact lifts the tombstone;
    // non-owner re-extraction is refused.
    if is_tombstoned(c, &text) {
        if owner_write {
            lift_tombstone(c, &text);
        } else {
            return Ok(MemoryWriteOutcome::RefusedTombstoned);
        }
    }

    let norm_new = mr::fact_norm(&text);
    let ts_val = req.ts.unwrap_or(req.now);
    let turn_seq = current_turn_seq_conn(c);
    // VISION V35: standing = undated + (money | obligation | List-A quantity noun + number).
    // NEVER set `pinned` here so the row stays correctable and forgettable.
    let standing = if mr::is_standing_fact(&text) { 1i64 } else { 0i64 };

    // Inspect live non-pinned rows of the same kind for dedupe / confirm / supersede.
    let live: Vec<MemoryRow> = {
        let sql = format!(
            "SELECT {MEM_COLS} FROM memory WHERE kind=? AND superseded_by IS NULL AND pinned=0 ORDER BY id ASC"
        );
        let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let rows = stmt
            .query_map([&req.kind], map_memory_row)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let mut out = Vec::new();
        for r in rows {
            out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
        }
        out
    };

    for row in &live {
        let held = mr::fact_norm(&row.text);
        if held == norm_new || mr::bare_restatement(&norm_new, &held) {
            if row.status == "tentative" && req.status == "confirmed" && owner_write {
                c.execute(
                    "UPDATE memory SET status='confirmed', trust='owner', ts=?, standing=? WHERE id=?",
                    params![ts_val, standing, row.id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                return Ok(MemoryWriteOutcome::ConfirmedExisting(row.id));
            }
            return Ok(MemoryWriteOutcome::Deduplicated);
        }
        if mr::currency_only_diff(&row.text, &text) {
            return Ok(MemoryWriteOutcome::Deduplicated);
        }
    }

    // Check which older live rows this new statement supersedes.
    let mut to_supersede: Vec<(i64, String)> = Vec::new();
    let mut date_conflict_with: Option<MemoryRow> = None;
    for row in &live {
        if mr::value_swap(&row.text, &text) || mr::cued_word_change(&row.text, &text) {
            if !owner_write
                && !mr::dates_agree(&row.text, &text)
                && mr::date_quality(&row.text) >= 2
                && mr::date_quality(&text) >= 2
            {
                date_conflict_with = Some(row.clone());
                continue;
            }
            to_supersede.push((row.id, row.text.clone()));
        }
    }

    c.execute(
        "INSERT INTO memory(kind, status, text, ts, source, pinned, trust, source_message_id, chat_id, words, turn_seq, standing) \
         VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
        params![
            req.kind,
            req.status,
            text,
            ts_val,
            req.source,
            req.trust,
            req.source_message_id,
            req.chat_id,
            req.words,
            turn_seq,
            standing,
        ],
    )
    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let new_id = c.last_insert_rowid();
    index_memory_row(c, new_id, &text)?;

    for (old_id, old_text) in to_supersede {
        c.execute(
            "UPDATE memory SET superseded_by=?, valid_to=? WHERE id=? AND pinned=0",
            params![new_id, req.now, old_id],
        )
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
        unindex_memory_row(c, old_id, &old_text);
        let _ = audit_conn(
            c,
            "memory",
            "supersede",
            Some(&format!("{old_id}->{new_id}")),
            true,
            req.now,
        );
    }

    if let Some(old_row) = date_conflict_with {
        return Ok(MemoryWriteOutcome::DateConflict {
            old_id: old_row.id,
            new_id,
            old_text: old_row.text,
            new_text: text,
        });
    }
    Ok(MemoryWriteOutcome::Stored(new_id))
}

impl SqliteStore {
    pub(crate) fn remember_impl(
        &self,
        req: &MemoryWriteRequest,
    ) -> Result<MemoryWriteOutcome, StoreError> {
        let owner_write = req
            .trust
            .as_deref()
            .map(|t| t.eq_ignore_ascii_case("owner"))
            .unwrap_or(false)
            && !matches!(req.source.as_deref(), Some("dream") | Some("web") | Some("peer") | Some("whatsapp_import"));

        // Run injection/question checks on the whole text before splitting.
        let pre_clean = mr::neutralize_boundaries(&redact_literals(&req.text));
        if pre_clean.is_empty() {
            return Ok(MemoryWriteOutcome::Deduplicated);
        }
        if !owner_write && mr::looks_injection(&pre_clean) {
            self.with_conn(|c| {
                let _ = audit_conn(c, "memory", "refuse_injection", Some(&pre_clean), false, req.now);
                Ok(())
            })?;
            return Ok(MemoryWriteOutcome::RefusedInjection);
        }
        if mr::is_question(&pre_clean) {
            self.with_conn(|c| {
                let _ = audit_conn(c, "memory", "refuse_question", Some(&pre_clean), false, req.now);
                Ok(())
            })?;
            return Ok(MemoryWriteOutcome::RefusedQuestion);
        }
        if !owner_write && mr::is_instruction(&pre_clean) {
            self.with_conn(|c| {
                let _ = audit_conn(c, "memory", "refuse_instruction", Some(&pre_clean), false, req.now);
                Ok(())
            })?;
            return Ok(MemoryWriteOutcome::RefusedInstruction);
        }

        let parts = mr::split_two_facts(&req.text);
        let tz = self.timezone.read().unwrap_or_else(|e| e.into_inner()).clone();
        let today = stick_core::tz::fmt_in(&tz, req.ts.unwrap_or(req.now), "%Y-%m-%d")
            .unwrap_or_default();
        self.with_conn(|c| {
            let _ = c.execute_batch("BEGIN IMMEDIATE");
            let res = (|| {
                if parts.len() == 1 {
                    insert_single_fact(c, req, &parts[0], owner_write, &today)
                } else {
                    let mut ids = Vec::new();
                    for p in &parts {
                        if let Some(id) = insert_single_fact(c, req, p, owner_write, &today)?.stored_id() {
                            ids.push(id);
                        }
                    }
                    if ids.is_empty() {
                        Ok(MemoryWriteOutcome::Deduplicated)
                    } else if ids.len() == 1 {
                        Ok(MemoryWriteOutcome::Stored(ids[0]))
                    } else {
                        Ok(MemoryWriteOutcome::Split(ids))
                    }
                }
            })();
            match &res {
                Ok(_) => {
                    let _ = c.execute_batch("COMMIT");
                }
                Err(_) => {
                    let _ = c.execute_batch("ROLLBACK");
                }
            }
            res
        })
    }

    pub(crate) fn memory_get_impl(&self, id: i64) -> Result<Option<MemoryRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!(
                "SELECT {MEM_COLS} FROM memory WHERE id=? AND superseded_by IS NULL"
            );
            c.query_row(&sql, [id], map_memory_row)
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn memory_get_any_impl(&self, id: i64) -> Result<Option<MemoryRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {MEM_COLS} FROM memory WHERE id=?");
            c.query_row(&sql, [id], map_memory_row)
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn memory_all_live_impl(&self, limit: usize) -> Result<Vec<MemoryRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!(
                "SELECT {MEM_COLS} FROM memory WHERE superseded_by IS NULL ORDER BY id DESC LIMIT ?"
            );
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([limit as i64], map_memory_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn memory_all_raw_impl(&self, limit: usize) -> Result<Vec<MemoryRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {MEM_COLS} FROM memory ORDER BY id ASC LIMIT ?");
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([limit as i64], map_memory_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn memory_pin_impl(&self, id: i64, pinned: bool) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE memory SET pinned=? WHERE id=?",
                    params![if pinned { 1i64 } else { 0i64 }, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn memory_supersede_impl(
        &self,
        old_id: i64,
        new_id: i64,
        valid_to: f64,
    ) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            // Pinned rows are excluded from supersede (VISION V35).
            let old_text: Option<String> = c
                .query_row("SELECT text FROM memory WHERE id=?", [old_id], |r| r.get(0))
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let n = c
                .execute(
                    "UPDATE memory SET superseded_by=?, valid_to=? WHERE id=? AND pinned=0",
                    params![new_id, valid_to, old_id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            if n > 0 {
                if let Some(txt) = old_text {
                    unindex_memory_row(c, old_id, &txt);
                }
            }
            Ok(n > 0)
        })
    }

    pub(crate) fn memory_forget_impl(&self, query: &str, now: f64) -> Result<usize, StoreError> {
        let q = query.trim().to_ascii_lowercase();
        if q.is_empty() {
            return Ok(0);
        }
        let q_words: Vec<String> = mr::normalize_words(&q)
            .into_iter()
            .filter(|w| !mr::is_stopword(w) && w.chars().count() >= 2)
            .collect();
        self.with_conn(|c| {
            let sql = format!(
                "SELECT {MEM_COLS} FROM memory WHERE superseded_by IS NULL AND pinned=0"
            );
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_memory_row)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut hits = Vec::new();
            for r in rows {
                let row = r.map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let low = row.text.to_ascii_lowercase();
                let matches_sub = low.contains(&q);
                let matches_words = !q_words.is_empty()
                    && q_words.iter().all(|w| low.contains(w));
                if matches_sub || matches_words {
                    hits.push(row);
                }
            }
            let count = hits.len();
            for row in hits {
                add_tombstone(c, &row.text);
                c.execute(
                    "UPDATE memory SET superseded_by=-1, valid_to=? WHERE id=? AND pinned=0",
                    params![now, row.id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                unindex_memory_row(c, row.id, &row.text);
                let _ = audit_conn(c, "owner", "forget", Some(&row.text), true, now);
            }
            Ok(count)
        })
    }

    fn recall_core(
        &self,
        query: &str,
        opts: &RecallOptions,
    ) -> Result<(Vec<MemoryRow>, Vec<String>, RecallExplain), StoreError> {
        let mut explain = RecallExplain {
            query: query.to_string(),
            ..Default::default()
        };
        let (kept, dropped, bridge_src) = mr::extract_query_words(query);
        explain.words = kept.clone();
        explain.dropped = dropped;
        if kept.is_empty() && bridge_src.is_empty() {
            explain.vague = true;
            explain.nothing = true;
            return Ok((Vec::new(), Vec::new(), explain));
        }

        self.with_conn(|c| {
            let vocab = load_memory_vocab(c);
            let (expanded, respelled) = mr::expand_query_terms(
                query,
                &kept,
                &bridge_src,
                &vocab,
                opts.respell,
                opts.respell_min_stem,
            );
            explain.respelled = respelled;
            let fts_q = ftsquery::join(&expanded);
            let mut candidates: HashMap<i64, (MemoryRow, f64, String)> = HashMap::new();
            let mut order_seen: Vec<i64> = Vec::new();
            let mut raw_bm25: HashMap<i64, f64> = HashMap::new();

            if !fts_q.is_empty() {
                // FTS5 lane over live memory rows (negative bm25 = better match).
                let sql = format!(
                    "SELECT m.{}, bm25(memory_fts) AS rank \
                     FROM memory_fts JOIN memory m ON m.id = memory_fts.rowid \
                     WHERE memory_fts MATCH ? AND m.superseded_by IS NULL \
                     ORDER BY rank ASC LIMIT 60",
                    MEM_COLS.replace(", ", ", m.")
                );
                if let Ok(mut stmt) = c.prepare(&sql) {
                    if let Ok(rows) = stmt.query_map([&fts_q], |r| {
                        let row = map_memory_row(r)?;
                        let rank: f64 = r.get(16).unwrap_or(-1.0);
                        Ok((row, rank))
                    }) {
                        for item in rows.flatten() {
                            let (row, rank) = item;
                            let mag = (-rank).max(0.01);
                            raw_bm25.insert(row.id, mag);
                            if !candidates.contains_key(&row.id) {
                                order_seen.push(row.id);
                            }
                            candidates.insert(row.id, (row, mag, "fts".to_string()));
                        }
                    }
                }
            }

            // LIKE table-scan fallback when FTS5 returned nothing (e.g. partial
            // token, punctuation, or missing FTS index entry).
            if candidates.is_empty() {
                explain.table_scan = true;
                let sql = format!(
                    "SELECT {MEM_COLS} FROM memory WHERE superseded_by IS NULL ORDER BY id DESC"
                );
                let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows = stmt
                    .query_map([], map_memory_row)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in rows.flatten() {
                    let low = r.text.to_ascii_lowercase();
                    if expanded.iter().any(|w| low.contains(w)) {
                        if !candidates.contains_key(&r.id) {
                            order_seen.push(r.id);
                        }
                        candidates.insert(r.id, (r, 0.5, "like".to_string()));
                    }
                }
            }

            // Numeric filter: if the query explicitly asks for a number, drop
            // rows that share none of those numbers (only when at least one row
            // matches the number, so a wrong-number ask still surfaces context).
            let q_nums: Vec<&String> = kept
                .iter()
                .filter(|w| w.chars().all(|ch| ch.is_ascii_digit()))
                .collect();
            if !q_nums.is_empty() {
                let any_num_hit = candidates.values().any(|(r, _, _)| {
                    q_nums.iter().any(|n| r.text.contains(n.as_str()))
                });
                if any_num_hit {
                    candidates.retain(|_, (r, _, _)| {
                        q_nums.iter().any(|n| r.text.contains(n.as_str()))
                    });
                    order_seen.retain(|id| candidates.contains_key(id));
                }
            }

            // Only when no fact matched: a relation the people table holds
            // ("who is the shopkeeper") reaches that person's facts.
            if candidates.is_empty() {
                for name in recall_people::by_relation(c, &kept) {
                    for r in recall_people::facts_about(c, &name, opts.limit) {
                        if !candidates.contains_key(&r.id) {
                            order_seen.push(r.id);
                            candidates.insert(r.id, (r, 0.5, "people".to_string()));
                        }
                    }
                }
            }

            if candidates.is_empty() {
                explain.nothing = true;
                return Ok((Vec::new(), Vec::new(), explain));
            }

            let best_mag = raw_bm25
                .values()
                .copied()
                .fold(0.0_f64, f64::max)
                .max(1e-9);

            // Compute exact VISION / store.py recall score.
            let mut ranked: Vec<(usize, MemoryRow, ScoredFact)> = Vec::new();
            for (pos, id) in order_seen.iter().enumerate() {
                let Some((row, mag, lane)) = candidates.remove(id) else {
                    continue;
                };
                if let Some(ref cid) = opts.chat_id {
                    if row.chat_id.as_deref() != Some(cid.as_str()) && row.chat_id.is_some() {
                        continue;
                    }
                }
                let lex = if lane == "fts" {
                    (mag / best_mag).clamp(0.0, 1.0)
                } else {
                    0.5
                };
                let sem = 0.0_f64;
                let rel = 1.0 - (1.0 - lex) * (1.0 - sem);
                let age_days = ((opts.now - row.ts).max(0.0)) / 86_400.0;
                // VISION V35: standing and pinned rows keep full recency 1.0.
                let rec = if row.pinned || row.standing {
                    1.0
                } else {
                    0.5_f64.powf(age_days / 30.0)
                };
                let tw = trust_weight(row.trust.as_deref(), &row.status);
                let score = 0.5 * rel + 0.3 * rec * rel + 0.2 * tw;
                let sf = ScoredFact {
                    id: row.id,
                    text: row.text.clone(),
                    score,
                    rel,
                    lex,
                    sem,
                    rec,
                    tw,
                    standing: row.standing,
                    pinned: row.pinned,
                    lane,
                };
                ranked.push((pos, row, sf));
            }

            // Sort descending by score; ties preserve incoming lane order.
            ranked.sort_by(|a, b| {
                b.2.score
                    .partial_cmp(&a.2.score)
                    .unwrap_or(std::cmp::Ordering::Equal)
                    .then_with(|| a.0.cmp(&b.0))
            });

            explain.total_matched = ranked.len();
            let mut rows_out: Vec<MemoryRow> = ranked.iter().map(|(_, r, _)| r.clone()).collect();
            let scored_out: Vec<ScoredFact> = ranked.iter().map(|(_, _, s)| s.clone()).collect();
            explain.scored = scored_out;

            // Conflict pairing pass (e.g. "the gate code is 4417" + "the gate code is 4418"):
            // both remain live in the table, recall serves the newer value and
            // notes that it replaced the older one.
            let mut replaced_ids: HashSet<i64> = HashSet::new();
            let mut replaced_note: HashMap<i64, String> = HashMap::new();
            let mut conflicts = Vec::new();
            for i in 0..rows_out.len() {
                for j in (i + 1)..rows_out.len() {
                    let a = &rows_out[i];
                    let b = &rows_out[j];
                    if replaced_ids.contains(&a.id) || replaced_ids.contains(&b.id) {
                        continue;
                    }
                    if mr::is_slot_code_pair(&a.text, &b.text) {
                        let (winner, loser) = if (a.ts, a.id) >= (b.ts, b.id) {
                            (a, b)
                        } else {
                            (b, a)
                        };
                        replaced_ids.insert(loser.id);
                        let when = decay::told_phrase(loser.ts, opts.now, "from");
                        let note_str = format!(
                            "(this replaced the other value he has, {when}: \"{}\")",
                            loser.text
                        );
                        replaced_note.insert(winner.id, note_str.clone());
                        conflicts.push(RecallConflict {
                            winner_id: winner.id,
                            winner_text: winner.text.clone(),
                            loser_id: loser.id,
                            loser_text: loser.text.clone(),
                            why: note_str,
                        });
                    }
                }
            }
            if !replaced_ids.is_empty() {
                rows_out.retain(|r| !replaced_ids.contains(&r.id));
            }
            explain.conflicts = conflicts;

            let limit = opts.limit.max(1);
            rows_out.truncate(limit);
            // One hop: up to three more facts about a person already reached,
            // so a question that needs two of them gets both.
            let mut extra = 0;
            for name in recall_people::reached(c, query, &rows_out) {
                for r in recall_people::facts_about(c, &name, 4) {
                    let other_chat = opts
                        .chat_id
                        .as_ref()
                        .is_some_and(|cid| r.chat_id.as_ref().is_some_and(|c| c != cid));
                    let have = rows_out.iter().any(|x| x.id == r.id);
                    let stale = replaced_ids.contains(&r.id)
                        || rows_out.iter().any(|x| mr::is_slot_code_pair(&x.text, &r.text));
                    if extra < 3 && !other_chat && !have && !stale {
                        rows_out.push(r);
                        extra += 1;
                    }
                }
            }
            let mut lines = Vec::with_capacity(rows_out.len());
            for row in &rows_out {
                let mut parts = Vec::new();
                if let Some(rn) = replaced_note.get(&row.id) {
                    parts.push(rn.clone());
                }
                if opts.dated {
                    let dnote = decay::note(&row.text, row.ts, opts.now, "you told me");
                    if !dnote.is_empty() {
                        parts.push(format!("({dnote})"));
                    } else {
                        let pwords = provenance::words(row.source.as_deref(), row.trust.as_deref());
                        parts.push(format!("({pwords})"));
                    }
                }
                if parts.is_empty() {
                    lines.push(row.text.clone());
                } else {
                    lines.push(format!("{} {}", row.text, parts.join(" ")));
                }
            }
            explain.nothing = lines.is_empty();
            Ok((rows_out, lines, explain))
        })
    }

    pub(crate) fn memory_recall_impl(
        &self,
        query: &str,
        opts: &RecallOptions,
    ) -> Result<(Vec<String>, RecallExplain), StoreError> {
        let (_, lines, explain) = self.recall_core(query, opts)?;
        Ok((lines, explain))
    }

    pub(crate) fn memory_recall_rows_impl(
        &self,
        query: &str,
        opts: &RecallOptions,
    ) -> Result<(Vec<MemoryRow>, RecallExplain), StoreError> {
        let (rows, _, explain) = self.recall_core(query, opts)?;
        Ok((rows, explain))
    }

    pub(crate) fn memory_dump_impl(
        &self,
        limit: usize,
        now: f64,
    ) -> Result<Vec<String>, StoreError> {
        let rows = self.memory_all_live_impl(limit)?;
        let mut out = Vec::with_capacity(rows.len());
        for row in rows {
            let dnote = decay::note(&row.text, row.ts, now, "you told me");
            let tag = if row.status == "tentative" {
                " [tentative]"
            } else {
                ""
            };
            if dnote.is_empty() {
                out.push(format!("{}{tag}", row.text));
            } else {
                out.push(format!("{}{tag} ({dnote})", row.text));
            }
        }
        Ok(out)
    }

    pub(crate) fn fact_history_impl(
        &self,
        id: i64,
    ) -> Result<Option<FactHistoryChain>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {MEM_COLS} FROM memory WHERE id=?");
            let Some(mut cur) = c
                .query_row(&sql, [id], map_memory_row)
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?
            else {
                return Ok(None);
            };
            // Walk forward if caller passed an older row id.
            let mut hops = 0;
            while let Some(next_id) = cur.superseded_by {
                if next_id <= 0 || hops > 32 {
                    break;
                }
                if let Some(next) = c
                    .query_row(&sql, [next_id], map_memory_row)
                    .optional()
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?
                {
                    cur = next;
                    hops += 1;
                } else {
                    break;
                }
            }
            let mut before = Vec::new();
            let mut frontier = vec![cur.id];
            let mut seen = HashSet::new();
            seen.insert(cur.id);
            while let Some(target_id) = frontier.pop() {
                let prev_sql = format!(
                    "SELECT {MEM_COLS} FROM memory WHERE superseded_by=? ORDER BY id DESC"
                );
                let mut stmt = c
                    .prepare(&prev_sql)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows = stmt
                    .query_map([target_id], map_memory_row)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in rows.flatten() {
                    if seen.insert(r.id) {
                        before.push(FactHistoryEntry {
                            text: r.text,
                            valid_to: r.valid_to,
                            rule: "superseded".to_string(),
                        });
                        frontier.push(r.id);
                    }
                }
            }
            Ok(Some(FactHistoryChain {
                now_text: cur.text,
                since_ts: cur.ts,
                before,
            }))
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn decision_add_impl(
        &self,
        decision: &str,
        why: Option<&str>,
        about: Option<&str>,
        made_at: f64,
        source_message_id: Option<i64>,
        task_id: Option<i64>,
        origin: Option<&str>,
    ) -> Result<i64, StoreError> {
        let dec = redact_literals(decision.trim());
        let why_s = why.map(|s| redact_literals(s.trim())).filter(|s| !s.is_empty());
        let about_s = about
            .map(|s| s.trim().to_ascii_lowercase())
            .filter(|s| !s.is_empty());
        self.with_conn(|c| {
            let prev_ids: Vec<i64> = if let Some(ref ab) = about_s {
                let mut stmt = c
                    .prepare(
                        "SELECT id FROM decisions WHERE lower(about)=? AND superseded_by IS NULL ORDER BY id",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows = stmt
                    .query_map([ab], |r| r.get::<_, i64>(0))
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                rows.flatten().collect()
            } else {
                Vec::new()
            };
            c.execute(
                "INSERT INTO decisions(decision, why, about, made_at, source_message_id, task_id, superseded_by, origin) \
                 VALUES (?, ?, ?, ?, ?, ?, NULL, ?)",
                params![
                    dec,
                    why_s,
                    about_s,
                    made_at,
                    source_message_id,
                    task_id,
                    origin.unwrap_or("owner"),
                ],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let new_id = c.last_insert_rowid();
            // Later decision on the same `about` supersedes the old row; both stay kept.
            for old_id in prev_ids {
                c.execute(
                    "UPDATE decisions SET superseded_by=? WHERE id=?",
                    params![new_id, old_id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            let _ = audit_conn(c, "decision", "record", Some(&dec), true, made_at);
            Ok(new_id)
        })
    }

    pub(crate) fn decisions_impl(
        &self,
        about: Option<&str>,
        include_superseded: bool,
        limit: usize,
    ) -> Result<Vec<DecisionRow>, StoreError> {
        self.with_conn(|c| {
            let mut sql = String::from(
                "SELECT id, decision, why, about, made_at, source_message_id, task_id, superseded_by, origin FROM decisions",
            );
            let mut clauses = Vec::new();
            let about_clean = about
                .map(|s| s.trim().to_ascii_lowercase())
                .filter(|s| !s.is_empty());
            if !include_superseded {
                clauses.push("superseded_by IS NULL".to_string());
            }
            if about_clean.is_some() {
                clauses.push("(lower(COALESCE(about, '')) LIKE ? OR lower(decision) LIKE ?)".to_string());
            }
            if !clauses.is_empty() {
                sql.push_str(" WHERE ");
                sql.push_str(&clauses.join(" AND "));
            }
            sql.push_str(" ORDER BY id ASC LIMIT ?");
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let map_row = |r: &rusqlite::Row<'_>| {
                Ok(DecisionRow {
                    id: r.get(0)?,
                    decision: r.get(1)?,
                    why: r.get(2)?,
                    about: r.get(3)?,
                    made_at: r.get(4)?,
                    source_message_id: r.get(5)?,
                    task_id: r.get(6)?,
                    superseded_by: r.get(7)?,
                    origin: r.get(8)?,
                })
            };
            let mut out = Vec::new();
            if let Some(ab) = about_clean {
                let pat = format!("%{ab}%");
                let rows = stmt
                    .query_map(params![pat, pat, limit as i64], map_row)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in rows {
                    out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            } else {
                let rows = stmt
                    .query_map([limit as i64], map_row)
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for r in rows {
                    out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
                }
            }
            Ok(out)
        })
    }

    pub(crate) fn decision_supersede_impl(
        &self,
        old_id: i64,
        new_id: i64,
    ) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE decisions SET superseded_by=? WHERE id=?",
                    params![new_id, old_id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn audit_add_impl(
        &self,
        actor: &str,
        action: &str,
        detail: Option<&str>,
        ok: bool,
        now: f64,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| audit_conn(c, actor, action, detail, ok, now))
    }

    pub(crate) fn audit_list_impl(&self, limit: usize) -> Result<Vec<AuditRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT id, ts, actor, action, detail, ok FROM audit ORDER BY id DESC LIMIT ?")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([limit as i64], |r| {
                    Ok(AuditRow {
                        id: r.get(0)?,
                        ts: r.get(1)?,
                        actor: r.get(2)?,
                        action: r.get(3)?,
                        detail: r.get(4)?,
                        ok: r.get::<_, i64>(5)? != 0,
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

    pub(crate) fn messages_after_impl(
        &self,
        session: &str,
        after_id: i64,
        limit: usize,
    ) -> Result<Vec<(i64, String, String, f64)>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, role, content, ts FROM messages WHERE session=? AND id>? ORDER BY id ASC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map(params![session, after_id, limit as i64], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn replace_history_impl(
        &self,
        session: &str,
        summary_text: &str,
        keep_tail: usize,
        now: f64,
    ) -> Result<usize, StoreError> {
        let safe_summary = redact_literals(summary_text);
        self.with_conn(|c| {
            let _ = c.execute_batch("BEGIN IMMEDIATE");
            let res = (|| {
                let mut stmt = c
                    .prepare(
                        "SELECT id, role, content, ts, msg_id FROM messages WHERE session=? ORDER BY id ASC",
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows: Vec<(i64, String, String, f64, Option<i64>)> = stmt
                    .query_map([session], |r| {
                        Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))
                    })
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                drop(stmt);
                if rows.len() <= keep_tail {
                    return Ok(0usize);
                }
                let cut = rows.len() - keep_tail;
                let archived = &rows[..cut];
                for (id, role, content, ts, _mid) in archived {
                    let scrubbed = redact_literals(content);
                    c.execute(
                        "INSERT INTO history_archive(session, role, content, ts, origin_id) VALUES (?, ?, ?, ?, ?)",
                        params![session, role, scrubbed, ts, id],
                    )
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                    let arch_id = c.last_insert_rowid();
                    let idx_text: String = scrubbed
                        .split_whitespace()
                        .collect::<Vec<_>>()
                        .join(" ")
                        .chars()
                        .take(2000)
                        .collect();
                    if !idx_text.is_empty() {
                        let _ = c.execute(
                            "INSERT INTO vault_fts(source, ref, text) VALUES ('archive', ?, ?)",
                            params![arch_id.to_string(), idx_text],
                        );
                    }
                    c.execute("DELETE FROM messages WHERE id=?", [id])
                        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                }
                let upto_id = archived.last().map(|r| r.0).unwrap_or(0);
                c.execute(
                    "INSERT INTO messages(session, role, content, ts, msg_id) VALUES (?, 'user', ?, ?, NULL)",
                    params![session, safe_summary, now],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                c.execute(
                    "INSERT INTO summary_versions(session, text, upto, ts, kind) VALUES (?, ?, ?, ?, 'compact')",
                    params![session, safe_summary, upto_id, now],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                Ok(archived.len())
            })();
            match &res {
                Ok(_) => {
                    let _ = c.execute_batch("COMMIT");
                }
                Err(_) => {
                    let _ = c.execute_batch("ROLLBACK");
                }
            }
            res
        })
    }

    pub(crate) fn summary_save_impl(
        &self,
        session: &str,
        summary: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(summary);
        self.with_conn(|c| {
            let upto: i64 = c
                .query_row(
                    "SELECT COALESCE(MAX(id), 0) FROM messages WHERE session=?",
                    [session],
                    |r| r.get(0),
                )
                .unwrap_or(0);
            c.execute(
                "INSERT INTO summary_versions(session, text, upto, ts, kind) VALUES (?, ?, ?, ?, 'summary')",
                params![session, safe, upto, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn unsummarized_impl(
        &self,
        session: &str,
    ) -> Result<Vec<(i64, String, String)>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, role, content FROM messages WHERE session=?1 AND id > \
                     COALESCE((SELECT upto FROM summary_versions WHERE session=?1 \
                     ORDER BY id DESC LIMIT 1), 0) ORDER BY id",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([session], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?
                .collect::<Result<Vec<_>, _>>()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(rows)
        })
    }

    pub(crate) fn summary_fold_impl(
        &self,
        session: &str,
        summary: &str,
        upto: i64,
        now: f64,
    ) -> Result<(), StoreError> {
        let safe = redact_literals(summary);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO summary_versions(session, text, upto, ts, kind) \
                 VALUES (?, ?, ?, ?, 'summary')",
                params![session, safe, upto, now],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(())
        })
    }

    pub(crate) fn summary_get_impl(&self, session: &str) -> Result<Option<String>, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT text FROM summary_versions WHERE session=? ORDER BY id DESC LIMIT 1",
                [session],
                |r| r.get(0),
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn history_search_impl(
        &self,
        query: &str,
        limit: usize,
    ) -> Result<Vec<HistoryRow>, StoreError> {
        let fts_q = ftsquery::query(query, 8, "or");
        if fts_q.is_empty() {
            return Ok(Vec::new());
        }
        let lim = limit.max(1);
        self.with_conn(|c| {
            let mut out = Vec::new();
            let mut seen = HashSet::new();
            if let Ok(mut stmt) = c.prepare(
                "SELECT source, ref, text FROM vault_fts \
                 WHERE vault_fts MATCH ? AND source IN ('archive', 'message') \
                 ORDER BY bm25(vault_fts) ASC LIMIT ?",
            ) {
                if let Ok(rows) = stmt.query_map(params![fts_q, (lim * 2) as i64], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                    ))
                }) {
                    for item in rows.flatten() {
                        let (src, _ref_id, text) = item;
                        let redacted = redact_literals(&text);
                        if seen.insert(redacted.clone()) {
                            out.push(HistoryRow {
                                role: src,
                                content: redacted,
                            });
                            if out.len() >= lim {
                                break;
                            }
                        }
                    }
                }
            }
            if out.is_empty() {
                let words = ftsquery::terms(query, 6);
                let mut stmt = c
                    .prepare("SELECT role, content FROM history_archive ORDER BY id DESC LIMIT 100")
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                let rows = stmt
                    .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for item in rows.flatten() {
                    let (role, content) = item;
                    let low = content.to_ascii_lowercase();
                    if words.iter().any(|w| low.contains(&w.to_ascii_lowercase())) {
                        let redacted = redact_literals(&content);
                        if seen.insert(redacted.clone()) {
                            out.push(HistoryRow {
                                role,
                                content: redacted,
                            });
                            if out.len() >= lim {
                                break;
                            }
                        }
                    }
                }
            }
            Ok(out)
        })
    }

    pub(crate) fn begin_turn_seq_impl(&self) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            let next = current_turn_seq_conn(c) + 1;
            c.execute(
                "INSERT INTO kv(k, v) VALUES('turn_seq', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                [next.to_string()],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(next)
        })
    }

    pub(crate) fn current_turn_seq_impl(&self) -> Result<i64, StoreError> {
        self.with_conn(|c| Ok(current_turn_seq_conn(c)))
    }
}
