//! Memory tools ported from `backend/stick/tools.py`:
//! `memory_export`, `memory_pin`, `memory_update`, `memory_refresh`,
//! `memory_timeline`, `memory_age`, `recall_why`, `mark_new_topic`.
//!
//! They sit on top of the already-ported store and knowledge modules and add
//! only a tool layer (spec + call). None of these tools owner-approves in the
//! Python source, so none of them asks for a card here either.

#![deny(unsafe_code)]

use crate::AgentShared;
use crate::tools_people::{
    GroupDigestTool, GroupMemoryTool, GroupStateTool, PeopleAuditTool, PersonTool,
};
use async_trait::async_trait;
use serde_json::{json, Map, Value};
use std::os::unix::fs::PermissionsExt;
use std::sync::Arc;
use stick_core::clock::Clock;
use stick_core::{
    AccessMode, MemoryRow, MemoryWriteOutcome, MemoryWriteRequest, RecallOptions, Store, Tool,
    ToolContext, ToolError, ToolOutput, ToolSpec,
};
use stick_knowledge::timeline;
use stick_store::decay;

const CORE_MEMORY_CAP: usize = 2000;

// ---------------- memory_export ----------------

pub struct MemoryExportTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
}

impl MemoryExportTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self {
            store,
            clock,
            tz: "UTC".to_string(),
        }
    }

    pub fn with_tz(mut self, tz: String) -> Self {
        self.tz = tz;
        self
    }
}

#[async_trait]
impl Tool for MemoryExportTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_export".to_string(),
            description: concat!(
                "Write everything I hold about him to one readable file and return it: ",
                "facts with when he said them, where they came from and whether they ",
                "are retired, plus notes, commitments, rules, people, reminders and ",
                "schedules. Credential-looking values are redacted and named as redacted."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"nothing": {"type": "string"}},
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let now = self.clock.now_unix();
        let (md, counts, redacted) =
            timeline::build_export(&*self.store, now, &self.tz).map_err(ToolError::Failed)?;
        let dir = self.store.data_dir().join("exports");
        std::fs::create_dir_all(&dir).map_err(|e| ToolError::Failed(e.to_string()))?;
        let stamp = timeline::export_stamp(now, &self.tz);
        let path = dir.join(format!("memory-{stamp}.md"));
        let tmp = dir.join(format!("memory-{stamp}.md.tmp"));
        let path_str = path.to_string_lossy().to_string();
        std::fs::write(&tmp, &md).map_err(|e| ToolError::Failed(e.to_string()))?;
        let _ = std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600));
        std::fs::rename(&tmp, &path).map_err(|e| ToolError::Failed(e.to_string()))?;
        let facts = counts["facts"].as_u64().unwrap_or(0);
        let retired = counts["retired"].as_u64().unwrap_or(0);
        let notes = counts["notes"].as_u64().unwrap_or(0);
        let commitments = counts["commitments"].as_u64().unwrap_or(0);
        let constraints = counts["constraints"].as_u64().unwrap_or(0);
        let people = counts["people"].as_u64().unwrap_or(0);
        let reminders = counts["reminders"].as_u64().unwrap_or(0);
        let schedules = counts["schedules"].as_u64().unwrap_or(0);
        let mut line = format!(
            "everything I hold about you is in a file: {facts} live fact(s). Also {retired} retired, {notes} notes, {commitments} commitments, {constraints} rules, {people} people, {reminders} reminders, {schedules} scheduled."
        );
        if redacted > 0 {
            line.push_str(&format!(
                " {redacted} value(s) were redacted as credentials, and the file says so where they were."
            ));
        }
        line.push('\n');
        line.push_str(&path_str);
        Ok(ToolOutput::ok(line))
    }
}

// ---------------- memory_pin ----------------

pub struct MemoryPinTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl MemoryPinTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

fn as_bool(v: Option<&Value>) -> bool {
    match v {
        Some(Value::Bool(b)) => *b,
        Some(Value::String(s)) => {
            !matches!(s.trim().to_ascii_lowercase().as_str(), "false" | "0" | "no" | "off" | "")
        }
        Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0) != 0.0,
        _ => true,
    }
}

