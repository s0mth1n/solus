//! Core object-safe traits that decouple the agent loop from transports,
//! model endpoints, tools, storage, and wall-clock time.

use crate::types::{
    AccessMode, AuditRow, ChannelError, ChatRequest, ChatResponse, DecisionRow, DeliveryRow,
    DocumentChunk, FactHistoryChain, HistoryRow, InboundEvent, MemoryRow, MemoryWriteOutcome,
    MemoryWriteRequest, OutboundMessage, ProviderError, RecallExplain, RecallOptions, SendReceipt,
    SentFileRow, StoreError, TaskEvent, TaskNote, TaskRow, ToolContext, ToolError, ToolOutput,
    ToolSpec,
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
    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError>;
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
    fn commit_offset(&self);
    fn rollback_offset(&self);
    fn allowed_users(&self) -> Vec<i64>;
    fn owner_id(&self) -> Option<i64>;
}

pub trait Store: Send + Sync {
    fn data_dir(&self) -> &Path;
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
    fn history_search(&self, query: &str, limit: usize) -> Result<Vec<HistoryRow>, StoreError>;

    fn begin_turn_seq(&self) -> Result<i64, StoreError>;
    fn current_turn_seq(&self) -> Result<i64, StoreError>;
}
