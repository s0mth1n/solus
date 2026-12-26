//! Core domain types, traits, config loading, runtime signals, stop detection,
//! literal redaction, and JSONL logging for Stick.

#![deny(unsafe_code)]

pub mod atomicwrite;
pub mod buildinfo;
pub mod clock;
pub mod config;
pub mod dates;
pub mod elide;
pub mod env;
pub mod images;
pub mod labels;
pub mod log;
pub mod redact;
pub mod signals;
pub mod stop;
pub mod threatscan;
pub mod traits;
pub mod types;
pub mod tz;
pub mod words;

pub use clock::{Clock, FakeClock, SystemClock};
pub use config::{Config, ConfigError, ProviderConfig};
pub use signals::{
    InterruptSignal, SoftInterruptMessage, SoftInterruptQueue, SoftInterruptSource,
};
pub use stop::{match_stop_intent, StopIntent};
pub use traits::{AppEventSink, Channel, Provider, Store, Tool};
pub use types::{
    AccessMode, AccessRecord, AppEventRow, AppHistoryRow, AuditRow, BoardTaskRow, BudgetCap,
    Button, ChannelError, ChatRequest, ChatResponse, CommitmentRow, ConstraintRow, DecisionRow,
    DeliveryRow, DocumentChunk, FactHistoryChain, FactHistoryEntry, GoalRow, HeldMessageRow,
    HistoryRow, InboundEvent, InboundKind, KeyOutEvent, MemoryRow, MemoryWriteOutcome,
    MemoryWriteRequest, Message, OutboundMessage, PhotoCacheRow, ProjectRow, ProviderError,
    RecallConflict, RecallExplain, RecallOptions, ReminderRow, Role, ScheduleIncidentRow,
    ScheduleRow, ScheduleRunRow, ScoredFact, SendReceipt, SentFileRow, SourceEntry, StoreError,
    SummaryVersionRow, TaskEvent, TaskNote, TaskRow, TodoRow, ToolCall, ToolContext, ToolError,
    ToolOutput, ToolSpec, Usage, UsageDayRow, UsageDayTotal, UsageProviderRow, WatchRow,
};