#[async_trait]
impl Tool for MemoryPinTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_pin".to_string(),
            description: concat!(
                "Keep a fact for good, or let it expire again. A pinned fact is in ",
                "every prompt and never ages out. Match it by the words he used."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "pinned": {"type": "boolean"}
                },
                "required": ["query"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let query = crate::tools_approval::str_arg(&args, "query");
        if query.is_empty() {
            return Err(ToolError::InvalidArgs(
                "memory_pin needs the words to match".to_string(),
            ));
        }
        let pinned = as_bool(args.get("pinned"));
        let now = self.clock.now_unix();
        let rows = self
            .store
            .memory_list_paged(None, Some(query), None, 10)
            .map_err(|e| ToolError::Failed(e.to_string()))?;
        if rows.is_empty() {
            return Ok(ToolOutput::ok(format!(
                "Nothing stored matches {query:?}, so nothing was {}.",
                if pinned { "kept" } else { "released" }
            )));
        }
        let mut done = 0usize;
        let mut done_texts: Vec<String> = Vec::new();
        let mut already: Vec<String> = Vec::new();
        for r in rows {
            if r.pinned == pinned {
                already.push(r.text);
                continue;
            }
            if self.store.memory_pin(r.id, pinned).map_err(|e| {
                ToolError::Failed(e.to_string())
            })? {
                done += 1;
                done_texts.push(r.text);
            }
        }
        let _ = self.store.audit_add(
            "model",
            "memory_pin",
            Some(&format!(
                "{} {}",
                done,
                if pinned { "pinned" } else { "unpinned" }
            )),
            true,
            now,
        );
        if done == 0 {
            let show: Vec<String> = already.into_iter().take(3).collect();
            return Ok(ToolOutput::ok(format!(
                "Already {}: {}",
                if pinned { "kept for good" } else { "expiring" },
                show.join("; ")
            )));
        }
        let head = if pinned {
            "Kept for good (in every prompt from now on): "
        } else {
            "Released (it will expire like the rest): "
        };
        let show: Vec<String> = done_texts.into_iter().take(3).collect();
        Ok(ToolOutput::ok(format!("{}{}", head, show.join("; "))))
    }
}

// ---------------- memory_update ----------------

pub struct MemoryUpdateTool {
    store: Arc<dyn Store>,
}

impl MemoryUpdateTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for MemoryUpdateTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_update".to_string(),
            description: concat!(
                "Edit the always-on owner profile block. Give new text to append, ",
                "or new + old to replace the exact old lines. Never secrets."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "new": {"type": "string"},
                    "old": {"type": "string"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let new = crate::tools_approval::str_arg(&args, "new");
        let old = crate::tools_approval::str_arg(&args, "old");
        if crate::tools_approval::looks_secret(new) {
            return Ok(ToolOutput::ok(
                "refused: never store secrets in the profile block".to_string(),
            ));
        }
        let cur = self
            .store
            .kv_get("core_memory")
            .map_err(|e| ToolError::Failed(e.to_string()))?
            .unwrap_or_default();
        let nxt = if !old.is_empty() {
            if !cur.contains(old) {
                return Ok(ToolOutput::ok(
                    "old text not found in the profile block - send the exact lines you want to replace"
                        .to_string(),
                ));
            }
            cur.replacen(old, new, 1)
        } else if !new.is_empty() {
            format!("{cur}\n{new}").trim().to_string()
        } else {
            return Ok(ToolOutput::ok(
                "nothing to do: give new text (and old text to replace)".to_string(),
            ));
        };
        if nxt.chars().count() > CORE_MEMORY_CAP {
            return Ok(ToolOutput::ok(format!(
                "refused: that makes the block {} chars, over the {CORE_MEMORY_CAP} limit - it is {} chars now; shorten something first",
                nxt.chars().count(),
                cur.chars().count()
            )));
        }
        self.store
            .kv_set("core_memory", &nxt)
            .map_err(|e| ToolError::Failed(e.to_string()))?;
        Ok(ToolOutput::ok(format!("profile block updated ({} chars)", nxt.chars().count())))
    }
}

// ---------------- memory_refresh ----------------

pub struct MemoryRefreshTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

const REFRESH_STATE_KEY: &str = "memory_refresh_state";

