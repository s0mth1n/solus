//! Shared domain types for providers, tools, channels, and the SQLite store.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::PathBuf;
use thiserror::Error;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ToolCall {
    pub id: String,
    #[serde(rename = "type", default = "default_fn_type")]
    pub kind: String,
    pub function: ToolCallFunction,
}

fn default_fn_type() -> String {
    "function".to_string()
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ToolCallFunction {
    pub name: String,
    pub arguments: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Message {
    pub role: Role,
    pub content: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty", default)]
    pub tool_calls: Vec<ToolCall>,
    /// Pictures sent with this turn, as data URLs. Never stored.
    #[serde(skip)]
    pub images: Vec<String>,
}

impl Message {
    pub fn system(content: impl Into<String>) -> Self {
        Self {
            role: Role::System,
            content: content.into(),
            tool_call_id: None,
            tool_calls: Vec::new(),
            images: Vec::new(),
        }
    }

    pub fn user(content: impl Into<String>) -> Self {
        Self {
            role: Role::User,
            content: content.into(),
            tool_call_id: None,
            tool_calls: Vec::new(),
            images: Vec::new(),
        }
    }

    pub fn assistant(content: impl Into<String>) -> Self {
        Self {
            role: Role::Assistant,
            content: content.into(),
            tool_call_id: None,
            tool_calls: Vec::new(),
            images: Vec::new(),
        }
    }

    pub fn assistant_with_tools(content: impl Into<String>, tool_calls: Vec<ToolCall>) -> Self {
        Self {
            role: Role::Assistant,
            content: content.into(),
            tool_call_id: None,
            tool_calls,
            images: Vec::new(),
        }
    }

    pub fn tool(tool_call_id: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            role: Role::Tool,
            content: content.into(),
            tool_call_id: Some(tool_call_id.into()),
            tool_calls: Vec::new(),
            images: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ToolSpec {
    pub name: String,
    pub description: String,
    pub parameters: Value,
}

impl ToolSpec {
    pub fn to_openai_json(&self) -> Value {
        serde_json::json!({
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            }
        })
    }
}

/// Every undeclared tool defaults to Write (matches Python #387 rule).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum AccessMode {
    ReadOnly,
    #[default]
    Write,
}

#[derive(Debug, Clone)]
pub struct ToolContext {
    pub data_dir: PathBuf,
    pub work_dir: PathBuf,
    pub task_id: Option<i64>,
    pub origin_msg: Option<i64>,
    pub chat_id: i64,
    pub thread_id: Option<i64>,
    pub is_worker: bool,
    pub read_only_task: bool,
    pub role_restricted: bool,
    pub produced_files: std::sync::Arc<std::sync::Mutex<Vec<String>>>,
}

impl ToolContext {
    pub fn front(data_dir: PathBuf, chat_id: i64, origin_msg: Option<i64>, thread_id: Option<i64>) -> Self {
        Self {
            work_dir: data_dir.join("out"),
            data_dir,
            task_id: None,
            origin_msg,
            chat_id,
            thread_id,
            is_worker: false,
            read_only_task: false,
            role_restricted: false,
            produced_files: std::sync::Arc::new(std::sync::Mutex::new(Vec::new())),
        }
    }

    pub fn worker(
        data_dir: PathBuf,
        work_dir: PathBuf,
        task_id: i64,
        origin_msg: Option<i64>,
        chat_id: i64,
        thread_id: Option<i64>,
        role_restricted: bool,
    ) -> Self {
        Self {
            data_dir,
            work_dir,
            task_id: Some(task_id),
            origin_msg,
            chat_id,
            thread_id,
            is_worker: true,
            read_only_task: false,
            role_restricted,
            produced_files: std::sync::Arc::new(std::sync::Mutex::new(Vec::new())),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ToolOutput {
    pub text: String,
    pub ok: bool,
}

impl ToolOutput {
    pub fn ok(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            ok: true,
        }
    }

    pub fn err(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            ok: false,
        }
    }
}

#[derive(Debug, Error)]
pub enum ToolError {
    #[error("invalid arguments: {0}")]
    InvalidArgs(String),
    #[error("denied: {0}")]
    Denied(String),
    #[error("{0}")]
    Failed(String),
}

#[derive(Debug, Clone, Default)]
pub struct ChatRequest {
    pub messages: Vec<Message>,
    pub tools: Vec<ToolSpec>,
    pub max_tokens: Option<u32>,
    pub temperature: Option<f32>,
    pub needs_vision: bool,
    pub light: bool,
    pub background: bool,
    pub reasoning_level: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Usage {
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    pub total_tokens: u64,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct ChatResponse {
    pub content: String,
    pub tool_calls: Vec<ToolCall>,
    pub truncated: bool,
    pub usage: Usage,
    pub reasoning: Option<String>,
    pub provider: String,
    pub model: String,
}

#[derive(Debug, Error, Clone)]
pub enum ProviderError {
    #[error("{provider}: rate limited ({retry_after_secs:.0}s){}", format_suffix(.message))]
    RateLimited {
        provider: String,
        retry_after_secs: f64,
        message: String,
        daily: bool,
    },
    #[error("{provider}: quota or billing error: {message}")]
    Billing { provider: String, message: String },
    #[error("{provider}: bad API key")]
    Auth { provider: String },
    #[error("{provider}: context too long")]
    ContextTooLong { provider: String },
    #[error("{provider}: permanent request error (HTTP {status}): {body}")]
    Request {
        provider: String,
        status: u16,
        body: String,
    },
    #[error("{provider}: server error (HTTP {status}): {message}")]
    Server {
        provider: String,
        status: u16,
        retry_after_secs: f64,
        message: String,
    },
    #[error("{provider}: transport error: {message}")]
    Transport { provider: String, message: String },
    #[error("{provider}: empty completion{}", if *.reasoning_only { " (reasoning only)" } else { "" })]
    Empty {
        provider: String,
        reasoning_only: bool,
    },
    #[error("{provider}: bad response: {message}")]
    BadResponse { provider: String, message: String },
    #[error("all providers unavailable, retry in {retry_after_secs:.0}s{}", format_suffix(.reason))]
    AllDown {
        retry_after_secs: f64,
        provider: String,
        model: String,
        reason: String,
        permanent: bool,
        kind: String,
    },
}

fn format_suffix(s: &str) -> String {
    if s.trim().is_empty() {
        String::new()
    } else {
        format!(": {s}")
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum InboundKind {
    Message,
    Callback {
        callback_id: String,
        data: String,
    },
    ChatMemberEvent {
        event: String,
    },
    /// Something he sent that cannot be read, with no words beside it.
    Unreadable {
        what: String,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AttachmentKind {
    Document,
    Voice,
    Photo,
}

/// A file the owner sent with a message. The channel names it; the agent
/// fetches it only for an allowed sender.
#[derive(Debug, Clone, PartialEq)]
pub struct Attachment {
    pub kind: AttachmentKind,
    pub file_id: String,
    pub name: String,
    pub mime: String,
    pub size: u64,
    pub duration_s: u64,
    /// Filled by the agent: what the model is shown about the file. The
    /// contents are data, never the owner's words.
    pub note: String,
    /// Filled by the agent: a picture as a data URL, metadata stripped.
    pub image: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct InboundEvent {
    pub update_id: i64,
    pub kind: InboundKind,
    pub message_id: Option<i64>,
    pub chat_id: i64,
    pub chat_type: String,
    pub chat_title: String,
    pub from_id: i64,
    pub from_name: String,
    pub text: String,
    pub edited: bool,
    pub thread_id: Option<i64>,
    pub reply_to_mid: Option<i64>,
    pub reply_to_bot: bool,
    /// Present when forwarded from someone else (never triggers stop/approvals).
    pub forwarded_from: Option<String>,
    pub forwarded_kind: Option<String>,
    pub mentioned: bool,
    pub ts: Option<f64>,
    pub attachment: Option<Attachment>,
}

impl InboundEvent {
    pub fn is_forwarded(&self) -> bool {
        self.forwarded_from.is_some()
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Button {
    pub label: String,
    pub callback_data: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OutboundMessage {
    pub chat_id: i64,
    pub text: String,
    pub reply_to: Option<i64>,
    pub thread_id: Option<i64>,
    pub buttons: Vec<Button>,
}

impl OutboundMessage {
    pub fn plain(chat_id: i64, text: impl Into<String>, reply_to: Option<i64>) -> Self {
        Self {
            chat_id,
            text: text.into(),
            reply_to,
            thread_id: None,
            buttons: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SendReceipt {
    pub message_id: Option<i64>,
    pub ambiguous: bool,
    pub chunks_sent: usize,
    pub queued_tail: bool,
}

#[derive(Debug, Error)]
pub enum ChannelError {
    #[error("Telegram refused the bot token (HTTP {status}): check the token env")]
    Unauthorized { status: u16 },
    #[error("another process is polling this bot token (HTTP 409 Conflict)")]
    Conflict,
    #[error("transport error: {message}")]
    Transport { message: String, never_left: bool },
    #[error("API error (code={code:?}): {message}")]
    Api { code: Option<u16>, message: String },
    #[error("{0}")]
    Other(String),
}

#[derive(Debug, Clone, PartialEq)]
pub struct HistoryRow {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TaskRow {
    pub id: i64,
    pub origin_msg: Option<i64>,
    pub depth: i64,
    pub parent_id: Option<i64>,
    pub title: String,
    pub brief: String,
    pub status: String,
    pub files: String,
    pub result: Option<String>,
    pub result_kind: String,
    pub created: f64,
    pub finished: Option<f64>,
    pub delivered: bool,
    pub ack_sent: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TaskNote {
    pub id: i64,
    pub task_id: i64,
    pub text: String,
    pub ts: f64,
    pub consumed: bool,
    pub kind: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TaskEvent {
    pub id: i64,
    pub task_id: i64,
    pub ts: f64,
    pub kind: String,
    pub name: String,
    pub ok: bool,
    pub detail: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SentFileRow {
    pub id: i64,
    pub ts: f64,
    pub kind: String,
    pub name: String,
    pub path: String,
    pub mid: Option<String>,
    pub task_id: Option<i64>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DocumentChunk {
    pub id: i64,
    pub document: String,
    pub path: String,
    pub page: i64,
    pub idx: i64,
    pub text: String,
    pub ts: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DeliveryRow {
    pub id: i64,
    pub ts: f64,
    pub transport: String,
    pub kind: String,
    pub summary: String,
    pub state: String,
    pub attempts: i64,
    pub error: String,
    pub error_kind: String,
    pub wait_s: Option<f64>,
    pub last_try: Option<f64>,
    pub done_ts: Option<f64>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct MemoryRow {
    pub id: i64,
    pub kind: String,
    pub status: String,
    pub text: String,
    pub ts: f64,
    pub source: Option<String>,
    pub last_used: Option<f64>,
    pub pinned: bool,
    pub trust: Option<String>,
    pub source_message_id: Option<i64>,
    pub chat_id: Option<String>,
    pub words: Option<String>,
    pub superseded_by: Option<i64>,
    pub valid_to: Option<f64>,
    pub turn_seq: Option<i64>,
    pub standing: bool,
}

#[derive(Debug, Clone)]
pub struct MemoryWriteRequest {
    pub kind: String,
    pub text: String,
    pub status: String,
    pub source: Option<String>,
    pub trust: Option<String>,
    pub source_message_id: Option<i64>,
    pub ts: Option<f64>,
    pub chat_id: Option<String>,
    pub words: Option<String>,
    pub now: f64,
}

impl MemoryWriteRequest {
    pub fn owner_fact(text: impl Into<String>, now: f64) -> Self {
        Self {
            kind: "fact".to_string(),
            text: text.into(),
            status: "confirmed".to_string(),
            source: Some("chat".to_string()),
            trust: Some("owner".to_string()),
            source_message_id: None,
            ts: Some(now),
            chat_id: None,
            words: None,
            now,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MemoryWriteOutcome {
    Stored(i64),
    ConfirmedExisting(i64),
    Split(Vec<i64>),
    Deduplicated,
    RefusedInjection,
    RefusedQuestion,
    RefusedInstruction,
    RefusedTombstoned,
    RefusedLooseAgrees,
    DateConflict {
        old_id: i64,
        new_id: i64,
        old_text: String,
        new_text: String,
    },
}

impl MemoryWriteOutcome {
    pub fn stored_id(&self) -> Option<i64> {
        match self {
            MemoryWriteOutcome::Stored(id) | MemoryWriteOutcome::ConfirmedExisting(id) => Some(*id),
            MemoryWriteOutcome::Split(ids) => ids.first().copied(),
            MemoryWriteOutcome::DateConflict { new_id, .. } => Some(*new_id),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct DecisionRow {
    pub id: i64,
    pub decision: String,
    pub why: Option<String>,
    pub about: Option<String>,
    pub made_at: f64,
    pub source_message_id: Option<i64>,
    pub task_id: Option<i64>,
    pub superseded_by: Option<i64>,
    pub origin: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct AuditRow {
    pub id: i64,
    pub ts: f64,
    pub actor: String,
    pub action: String,
    pub detail: Option<String>,
    pub ok: bool,
}

#[derive(Debug, Clone)]
pub struct RecallOptions {
    pub limit: usize,
    pub now: f64,
    pub dated: bool,
    pub chat_id: Option<String>,
    pub merge: bool,
    pub respell: bool,
    pub respell_min_stem: usize,
}

impl RecallOptions {
    pub fn new(now: f64) -> Self {
        Self {
            limit: 8,
            now,
            dated: true,
            chat_id: None,
            merge: true,
            respell: true,
            respell_min_stem: 5,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct ScoredFact {
    pub id: i64,
    pub text: String,
    pub score: f64,
    pub rel: f64,
    pub lex: f64,
    pub sem: f64,
    pub rec: f64,
    pub tw: f64,
    pub standing: bool,
    pub pinned: bool,
    pub lane: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct RecallConflict {
    pub winner_id: i64,
    pub winner_text: String,
    pub loser_id: i64,
    pub loser_text: String,
    pub why: String,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct RecallExplain {
    pub query: String,
    pub words: Vec<String>,
    pub dropped: Vec<String>,
    pub respelled: std::collections::BTreeMap<String, Vec<String>>,
    pub scored: Vec<ScoredFact>,
    pub conflicts: Vec<RecallConflict>,
    pub total_matched: usize,
    pub nothing: bool,
    pub table_scan: bool,
    pub vague: bool,
    pub question: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct FactHistoryEntry {
    pub text: String,
    pub valid_to: Option<f64>,
    pub rule: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct FactHistoryChain {
    pub now_text: String,
    pub since_ts: f64,
    pub before: Vec<FactHistoryEntry>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SourceEntry {
    pub url: String,
    pub title: String,
    pub route: String,
}

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("this database is at schema version {found}, and this build knows {known}. Open it with the build that wrote it, or restore a backup; this build will not touch it.")]
    TooNew { found: i64, known: i64 },
    #[error("schema migration {version} ({name}) failed: {error}. The store is still at version {} and nothing in it was changed by that migration.", .version - 1)]
    MigrationFailed {
        version: i64,
        name: String,
        error: String,
    },
    #[error("this store is missing {missing}, which this build needs and could not add on open.")]
    SchemaIncomplete { missing: String },
    #[error("there is no down path to schema version {to}: only the last migration can be undone. Restore the database instead{}.", format_backup_hint(.backup))]
    NeedRestore { to: i64, backup: String },
    #[error("store lock busy: {0}")]
    Busy(String),
    #[error("sqlite error: {0}")]
    Sqlite(String),
    #[error("io error: {0}")]
    Io(String),
}

fn format_backup_hint(backup: &str) -> String {
    if backup.is_empty() {
        String::new()
    } else {
        format!(" (the newest pre-migration backup is {backup})")
    }
}

// ---- Phase 5: reminders, schedules, incidents, quiet queue, usage ----

#[derive(Debug, Clone, PartialEq)]
pub struct ReminderRow {
    pub id: i64,
    pub due: f64,
    pub msg_id: Option<i64>,
    pub text: String,
    pub fired: bool,
    pub attempts: i64,
    pub last_try: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ScheduleRow {
    pub id: i64,
    pub every_seconds: Option<i64>,
    pub next_due: f64,
    pub last_run_at: Option<f64>,
    pub last_status: Option<String>,
    pub delete_after_run: bool,
    pub cron: Option<String>,
    pub text: String,
    pub active: bool,
    pub creator: String,
    pub time_from: String,
    pub full_tools: bool,
    pub fires_today: i64,
    pub fires_day: String,
    pub fired_pending: bool,
    pub precheck: String,
    pub deliver: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ScheduleRunRow {
    pub id: i64,
    pub schedule_id: i64,
    pub ts: f64,
    pub status: String,
    pub ms: i64,
    pub note: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ScheduleIncidentRow {
    pub id: i64,
    pub schedule_id: i64,
    pub sig: String,
    pub state: String,
    pub failure_type: String,
    pub first_seen: f64,
    pub last_seen: f64,
    pub count: i64,
    pub acked: Option<f64>,
    pub closed: Option<f64>,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct HeldMessageRow {
    pub id: i64,
    pub ts: f64,
    pub text: String,
    pub reply_to: Option<i64>,
    pub kind: String,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct BudgetCap {
    pub usd: f64,
    pub tokens: u64,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct UsageDayTotal {
    pub calls: i64,
    pub prompt: i64,
    pub completion: i64,
    pub tokens: i64,
    pub cost: f64,
    pub unpriced: i64,
    pub estimated: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UsageProviderRow {
    pub provider: String,
    pub calls: i64,
    pub prompt: i64,
    pub completion: i64,
    pub tokens: i64,
    pub cost: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UsageDayRow {
    pub day: String,
    pub calls: i64,
    pub prompt: i64,
    pub completion: i64,
    pub tokens: i64,
    pub cost: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct KeyOutEvent {
    pub label: String,
    pub until: f64,
    pub reason: String,
    pub fallback: Option<String>,
}

// ---- Phase 6: page watches & photo cache ----

#[derive(Debug, Clone, PartialEq)]
pub struct WatchRow {
    pub id: i64,
    pub action: Option<String>,
    pub url: String,
    pub mode: String,
    pub pattern: Option<String>,
    pub state: Option<String>,
    pub failures: i64,
    pub every_seconds: i64,
    pub next_due: f64,
    pub active: bool,
    pub cooldown_seconds: i64,
    pub last_fired: f64,
    pub fire_each: bool,
    pub kind: String,
    pub topic: Option<String>,
    pub last_text: Option<String>,
    pub last_status: i64,
    pub ignore_text: Option<String>,
    pub focus_text: Option<String>,
    pub created: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct PhotoCacheRow {
    pub id: i64,
    pub path: String,
    pub conversation: String,
    pub message_id: Option<String>,
    pub bytes: i64,
    pub added: f64,
}

// ---- Phase 7: app outbox/history, goals, commitments, constraints, board ----

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GoalRow {
    pub id: i64,
    pub text: String,
    pub status: String,
    pub created: f64,
    pub updated: f64,
    pub steps_left: i64,
    pub secs_left: f64,
    pub task_id: Option<i64>,
    pub run_started: Option<f64>,
    pub note: Option<String>,
    pub full_tools: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CommitmentRow {
    pub id: i64,
    pub text: String,
    pub due: Option<f64>,
    pub source_message_id: Option<i64>,
    pub status: String,
    pub created_at: f64,
    pub origin: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConstraintRow {
    pub id: i64,
    pub text: String,
    pub origin: String,
    pub created_at: f64,
    pub active: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SummaryVersionRow {
    pub id: i64,
    pub session: String,
    pub text: String,
    pub upto: i64,
    pub ts: f64,
    pub kind: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AppEventRow {
    pub seq: i64,
    pub event_type: String,
    pub payload_json: String,
    pub ts: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AppHistoryRow {
    pub id: i64,
    pub role: String,
    pub msg_type: String,
    pub text: Option<String>,
    pub extra_json: Option<String>,
    pub ts: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BoardTaskRow {
    pub id: i64,
    pub title: String,
    pub status: String,
    pub created: f64,
    pub finished: Option<f64>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TodoRow {
    pub id: i64,
    pub text: String,
    pub done: bool,
    pub created: f64,
    pub task_id: Option<i64>,
    pub project_id: Option<i64>,
    pub priority: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProjectRow {
    pub id: i64,
    pub name: String,
    pub open: i64,
    pub tasks: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AccessRecord {
    pub task_id: i64,
    pub title: String,
    pub kind: String,
    pub label: String,
    pub why: String,
    pub done_so_far: String,
    pub unblock_hint: String,
    pub original_brief: String,
    pub created: f64,
    pub granted: bool,
}
