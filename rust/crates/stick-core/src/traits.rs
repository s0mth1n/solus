//! Core object-safe traits that decouple the agent loop from transports,
//! model endpoints, tools, storage, and wall-clock time.

use crate::types::{
    AccessMode, AppEventRow, AppHistoryRow, AuditRow, BoardTaskRow, ChannelError, ChatRequest,
    ChatResponse, CommitmentRow, ConstraintRow, DecisionRow, DeliveryRow, DocumentChunk,
    FactHistoryChain, GoalRow, HeldMessageRow, HistoryRow, InboundEvent, MemoryRow,
    MemoryWriteOutcome, MemoryWriteRequest, OutboundMessage, PhotoCacheRow, ProjectRow,
    ProviderError, RecallExplain, RecallOptions, ReminderRow, ScheduleIncidentRow, ScheduleRow,
    ScheduleRunRow, SendReceipt, SentFileRow, StoreError, SummaryVersionRow, TaskEvent, TaskNote,
    TaskRow, TodoRow, ToolContext, ToolError, ToolOutput, ToolSpec, UsageDayRow, UsageDayTotal,
    UsageProviderRow, WatchRow,
};
use async_trait::async_trait;
use serde_json::Value;
use std::path::Path;

#[async_trait]
pub trait Provider: Send + Sync {
    fn name(&self) -> &str;
    fn model(&self) -> &str;
    fn is_light(&self) -> bool {
        false
    }
    fn supports_vision(&self) -> bool {
        false
    }
    fn context_window(&self) -> usize {
        0
    }
    /// Seconds the prompt cache lives on the route that answered last, or
    /// `None` when the route does not cache (Python `LLM.cache_ttl_s`).
    fn cache_ttl_s(&self) -> Option<f64> {
        None
    }
    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError>;

    /// Streaming variant used solely for the phone app's live draft bubbles
    /// (VISION V67). Telegram never calls this and only ever gets whole replies.
    async fn chat_stream(
        &self,
        req: &ChatRequest,
        delta_tx: Option<tokio::sync::mpsc::UnboundedSender<String>>,
    ) -> Result<ChatResponse, ProviderError> {
        let resp = self.chat(req).await?;
        if let Some(tx) = delta_tx {
            if !resp.content.is_empty() && resp.tool_calls.is_empty() {
                let _ = tx.send(resp.content.clone());
            }
        }
        Ok(resp)
    }
}

/// Sink pushed to by `stick-agent` so `appapi` receives real-time events
/// without introducing a crate cycle between `stick-agent` and `stick-integrations`.
pub trait AppEventSink: Send + Sync {
    fn emit_event(&self, event_type: &str, payload: Value) -> i64;
    fn record_user_msg(&self, text: &str, ts: f64) -> Option<i64>;
}

#[async_trait]
pub trait Tool: Send + Sync {
    fn spec(&self) -> ToolSpec;

    /// Undeclared tools are treated as Write (safe default, matches Python #387).
    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError>;
}