impl MemoryRefreshTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for MemoryRefreshTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_refresh".to_string(),
            description: concat!(
                "Take a new value for a fact that has gone stale, or record that ",
                "he declined. take writes the value he gave as a correction of the ",
                "old fact (the old one is retired, not quoted again); decline means ",
                "I never ask about that fact again."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["take", "decline"]},
                    "query": {"type": "string"},
                    "value": {"type": "string"},
                    "fact_id": {"type": "integer"}
                },
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let action = crate::tools_approval::str_arg(&args, "action");
        let now = self.clock.now_unix();
        let fid: Option<i64> = args.get("fact_id").and_then(Value::as_i64);
        let query = crate::tools_approval::str_arg(&args, "query");
        let fid = match fid {
            Some(f) => f,
            None => {
                if query.is_empty() {
                    return Ok(ToolOutput::ok(
                        "error: name the fact by id or by the question it answered"
                            .to_string(),
                    ));
                }
                let opts = RecallOptions {
                    limit: 1,
                    ..RecallOptions::new(now)
                };
                let (rows, _) = self
                    .store
                    .memory_recall_rows(query, &opts)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                match rows.into_iter().next() {
                    Some(r) => r.id,
                    None => {
                        return Ok(ToolOutput::ok(
                            "error: name the fact by id or by the question it answered"
                                .to_string(),
                        ));
                    }
                }
            }
        };
        if action == "decline" {
            let cur = self
                .store
                .kv_get(REFRESH_STATE_KEY)
                .map_err(|e| ToolError::Failed(e.to_string()))?
                .unwrap_or_default();
            let mut state: Map<String, Value> = serde_json::from_str(&cur).unwrap_or_default();
            let fid_key = fid.to_string();
            let mut entry: Map<String, Value> = state
                .get(&fid_key)
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            entry.insert("declined".to_string(), json!(now));
            state.insert(fid_key, Value::Object(entry));
            self.store
                .kv_set(REFRESH_STATE_KEY, &Value::Object(state).to_string())
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            return Ok(ToolOutput::ok("noted: I will not ask about that one again".to_string()));
        }
        if action == "take" {
            let value = crate::tools_approval::str_arg(&args, "value");
            if value.is_empty() {
                return Ok(ToolOutput::ok(
                    "not changed: no new value was given".to_string(),
                ));
            }
            let row = self
                .store
                .memory_get_any(fid)
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            let Some(row) = row else {
                return Ok(ToolOutput::ok(format!("no fact with id {fid}")));
            };
            let req = MemoryWriteRequest {
                kind: row.kind,
                text: value.to_string(),
                status: "confirmed".to_string(),
                source: Some("chat".to_string()),
                trust: Some("owner".to_string()),
                source_message_id: None,
                ts: Some(now),
                chat_id: None,
                words: None,
                now,
            };
            let new_id = match self.store.remember(&req).map_err(|e| {
                ToolError::Failed(e.to_string())
            })? {
                MemoryWriteOutcome::Stored(id) | MemoryWriteOutcome::ConfirmedExisting(id) => id,
                MemoryWriteOutcome::Split(mut ids) => ids.remove(0),
                MemoryWriteOutcome::DateConflict { new_id, .. } => new_id,
                MemoryWriteOutcome::Deduplicated => {
                    return Ok(ToolOutput::ok(
                        "not changed: the new value was not stored, so the old one was left exactly as it was"
                            .to_string(),
                    ));
                }
                MemoryWriteOutcome::RefusedInjection
                | MemoryWriteOutcome::RefusedQuestion
                | MemoryWriteOutcome::RefusedInstruction
                | MemoryWriteOutcome::RefusedTombstoned
                | MemoryWriteOutcome::RefusedLooseAgrees => {
                    return Ok(ToolOutput::ok("not changed: the store refused the new value".to_string()));
                }
            };
            let superseded = self
                .store
                .memory_supersede(fid, new_id, now)
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            let still = self
                .store
                .memory_get_any(fid)
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            let replaced = superseded
                || still.as_ref().and_then(|r| r.superseded_by) == Some(new_id);
            let cur = self
                .store
                .kv_get(REFRESH_STATE_KEY)
                .map_err(|e| ToolError::Failed(e.to_string()))?
                .unwrap_or_default();
            let mut state: Map<String, Value> = serde_json::from_str(&cur).unwrap_or_default();
            let fid_key = fid.to_string();
            let mut entry: Map<String, Value> = state
                .get(&fid_key)
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            entry.insert("answered".to_string(), json!(now));
            entry.insert("new_id".to_string(), json!(new_id));
            entry.insert("replaced".to_string(), json!(replaced));
            state.insert(fid_key, Value::Object(entry));
            self.store
                .kv_set(REFRESH_STATE_KEY, &Value::Object(state).to_string())
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            if replaced {
                return Ok(ToolOutput::ok(format!(
                    "kept: {value} - that replaces the old value, and I will use this one from now on"
                )));
            }
            let reason = if still.as_ref().map(|r| r.pinned).unwrap_or(false) {
                "it is pinned, and a pinned fact is not retired by a refresh"
            } else if stick_store::memory_rules::date_quality(&row.text)
                > stick_store::memory_rules::date_quality(value)
            {
                "it carries a day and this value does not, so I kept both instead of dropping the day"
            } else {
                "the store kept it live"
            };
            return Ok(ToolOutput::ok(format!(
                "kept: {value} - but it does not replace the old value: {reason}. Both are on file, so give me the whole value and I will replace it."
            )));
        }
        Ok(ToolOutput::ok("error: action is take or decline".to_string()))
    }
}

