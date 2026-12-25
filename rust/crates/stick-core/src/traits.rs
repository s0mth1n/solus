//! Core object-safe traits that decouple the agent loop from transports,
//! model endpoints, tools, storage, and wall-clock time.

use crate::types::{
    AccessMode, ChannelError, ChatRequest, ChatResponse, DeliveryRow, HistoryRow, InboundEvent,
    OutboundMessage, ProviderError, SendReceipt, StoreError, TaskRow, ToolContext, ToolError,
    ToolOutput, ToolSpec,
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
}