#[async_trait]
pub trait Channel: Send + Sync {
    async fn setup(&self) -> Result<(), ChannelError>;
    async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError>;
    async fn send(&self, msg: &OutboundMessage) -> Result<SendReceipt, ChannelError>;
    async fn react(&self, chat_id: i64, message_id: i64, emoji: &str) -> Result<bool, ChannelError>;
    async fn answer_callback(&self, callback_id: &str, text: &str) -> Result<(), ChannelError>;
    async fn edit_message(
        &self,
        chat_id: i64,
        message_id: i64,
        text: &str,
        verbatim: bool,
    ) -> Result<bool, ChannelError>;
    /// Download a file the owner sent, at most `max_bytes` long.
    async fn fetch_file(&self, _file_id: &str, _max_bytes: usize) -> Result<Vec<u8>, ChannelError> {
        Err(ChannelError::Api {
            code: None,
            message: "this channel cannot fetch files".to_string(),
        })
    }
    /// Send 2 to 10 pictures as one album. Without album support each goes
    /// on its own.
    async fn send_album(
        &self,
        chat_id: i64,
        paths: &[std::path::PathBuf],
        reply_to: Option<i64>,
        thread_id: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        let mut last = Err(ChannelError::Api {
            code: None,
            message: "there is nothing to send".to_string(),
        });
        for path in paths {
            last = Ok(self.send_file(chat_id, path, reply_to, thread_id).await?);
        }
        last
    }
    /// Send a file from disk as a document, or as a voice note.
    async fn send_file(
        &self,
        _chat_id: i64,
        _path: &Path,
        _reply_to: Option<i64>,
        _thread_id: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        Err(ChannelError::Api {
            code: None,
            message: "this channel cannot send files".to_string(),
        })
    }
    /// Show that an answer is being written.
    async fn typing(&self, _chat_id: i64, _thread_id: Option<i64>) {}
    fn commit_offset(&self);
    fn rollback_offset(&self);
    fn allowed_users(&self) -> Vec<i64>;
    fn owner_id(&self) -> Option<i64>;
}

pub trait Store: Send + Sync {
    fn data_dir(&self) -> &Path;
    /// Side modules open the store's SQLite file through this path when present.
    fn db_path(&self) -> Option<std::path::PathBuf> {
        None
    }
    /// Undoable manual restore from a named backup in `data/backups`.
    fn restore_from_point(&self, name: &str) -> Result<(String, String), StoreError> {
        let _ = name;
        Err(StoreError::Io("restore is not supported by this store".to_string()))
    }
    fn schema_version(&self) -> Result<i64, StoreError>;

    fn kv_get(&self, key: &str) -> Result<Option<String>, StoreError>;
    fn kv_set(&self, key: &str, value: &str) -> Result<(), StoreError>;
    fn kv_del(&self, key: &str) -> Result<(), StoreError>;

    fn add_message(
        &self,
        session: &str,
        role: &str,
        content: &str,
        msg_id: Option<i64>,
        now: f64,
    ) -> Result<Option<i64>, StoreError>;
    fn history(&self, session: &str, limit: usize) -> Result<Vec<HistoryRow>, StoreError>;
    /// Newest message id and timestamp in a session (Python `chat_last`).
    fn chat_last(&self, session: &str) -> Result<Option<(i64, f64)>, StoreError> {
        let rows = self.messages_after(session, 0, 1_000_000)?;
        Ok(rows.last().map(|(id, _, _, ts)| (*id, *ts)))
    }