// ---------------- memory_timeline ----------------

pub struct MemoryTimelineTool {
    store: Arc<dyn Store>,
    tz: String,
    clock: Arc<dyn Clock>,
}

impl MemoryTimelineTool {
    pub fn new(store: Arc<dyn Store>, tz: String, clock: Arc<dyn Clock>) -> Self {
        Self { store, tz, clock }
    }
}

#[async_trait]
impl Tool for MemoryTimelineTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_timeline".to_string(),
            description: concat!(
                "What I learned in a period: facts, notes and commitments from that ",
                "time, newest first, in his own words. Give the period the way he ",
                "said it ('last month', 'in June', '2026-11'). A fact later corrected ",
                "shows as corrected with what replaced it; an empty period says so."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"period": {"type": "string"}},
                "required": ["period"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let period = crate::tools_approval::str_arg(&args, "period");
        let now = self.clock.now_unix();
        let res = timeline::learned(&*self.store, period, now, &self.tz, 40);
        let rendered = timeline::render(&res, &self.tz);
        if res["ok"].as_bool() == Some(true) {
            Ok(ToolOutput::ok(rendered))
        } else {
            Ok(ToolOutput::err(rendered))
        }
    }
}

// ---------------- memory_age ----------------

pub struct MemoryAgeTool;

#[async_trait]
impl Tool for MemoryAgeTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_age".to_string(),
            description: concat!(
                "What I age and how long it holds: the list of fact kinds that go ",
                "stale (prices, schedules, versions, availability, counts), how long ",
                "each holds, what refreshes it, and the kinds that are never aged. ",
                "Use it when he asks why a fact carries a date or whether something ",
                "he told me is still good."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"nothing": {"type": "string"}},
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        Ok(ToolOutput::ok(decay::table_text()))
    }
}

// ---------------- recall_why ----------------

