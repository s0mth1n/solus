//! Core domain types, traits, config loading, runtime signals, stop detection,
//! literal redaction, and JSONL logging for Stick.

#![deny(unsafe_code)]

pub mod clock;
pub mod config;
pub mod env;
pub mod log;
pub mod redact;
pub mod signals;
pub mod stop;
pub mod traits;
pub mod types;

pub use clock::{Clock, FakeClock, SystemClock};
pub use config::{Config, ConfigError, ProviderConfig};
pub use signals::{
    InterruptSignal, SoftInterruptMessage, SoftInterruptQueue, SoftInterruptSource,
};
pub use stop::{match_stop_intent, StopIntent};
pub use traits::{Channel, Provider, Store, Tool};
pub use types::{
    AccessMode, Button, ChatRequest, ChatResponse, ChannelError, DeliveryRow, DocumentChunk,
    HistoryRow, InboundEvent, InboundKind, Message, OutboundMessage, ProviderError,
    Role, SendReceipt, SentFileRow, StoreError, TaskEvent, TaskNote, TaskRow, ToolCall,
    ToolContext, ToolError, ToolOutput, ToolSpec, Usage,
};