    fn task_create(
        &self,
        title: &str,
        brief: &str,
        origin_msg: Option<i64>,
        depth: i64,
        parent_id: Option<i64>,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn task_finish(
        &self,
        task_id: i64,
        status: &str,
        result: &str,
        files_json: &str,
        result_kind: &str,
        now: f64,
    ) -> Result<(), StoreError>;
    fn running_tasks(&self) -> Result<Vec<TaskRow>, StoreError>;
    fn cancel_running_tasks(&self, now: f64) -> Result<Vec<TaskRow>, StoreError>;
    fn park_running_tasks(&self, now: f64) -> Result<Vec<TaskRow>, StoreError>;
    fn task_get(&self, task_id: i64) -> Result<Option<TaskRow>, StoreError>;
    fn recent_tasks(&self, limit: usize) -> Result<Vec<TaskRow>, StoreError>;
    fn tasks_by_status(&self, status: &str) -> Result<Vec<TaskRow>, StoreError>;
    fn task_set_status(
        &self,
        task_id: i64,
        status: &str,
        result: Option<&str>,
    ) -> Result<(), StoreError>;
    fn task_mark_delivered(&self, task_id: i64) -> Result<(), StoreError>;
    fn task_mark_ack_sent(&self, task_id: i64) -> Result<(), StoreError>;
    fn undelivered_finished_tasks(&self) -> Result<Vec<TaskRow>, StoreError>;
    fn cancel_task(
        &self,
        task_id: i64,
        reason: &str,
        now: f64,
    ) -> Result<Option<TaskRow>, StoreError>;
    fn task_note_add(
        &self,
        task_id: i64,
        text: &str,
        kind: &str,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn task_notes_take(&self, task_id: i64) -> Result<Vec<TaskNote>, StoreError>;
    fn task_notes_of(&self, task_id: i64, kind: &str) -> Result<Vec<TaskNote>, StoreError>;
    fn task_event_add(
        &self,
        task_id: i64,
        kind: &str,
        name: &str,
        ok: bool,
        detail: Option<&str>,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn task_events(&self, task_id: i64) -> Result<Vec<TaskEvent>, StoreError>;
    fn claim_message(&self, message_id: i64, now: f64) -> Result<bool, StoreError>;
    fn sent_file_add(
        &self,
        kind: &str,
        name: &str,
        path: &str,
        mid: Option<&str>,
        task_id: Option<i64>,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn recent_sent_files(&self, limit: usize) -> Result<Vec<SentFileRow>, StoreError>;
    fn add_document_chunk(
        &self,
        document: &str,
        path: &str,
        page: i64,
        idx: i64,
        text: &str,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn search_documents(&self, fts_query: &str, limit: usize) -> Result<Vec<DocumentChunk>, StoreError>;
    fn recent_document_chunks(
        &self,
        document: &str,
        limit: usize,
    ) -> Result<Vec<DocumentChunk>, StoreError>;

    fn turn_start(
        &self,
        msg_id: Option<i64>,
        chat: &str,
        text: &str,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn turn_finish(&self, turn_id: i64, stage: &str) -> Result<(), StoreError>;

    /// A line that went to him: `mid` is what a reply to it points at, `asked`
    /// is his message it answered.
    fn said_add(&self, mid: i64, asked: Option<i64>, text: &str, now: f64) -> Result<(), StoreError>;

    /// The line with that id (or the newest answer), and his message behind it.
    fn said_find(&self, mid: Option<i64>) -> Result<Option<(String, Option<i64>)>, StoreError>;

    fn delivery_add(
        &self,
        transport: &str,
        kind: &str,
        summary: &str,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn delivery_sent(&self, id: i64, now: f64) -> Result<(), StoreError>;
    fn delivery_attempt(
        &self,
        id: i64,
        error: &str,
        kind: &str,
        wait_s: Option<f64>,
        now: f64,
    ) -> Result<(), StoreError>;
    fn delivery_get(&self, id: i64) -> Result<Option<DeliveryRow>, StoreError>;

    // ---- Phase 3: Memory, Recall, Decisions, Audit, Archive/Compaction ----
    fn remember(&self, req: &MemoryWriteRequest) -> Result<MemoryWriteOutcome, StoreError>;
    fn memory_get(&self, id: i64) -> Result<Option<MemoryRow>, StoreError>;
    fn memory_get_any(&self, id: i64) -> Result<Option<MemoryRow>, StoreError>;
    fn memory_all_live(&self, limit: usize) -> Result<Vec<MemoryRow>, StoreError>;
    fn memory_all_raw(&self, limit: usize) -> Result<Vec<MemoryRow>, StoreError>;
    fn memory_pin(&self, id: i64, pinned: bool) -> Result<bool, StoreError>;
    fn memory_supersede(
        &self,
        old_id: i64,
        new_id: i64,
        valid_to: f64,
    ) -> Result<bool, StoreError>;
    fn memory_forget(&self, query: &str, now: f64) -> Result<usize, StoreError>;
    fn memory_recall(&self, query: &str, opts: &RecallOptions) -> Result<(Vec<String>, RecallExplain), StoreError>;
    fn memory_recall_rows(&self, query: &str, opts: &RecallOptions) -> Result<(Vec<MemoryRow>, RecallExplain), StoreError>;
    fn memory_dump(&self, limit: usize, now: f64) -> Result<Vec<String>, StoreError>;
    fn fact_history(&self, id: i64) -> Result<Option<FactHistoryChain>, StoreError>;

    fn decision_add(
        &self,
        decision: &str,
        why: Option<&str>,
        about: Option<&str>,
        made_at: f64,
        source_message_id: Option<i64>,
        task_id: Option<i64>,
        origin: Option<&str>,
    ) -> Result<i64, StoreError>;
    fn decisions(&self, about: Option<&str>, include_superseded: bool, limit: usize) -> Result<Vec<DecisionRow>, StoreError>;
    fn decision_supersede(&self, old_id: i64, new_id: i64) -> Result<bool, StoreError>;

    fn audit_add(
        &self,
        actor: &str,
        action: &str,
        detail: Option<&str>,
        ok: bool,
        now: f64,
    ) -> Result<i64, StoreError>;
    fn audit_list(&self, limit: usize) -> Result<Vec<AuditRow>, StoreError>;

    fn messages_after(&self, session: &str, after_id: i64, limit: usize) -> Result<Vec<(i64, String, String, f64)>, StoreError>;
    fn replace_history(
        &self,
        session: &str,
        summary_text: &str,
        keep_tail: usize,
        now: f64,
    ) -> Result<usize, StoreError>;
    fn summary_save(&self, session: &str, summary: &str, now: f64) -> Result<i64, StoreError>;
    fn summary_get(&self, session: &str) -> Result<Option<String>, StoreError>;
    /// Messages the running summary does not cover yet, oldest first, as
    /// `(id, role, content)`.
    fn unsummarized(&self, session: &str) -> Result<Vec<(i64, String, String)>, StoreError>;
    /// Save a summary that covers messages up to and including `upto`.
    fn summary_fold(
        &self,
        session: &str,
        summary: &str,
        upto: i64,
        now: f64,
    ) -> Result<(), StoreError>;
    fn history_search(&self, query: &str, limit: usize) -> Result<Vec<HistoryRow>, StoreError>;

    fn begin_turn_seq(&self) -> Result<i64, StoreError>;
    fn current_turn_seq(&self) -> Result<i64, StoreError>;

    // ---- Phase 5: reminders, schedules, incidents, quiet queue, usage ----

    fn reminder_add(
        &self,
        due: f64,
        text: &str,
        msg_id: Option<i64>,
    ) -> Result<i64, StoreError> {
        let _ = (due, text, msg_id);
        Err(StoreError::Sqlite("reminders not supported".to_string()))
    }
    fn reminders_due(&self, now: f64) -> Result<Vec<ReminderRow>, StoreError> {
        let _ = now;
        Ok(Vec::new())
    }
    fn reminders_upcoming(&self, limit: usize) -> Result<Vec<ReminderRow>, StoreError> {
        let _ = limit;
        Ok(Vec::new())
    }
    fn reminder_mark_fired(&self, id: i64) -> Result<(), StoreError> {
        let _ = id;
        Ok(())
    }
    fn reminder_attempt_failed(&self, id: i64, now: f64) -> Result<(), StoreError> {
        let _ = (id, now);
        Ok(())
    }

    fn reminder_delete(&self, id: i64) -> Result<bool, StoreError> {
        let _ = id;
        Err(StoreError::Sqlite("reminders not supported".to_string()))
    }
    fn reminder_move(&self, id: i64, due: f64) -> Result<bool, StoreError> {
        let _ = (id, due);
        Err(StoreError::Sqlite("reminders not supported".to_string()))
    }
    fn schedule_set_cadence(
        &self,
        id: i64,
        every_seconds: Option<i64>,
        cron: Option<&str>,
        next_due: f64,
    ) -> Result<bool, StoreError> {
        let _ = (id, every_seconds, cron, next_due);
        Err(StoreError::Sqlite("changing a repeat is not supported".to_string()))
    }

    #[allow(clippy::too_many_arguments)]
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
        let _ = (
            every_seconds,
            next_due,
            text,
            cron,
            delete_after_run,
            creator,
            time_from,
            full_tools,
        );
        Err(StoreError::Sqlite("schedules not supported".to_string()))
    }
    fn schedule_get(&self, id: i64) -> Result<Option<ScheduleRow>, StoreError> {
        let _ = id;
        Ok(None)
    }
    fn schedules_active(&self) -> Result<Vec<ScheduleRow>, StoreError> {
        Ok(Vec::new())
    }
    fn schedules_due(&self, now: f64) -> Result<Vec<ScheduleRow>, StoreError> {
        let _ = now;
        Ok(Vec::new())
    }
    fn schedule_set_options(
        &self,
        id: i64,
        precheck: &str,
        deliver: &str,
    ) -> Result<bool, StoreError> {
        let _ = (id, precheck, deliver);
        Ok(false)
    }
    fn schedule_advance(
        &self,
        id: i64,
        next_due: f64,
        last_run_at: f64,
        last_status: &str,
        fired_pending: bool,
    ) -> Result<(), StoreError> {
        let _ = (id, next_due, last_run_at, last_status, fired_pending);
        Ok(())
    }
    fn schedule_deactivate(&self, id: i64, last_status: &str, now: f64) -> Result<(), StoreError> {
        let _ = (id, last_status, now);
        Ok(())
    }
    fn schedule_record_fire(&self, id: i64, day: &str) -> Result<i64, StoreError> {
        let _ = (id, day);
        Ok(0)
    }
    fn schedule_run_start(&self, schedule_id: i64, ts: f64) -> Result<i64, StoreError> {
        let _ = (schedule_id, ts);
        Err(StoreError::Sqlite("schedule_runs not supported".to_string()))
    }
    fn schedule_run_finish(
        &self,
        run_id: i64,
        status: &str,
        note: &str,
        ms: i64,
    ) -> Result<(), StoreError> {
        let _ = (run_id, status, note, ms);
        Ok(())
    }
    fn schedule_run_add(
        &self,
        schedule_id: i64,
        status: &str,
        note: &str,
        ms: i64,
        ts: f64,
    ) -> Result<i64, StoreError> {
        let _ = (schedule_id, status, note, ms, ts);
        Err(StoreError::Sqlite("schedule_runs not supported".to_string()))
    }
    fn schedule_runs(&self, schedule_id: i64, limit: usize) -> Result<Vec<ScheduleRunRow>, StoreError> {
        let _ = (schedule_id, limit);
        Ok(Vec::new())
    }
    fn schedule_run_sweep(&self) -> Result<usize, StoreError> {
        Ok(0)
    }

    fn incident_record(
        &self,
        schedule_id: i64,
        sig: &str,
        failure_type: &str,
        error: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let _ = (schedule_id, sig, failure_type, error, now);
        Err(StoreError::Sqlite("schedule_incidents not supported".to_string()))
    }
    fn incidents_open(&self) -> Result<Vec<ScheduleIncidentRow>, StoreError> {
        Ok(Vec::new())
    }
    fn incident_ack(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        let _ = (id, now);
        Ok(false)
    }
    fn incident_close(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        let _ = (id, now);
        Ok(false)
    }

    fn held_add(
        &self,
        text: &str,
        reply_to: Option<i64>,
        kind: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let _ = (text, reply_to, kind, now);
        Err(StoreError::Sqlite("held_messages not supported".to_string()))
    }
    fn held_all(&self) -> Result<Vec<HeldMessageRow>, StoreError> {
        Ok(Vec::new())
    }
    fn held_clear(&self) -> Result<usize, StoreError> {
        Ok(0)
    }
    fn held_drop(&self, ids: &[i64]) -> Result<usize, StoreError> {
        let _ = ids;
        Ok(0)
    }

    #[allow(clippy::too_many_arguments)]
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
        let _ = (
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
        );
        Ok(())
    }
    fn usage_day_total(&self, day: &str) -> Result<UsageDayTotal, StoreError> {
        let _ = day;
        Ok(UsageDayTotal::default())
    }
    fn usage_span_total(&self, start_day: &str, end_day: &str) -> Result<UsageDayTotal, StoreError> {
        let _ = (start_day, end_day);
        Ok(UsageDayTotal::default())
    }
    fn usage_by_day(&self, since_day: &str) -> Result<Vec<UsageDayRow>, StoreError> {
        let _ = since_day;
        Ok(Vec::new())
    }
    fn usage_by_provider(&self, since_day: &str) -> Result<Vec<UsageProviderRow>, StoreError> {
        let _ = since_day;
        Ok(Vec::new())
    }
    fn usage_unpriced_providers(&self, day: &str) -> Result<Vec<String>, StoreError> {
        let _ = day;
        Ok(Vec::new())
    }
    fn usage_prune(&self, before_day: &str) -> Result<usize, StoreError> {
        let _ = before_day;
        Ok(0)
    }

    fn agent_job_get(&self, name: &str) -> Result<Option<(Option<f64>, Option<String>, f64, Option<f64>)>, StoreError> {
        let _ = name;
        Ok(None)
    }
    fn agent_job_mark_run(
        &self,
        name: &str,
        interval_s: Option<f64>,
        cron: Option<&str>,
        grace_s: f64,
        last_run: f64,
    ) -> Result<(), StoreError> {
        let _ = (name, interval_s, cron, grace_s, last_run);
        Ok(())
    }
    fn kv_prefix(&self, prefix: &str) -> Result<Vec<(String, String)>, StoreError> {
        let _ = prefix;
        Ok(Vec::new())
    }
    fn kv_del_prefix_before(&self, prefix: &str, before_suffix: &str) -> Result<usize, StoreError> {
        let _ = (prefix, before_suffix);
        Ok(0)
    }

    // ---- Phase 4: standing approval rules (VISION V64, V75) ----
    fn rule_add(&self, action_key: &str, granted: f64) -> Result<(), StoreError> {
        let _ = (action_key, granted);
        Ok(())
    }
    fn rule_list(&self) -> Result<Vec<(String, f64)>, StoreError> {
        Ok(Vec::new())
    }
    fn rule_revoke(&self, action_key: &str) -> Result<bool, StoreError> {
        let _ = action_key;
        Ok(false)
    }

    // ---- Phase 6: watches, search cache, photo cache, doc re-indexing ----
    #[allow(clippy::too_many_arguments)]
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
        let _ = (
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
        );
        Err(StoreError::Sqlite("watches not supported".to_string()))
    }
    fn watch_get(&self, id: i64) -> Result<Option<WatchRow>, StoreError> {
        let _ = id;
        Ok(None)
    }
    fn watches_active(&self) -> Result<Vec<WatchRow>, StoreError> {
        Ok(Vec::new())
    }
    fn watches_due(&self, now: f64) -> Result<Vec<WatchRow>, StoreError> {
        let _ = now;
        Ok(Vec::new())
    }
    #[allow(clippy::too_many_arguments)]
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
        let _ = (id, state, last_text, last_status, failures, next_due, last_fired);
        Ok(())
    }
    fn watch_stop(&self, id: i64) -> Result<bool, StoreError> {
        let _ = id;
        Ok(false)
    }

    fn search_cache_get(&self, qkey: &str, min_ts: f64) -> Result<Option<String>, StoreError> {
        let _ = (qkey, min_ts);
        Ok(None)
    }
    fn search_cache_put(&self, qkey: &str, body: &str, now: f64) -> Result<(), StoreError> {
        let _ = (qkey, body, now);
        Ok(())
    }
    fn search_cache_prune(
        &self,
        max_age_s: f64,
        max_rows: usize,
        now: f64,
    ) -> Result<usize, StoreError> {
        let _ = (max_age_s, max_rows, now);
        Ok(0)
    }

    fn photo_cache_keep(
        &self,
        path: &str,
        conversation: &str,
        message_id: Option<&str>,
        bytes: i64,
        now: f64,
    ) -> Result<i64, StoreError> {
        let _ = (path, conversation, message_id, bytes, now);
        Err(StoreError::Sqlite("photo_cache not supported".to_string()))
    }
    fn photo_cache_list(&self, conversation: Option<&str>) -> Result<Vec<PhotoCacheRow>, StoreError> {
        let _ = conversation;
        Ok(Vec::new())
    }
    fn photo_cache_delete(&self, path: &str) -> Result<bool, StoreError> {
        let _ = path;
        Ok(false)
    }
    fn photo_message_live(&self, message_id: &str) -> Result<bool, StoreError> {
        let _ = message_id;
        Ok(false)
    }

    fn delete_document_chunks(&self, document: &str) -> Result<usize, StoreError> {
        let _ = document;
        Ok(0)
    }
    fn document_all_names(&self) -> Result<Vec<(String, String, f64)>, StoreError> {
        Ok(Vec::new())
    }

    // ---- Phase 7: app outbox/history, goals, board, commitments, constraints ----
    fn app_outbox_append(
        &self,
        event_type: &str,
        payload_json: &str,
        ts: f64,
        record_history: bool,
        history_text: Option<&str>,
        history_extra_json: Option<&str>,
    ) -> Result<i64, StoreError> {
        let _ = (
            event_type,
            payload_json,
            ts,
            record_history,
            history_text,
            history_extra_json,
        );
        Err(StoreError::Sqlite("app_outbox not supported".to_string()))
    }
    fn app_events_since(&self, since: i64, limit: usize) -> Result<Vec<AppEventRow>, StoreError> {
        let _ = (since, limit);
        Ok(Vec::new())
    }
    fn app_last_seq(&self) -> Result<i64, StoreError> {
        Ok(0)
    }
    fn app_history_add_user(
        &self,
        text: &str,
        extra_json: Option<&str>,
        ts: f64,
    ) -> Result<i64, StoreError> {
        let _ = (text, extra_json, ts);
        Err(StoreError::Sqlite("app_history not supported".to_string()))
    }
    fn app_history_page(
        &self,
        before: Option<i64>,
        limit: usize,
    ) -> Result<(Vec<AppHistoryRow>, bool), StoreError> {
        let _ = (before, limit);
        Ok((Vec::new(), false))
    }
    fn app_history_search(
        &self,
        query: &str,
        before: Option<i64>,
        limit: usize,
    ) -> Result<(Vec<AppHistoryRow>, bool), StoreError> {
        let _ = (query, before, limit);
        Ok((Vec::new(), false))
    }
    fn app_history_delete(&self, id: i64) -> Result<Vec<AppHistoryRow>, StoreError> {
        let _ = id;
        Ok(Vec::new())
    }
    fn app_history_delete_range(
        &self,
        lo_ts: f64,
        hi_ts: f64,
    ) -> Result<Vec<AppHistoryRow>, StoreError> {
        let _ = (lo_ts, hi_ts);
        Ok(Vec::new())
    }
    fn app_history_restore(&self, rows: &[AppHistoryRow]) -> Result<usize, StoreError> {
        let _ = rows;
        Ok(0)
    }
    fn app_history_clear(&self) -> Result<(), StoreError> {
        Ok(())
    }

    fn goal_add(
        &self,
        text: &str,
        steps_left: i64,
        secs_left: f64,
        full_tools: bool,
        now: f64,
    ) -> Result<i64, StoreError> {
        let _ = (text, steps_left, secs_left, full_tools, now);
        Err(StoreError::Sqlite("goals not supported".to_string()))
    }
    fn goal_get(&self, id: i64) -> Result<Option<GoalRow>, StoreError> {
        let _ = id;
        Ok(None)
    }
    fn goals_list(&self, limit: usize) -> Result<Vec<GoalRow>, StoreError> {
        let _ = limit;
        Ok(Vec::new())
    }
    fn goals_active(&self) -> Result<Vec<GoalRow>, StoreError> {
        Ok(Vec::new())
    }
    #[allow(clippy::too_many_arguments)]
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
        let _ = (id, status, steps_left, secs_left, task_id, run_started, note, now);
        Ok(false)
    }

    fn commitment_add(
        &self,
        text: &str,
        due: Option<f64>,
        source_message_id: Option<i64>,
        origin: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let _ = (text, due, source_message_id, origin, now);
        Err(StoreError::Sqlite("commitments not supported".to_string()))
    }
    fn commitments_list(&self, status: &str) -> Result<Vec<CommitmentRow>, StoreError> {
        let _ = status;
        Ok(Vec::new())
    }
    fn commitment_set_status(
        &self,
        id: i64,
        status: &str,
    ) -> Result<Option<CommitmentRow>, StoreError> {
        let _ = (id, status);
        Ok(None)
    }

    fn constraints_list(&self) -> Result<Vec<ConstraintRow>, StoreError> {
        Ok(Vec::new())
    }
    fn constraint_add(
        &self,
        text: &str,
        origin: &str,
        now: f64,
    ) -> Result<ConstraintRow, StoreError> {
        let _ = (text, origin, now);
        Err(StoreError::Sqlite("constraints not supported".to_string()))
    }
    fn constraint_remove(&self, id: i64, owner: bool) -> Result<bool, StoreError> {
        let _ = (id, owner);
        Ok(false)
    }

    fn memory_list_paged(
        &self,
        kind: Option<&str>,
        query: Option<&str>,
        before: Option<i64>,
        limit: usize,
    ) -> Result<Vec<MemoryRow>, StoreError> {
        let _ = (kind, query, before, limit);
        Ok(Vec::new())
    }
    fn memory_edit_row(
        &self,
        id: i64,
        text: Option<&str>,
        kind: Option<&str>,
        status: Option<&str>,
    ) -> Result<Option<MemoryRow>, StoreError> {
        let _ = (id, text, kind, status);
        Ok(None)
    }
    fn memory_delete_row(&self, id: i64) -> Result<bool, StoreError> {
        let _ = id;
        Ok(false)
    }
    fn memory_export_markdown(&self) -> Result<String, StoreError> {
        Ok(String::new())
    }
    fn memory_import_markdown(&self, markdown: &str, now: f64) -> Result<usize, StoreError> {
        let _ = (markdown, now);
        Ok(0)
    }

    fn summary_versions_list(
        &self,
        session: &str,
        limit: usize,
    ) -> Result<Vec<SummaryVersionRow>, StoreError> {
        let _ = (session, limit);
        Ok(Vec::new())
    }
    fn summary_version_restore(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        let _ = (id, now);
        Ok(false)
    }

    fn board_tasks(&self, limit: usize) -> Result<Vec<BoardTaskRow>, StoreError> {
        let _ = limit;
        Ok(Vec::new())
    }
    fn todos_open(&self) -> Result<Vec<TodoRow>, StoreError> {
        Ok(Vec::new())
    }
    fn projects_summary(&self) -> Result<Vec<ProjectRow>, StoreError> {
        Ok(Vec::new())
    }
    fn todo_add(&self, text: &str, priority: &str, project_id: Option<i64>, now: f64) -> Result<i64, StoreError> {
        let _ = (text, priority, project_id, now);
        Ok(0)
    }
    /// False when there was no open todo of that id.
    fn todo_done(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        let _ = (id, now);
        Ok(false)
    }
    fn todo_remove(&self, id: i64) -> Result<bool, StoreError> {
        let _ = id;
        Ok(false)
    }
    /// The project of that name, made if there is none.
    fn project_add(&self, name: &str, now: f64) -> Result<i64, StoreError> {
        let _ = (name, now);
        Ok(0)
    }
    fn schedule_set_active(&self, id: i64, active: bool) -> Result<bool, StoreError> {
        let _ = (id, active);
        Ok(false)
    }
    fn schedule_delete(&self, id: i64) -> Result<bool, StoreError> {
        let _ = id;
        Ok(false)
    }
    fn pending_work_add(&self, text: &str, msg_id: Option<i64>, now: f64) -> Result<i64, StoreError> {
        let _ = (text, msg_id, now);
        Ok(0)
    }
}