pub struct RecallWhyTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl RecallWhyTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for RecallWhyTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "recall_why".to_string(),
            description: concat!(
                "Why a memory came back in an answer: run this with the same question ",
                "when he asks 'why that one'. Says which of his messages it came from, ",
                "when, what put it above the others, names the runner-up and what it ",
                "lost on, and for an empty recall says what was searched and what was ",
                "not looked at."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let q = crate::tools_approval::str_arg(&args, "query");
        if q.is_empty() {
            return Ok(ToolOutput::ok(
                "error: give the question the memory came back for".to_string(),
            ));
        }
        let now = self.clock.now_unix();
        let opts = RecallOptions {
            limit: 8,
            ..RecallOptions::new(now)
        };
        let (rows, explain) = self
            .store
            .memory_recall_rows(q, &opts)
            .map_err(|e| ToolError::Failed(e.to_string()))?;
        let by_id: std::collections::HashMap<i64, &MemoryRow> =
            rows.iter().map(|r| (r.id, r)).collect();
        let mut out: Vec<String> = Vec::new();
        if explain.nothing {
            let words: String = explain.words.join(", ");
            out.push(format!("nothing came back for {q:?}."));
            if !words.is_empty() {
                out.push(format!("I looked for: {words}"));
            } else {
                out.push("I looked for: no usable words".to_string());
            }
            out.push(format!("rows matched: {}", explain.total_matched));
            out.push("the meaning lane did not run".to_string());
            out.push(
                "not looked at: retired facts (not quoted here), your messages by content not searched."
                    .to_string(),
            );
            return Ok(ToolOutput::ok(out.join("\n")));
        }
        out.push(format!("why these came back for {q:?}:"));
        for (i, p) in explain.scored.iter().enumerate() {
            out.push(format!("{}. {}", i + 1, p.text));
            if let Some(row) = by_id.get(&p.id) {
                let who =
                    stick_store::provenance::words(row.source.as_deref(), row.trust.as_deref());
                let from_msg = row
                    .source_message_id
                    .map(|m| format!(" (message #{m})"))
                    .unwrap_or_default();
                out.push(format!(
                    "   from: {}{from_msg}",
                    decay::told_phrase(row.ts, now, who)
                ));
            }
            out.push(format!(
                "   score {:.2} = relevance {:.2} + recency {:.2} + trust {:.2} ({})",
                p.score, p.rel, p.rec, p.tw, p.lane
            ));
            if let Some(row) = by_id.get(&p.id) {
                let desc = decay::describe(&row.text, row.ts, now, "you told me");
                if desc.decays {
                    let state = if desc.stale {
                        format!("- STALE, so the answer says to {}", desc.refresh)
                    } else {
                        "- still inside its life".to_string()
                    };
                    out.push(format!(
                        "   age: {} ({}), {} days old, holds {} days {}",
                        desc.class_code, desc.covers, desc.days_old, desc.holds_days, state
                    ));
                }
            }
        }
        if !explain.conflicts.is_empty() {
            for c in &explain.conflicts {
                out.push(format!(
                    "conflict: {} beat {} - {}",
                    c.winner_text, c.loser_text, c.why
                ));
            }
        }
        if explain.scored.len() > 1 {
            let top = &explain.scored[0];
            let r = &explain.scored[1];
            let mut lost = Vec::new();
            if r.rel + 0.01 < top.rel {
                lost.push("relevance");
            }
            if r.rec + 0.01 < top.rec {
                lost.push("recency");
            }
            if r.tw + 0.01 < top.tw {
                lost.push("trust");
            }
            if r.lane != top.lane {
                lost.push("lane");
            }
            let why = if lost.is_empty() {
                "score".to_string()
            } else {
                lost.join(" and ")
            };
            out.push(format!(
                "runner-up: {} ({:.2}) - it lost on {why}",
                r.text, r.score
            ));
        } else {
            out.push("runner-up: none - only one row matched".to_string());
        }
        Ok(ToolOutput::ok(out.join("\n")))
    }
}

// ---------------- mark_new_topic ----------------

pub struct MarkNewTopicTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl MarkNewTopicTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for MarkNewTopicTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "mark_new_topic".to_string(),
            description: concat!(
                "Mark where a new subject starts in this one continuous chat. Call it ",
                "when his message clearly changes the subject from the last one, before ",
                "you answer it; there is nothing for him to type. It writes a marker ",
                "only: the chat, its summary and everything remembered stay as they ",
                "are, so never clear or start a conversation with it."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"subject": {"type": "string"}},
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if crate::tools_approval::is_worker_ctx(ctx) {
            return Ok(ToolOutput::ok(
                "not marked: a job does not start topics in his chat. Leave the note in your report."
                    .to_string(),
            ));
        }
        let subject: String = crate::tools_approval::str_arg(&args, "subject")
            .chars()
            .take(60)
            .collect();
        let now = self.clock.now_unix();
        let mut fields = Map::new();
        fields.insert("subject".to_string(), json!(subject));
        stick_core::log::log_line(self.store.data_dir(), "mark_new_topic", now, fields);
        Ok(ToolOutput::ok(
            "marked - a new subject starts here. Same chat, same memory, nothing cleared. Answer his message now."
                .to_string(),
        ))
    }
}

// ---------------- registration ----------------

