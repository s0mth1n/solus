//! Core domain types, traits, config loading, runtime signals, stop detection,
//! literal redaction, and JSONL logging for Stick.

#![deny(unsafe_code)]

pub mod clock;
pub mod config;
pub mod dates;
pub mod env;
pub mod log;
pub mod redact;
pub mod signals;
pub mod stop;
pub mod threatscan;
pub mod traits;
pub mod types;
pub mod tz;

pub use clock::{Clock, FakeClock, SystemClock};
pub use config::{Config, ConfigError, ProviderConfig};
pub use signals::{
    InterruptSignal, SoftInterruptMessage, SoftInterruptQueue, SoftInterruptSource,
};
pub use stop::{match_stop_intent, StopIntent};
pub use traits::{Channel, Provider, Store, Tool};
pub use types::{
    AccessMode, AuditRow, BudgetCap, Button, ChatRequest, ChatResponse, ChannelError, DecisionRow,
    DeliveryRow, DocumentChunk, FactHistoryChain, FactHistoryEntry, HeldMessageRow, HistoryRow,
    InboundEvent, InboundKind, KeyOutEvent, MemoryRow, MemoryWriteOutcome, MemoryWriteRequest,
    Message, OutboundMessage, PhotoCacheRow, ProviderError, RecallConflict, RecallExplain,
    RecallOptions, ReminderRow, Role, ScheduleIncidentRow, ScheduleRow, ScheduleRunRow,
    ScoredFact, SendReceipt, SentFileRow, SourceEntry, StoreError, TaskEvent, TaskNote, TaskRow,
    ToolCall, ToolContext, ToolError, ToolOutput, ToolSpec, Usage, UsageDayRow, UsageDayTotal,
    UsageProviderRow, WatchRow,
};