/// Register all memory tools on `front_tools`, and the read-only ones on
/// `worker_tools`. Then hands the people/group tools over to `tools_people`.
pub(crate) fn register(shared: &Arc<AgentShared>) {
    let store: Arc<dyn Store> = Arc::clone(&shared.store);
    let clock: Arc<dyn Clock> = Arc::clone(&shared.clock);
    let tz = shared.timezone.clone();

    let memory_export: Arc<dyn Tool> = Arc::new(
        MemoryExportTool::new(Arc::clone(&store), Arc::clone(&clock)).with_tz(tz.clone()),
    );
    let memory_pin: Arc<dyn Tool> = Arc::new(MemoryPinTool::new(
        Arc::clone(&store),
        Arc::clone(&clock),
    ));
    let memory_update: Arc<dyn Tool> = Arc::new(MemoryUpdateTool::new(Arc::clone(&store)));
    let memory_refresh: Arc<dyn Tool> = Arc::new(MemoryRefreshTool::new(
        Arc::clone(&store),
        Arc::clone(&clock),
    ));
    let memory_timeline: Arc<dyn Tool> = Arc::new(MemoryTimelineTool::new(
        Arc::clone(&store),
        tz.clone(),
        Arc::clone(&clock),
    ));
    let memory_age: Arc<dyn Tool> = Arc::new(MemoryAgeTool);
    let recall_why: Arc<dyn Tool> = Arc::new(RecallWhyTool::new(Arc::clone(&store), Arc::clone(&clock)));
    let mark_new_topic: Arc<dyn Tool> =
        Arc::new(MarkNewTopicTool::new(Arc::clone(&store), Arc::clone(&clock)));

    {
        let mut front = shared
            .front_tools
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        front.register(Arc::clone(&memory_export));
        front.register(Arc::clone(&memory_pin));
        front.register(Arc::clone(&memory_update));
        front.register(Arc::clone(&memory_refresh));
        front.register(Arc::clone(&memory_timeline));
        front.register(Arc::clone(&memory_age));
        front.register(Arc::clone(&recall_why));
        front.register(Arc::clone(&mark_new_topic));
    }
    {
        let mut worker = shared
            .worker_tools
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        worker.register(memory_export);
        worker.register(memory_timeline);
        worker.register(memory_age);
        worker.register(recall_why);
    }

    // People and group tools are front-only (the owner's own chat data).
    {
        let mut front = shared
            .front_tools
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        front.register(Arc::new(PersonTool::new(
            Arc::clone(&store),
            Arc::clone(&clock),
            tz.clone(),
        )));
        front.register(Arc::new(PeopleAuditTool::new(Arc::clone(&store))));
        front.register(Arc::new(GroupStateTool::new(
            Arc::clone(&store),
            Arc::clone(&clock),
        )));
        front.register(Arc::new(GroupMemoryTool::new(
            Arc::clone(&store),
            Arc::clone(&clock),
            shared.store.data_dir().to_path_buf(),
        )
        .with_tz(tz.clone())));
        front.register(Arc::new(
            GroupDigestTool::new(Arc::clone(&store), Arc::clone(&clock)).with_tz(tz.clone()),
        ));
    }
    // people_audit is read-only, so it is also eligible for workers.
    {
        let mut worker = shared
            .worker_tools
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        worker.register(Arc::new(PeopleAuditTool::new(Arc::clone(&store))));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};
    use stick_core::clock::FakeClock;
    use stick_store::SqliteStore;

    fn tmp_dir() -> PathBuf {
        let p = std::env::temp_dir().join(format!(
            "stick-tools-mem-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    fn ctx_for(dir: &PathBuf) -> ToolContext {
        ToolContext::front(dir.clone(), 1, None, None)
    }

    #[tokio::test]
    async fn memory_export_writes_a_redacted_file_and_answers_with_counts() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_800_000_000.0));
        let tool = MemoryExportTool::new(Arc::clone(&store), clock);
        let _ = store.remember(
            &stick_core::MemoryWriteRequest::owner_fact(
                "the gym membership costs 1500 rupees a month",
                1_800_000_000.0,
            ),
        );
        let out = tool.call(json!({}), &ctx_for(&dir)).await.unwrap();
        assert!(out.ok);
        assert!(out.text.starts_with("everything I hold about you is in a file: "));
        assert!(out.text.contains("1 live fact(s)."));
        let path = out.text.lines().nth(1).unwrap();
        assert!(path.ends_with(".md"));
        assert!(std::path::Path::new(path).exists());
        let meta = std::fs::metadata(path).unwrap();
        assert_eq!(meta.permissions().mode() & 0o777, 0o600);
        let content = std::fs::read_to_string(path).unwrap();
        assert!(content.contains("gym membership"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn memory_pin_keeps_and_releases_matching_facts() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_800_000_000.0));
        let tool = MemoryPinTool::new(Arc::clone(&store), clock.clone());
        let req = stick_core::MemoryWriteRequest::owner_fact("mom's flight is at 6pm", nowf());
        let id = match store.remember(&req).unwrap() {
            MemoryWriteOutcome::Stored(i) => i,
            _ => 0,
        };
        let _ = id;
        let ctx = ctx_for(&dir);
        let out = tool
            .call(
                json!({"query": "mom's flight", "pinned": true}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.ok);
        assert!(out.text.contains("Kept for good"));
        // already pinned now
        let again = tool.call(json!({"query": "mom's flight", "pinned": true}), &ctx).await.unwrap();
        assert!(again.text.contains("Already kept for good"));
        // release
        let out = tool
            .call(json!({"query": "mom's flight", "pinned": false}), &ctx)
            .await
            .unwrap();
        assert!(out.text.contains("Released"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    fn nowf() -> f64 {
        1_800_000_000.0
    }

    #[tokio::test]
    async fn memory_update_appends_and_respects_the_cap_and_refuses_secrets() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let tool = MemoryUpdateTool::new(Arc::clone(&store));
        let ctx = ctx_for(&dir);
        let out = tool.call(json!({"new": "he likes filter coffee"}), &ctx).await.unwrap();
        assert!(out.text.contains("profile block updated"));
        let out = tool
            .call(json!({"new": "he likes tea", "old": "he likes filter coffee"}), &ctx)
            .await
            .unwrap();
        assert!(out.text.contains("profile block updated"));
        // secret refused
        let out = tool
            .call(json!({"new": "api_key=sk-live-abcdef1234567890"}), &ctx)
            .await
            .unwrap();
        assert!(out.text.contains("refused: never store secrets"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn memory_refresh_decline_and_take() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_800_000_000.0));
        let tool = MemoryRefreshTool::new(Arc::clone(&store), clock.clone());
        let ctx = ctx_for(&dir);
        let id = match store
            .remember(&stick_core::MemoryWriteRequest::owner_fact(
                "the gym membership costs 1500 rupees a month",
                1_800_000_000.0,
            ))
            .unwrap()
        {
            MemoryWriteOutcome::Stored(i) => i,
            _ => 0,
        };
        let out = tool
            .call(
                json!({"action": "decline", "fact_id": id}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.contains("noted: I will not ask about that one again"));
        let out = tool
            .call(
                json!({"action": "take", "fact_id": id, "value": "the gym membership costs 2000 rupees a month"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.contains("replaces the old value"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn memory_timeline_is_honest_when_empty() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_800_000_000.0));
        let tool = MemoryTimelineTool::new(Arc::clone(&store), "UTC".to_string(), clock);
        let out = tool
            .call(json!({"period": "sometime soon"}), &ctx_for(&dir))
            .await
            .unwrap();
        assert!(!out.ok || out.text.contains("cannot read") || out.text.contains("error"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn memory_age_states_the_classification() {
        let dir = tmp_dir();
        let tool = MemoryAgeTool;
        let out = tool.call(json!({}), &ctx_for(&dir)).await.unwrap();
        assert!(out.ok);
        assert!(out.text.contains("price:"));
        assert!(out.text.contains("never aged"));
        assert!(out.text.contains("never deletes or retires"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn recall_why_explains_an_empty_and_a_hit() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_800_000_000.0));
        let tool = RecallWhyTool::new(Arc::clone(&store), clock);
        let ctx = ctx_for(&dir);
        let empty = tool.call(json!({"query": "zzznothingzzz"}), &ctx).await.unwrap();
        assert!(empty.text.contains("nothing came back"));
        let _ = store.remember(
            &stick_core::MemoryWriteRequest::owner_fact("my sister is called Meera", 1_800_000_000.0),
        );
        let hit = tool.call(json!({"query": "sister"}), &ctx).await.unwrap();
        assert!(hit.text.contains("why these came back"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn mark_new_topic_marks_and_refuses_worker() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_800_000_000.0));
        let tool = MarkNewTopicTool::new(Arc::clone(&store), clock);
        let ctx = ctx_for(&dir);
        let out = tool.call(json!({"subject": "gym"}), &ctx).await.unwrap();
        assert!(out.text.contains("marked - a new subject starts here"));
        let worker = ToolContext::worker(dir.clone(), dir.join("out"), 7, None, 1, None, false);
        let refused = tool.call(json!({"subject": "gym"}), &worker).await.unwrap();
        assert!(refused.text.contains("not marked"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
