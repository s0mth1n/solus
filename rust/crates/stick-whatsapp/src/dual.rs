//! Combined Telegram + WhatsApp channel router mirroring Python `ChannelTG`.
//!
//! One conversation, two doors: a turn is answered on the door it came in
//! through, background messages go to `last_channel` (Telegram stays the
//! default when both are on), and `wa:` file/callback ids route to WhatsApp.

use crate::WhatsAppClient;
use async_trait::async_trait;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use stick_core::{
    Channel, ChannelError, InboundEvent, OutboundMessage, SendReceipt, Store,
};
use tokio::task::JoinHandle;

type PollResult = Result<Vec<InboundEvent>, ChannelError>;

pub struct DualChannel {
    tg: Arc<dyn Channel>,
    wa: Arc<WhatsAppClient>,
    store: Arc<dyn Store>,
    // Keep any in-flight Telegram long-poll alive when a WhatsApp webhook
    // arrives first so Telegram is never cancelled mid-request.
    tg_inflight: tokio::sync::Mutex<Option<JoinHandle<PollResult>>>,
}

impl DualChannel {
    pub fn new(tg: Arc<dyn Channel>, wa: Arc<WhatsAppClient>, store: Arc<dyn Store>) -> Self {
        Self {
            tg,
            wa,
            store,
            tg_inflight: tokio::sync::Mutex::new(None),
        }
    }

    pub fn last_channel(&self) -> String {
        match self.store.kv_get("last_channel").ok().flatten().as_deref() {
            Some("whatsapp") => "whatsapp".to_string(),
            _ => "telegram".to_string(),
        }
    }

    fn route_whatsapp(&self, chat_id: i64) -> bool {
        if chat_id == 0 {
            return self.last_channel() == "whatsapp";
        }
        let in_wa = self.wa.owns_chat_id(chat_id);
        let in_tg = self.tg.allowed_users().contains(&chat_id);
        match (in_wa, in_tg) {
            (true, false) => true,
            (false, true) => false,
            _ => self.last_channel() == "whatsapp",
        }
    }
}

#[async_trait]
impl Channel for DualChannel {
    async fn setup(&self) -> Result<(), ChannelError> {
        let _ = self.wa.start_guarded().await;
        self.tg.setup().await
    }

    async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> {
        let mut slot = self.tg_inflight.lock().await;
        if slot.is_none() {
            let tg = Arc::clone(&self.tg);
            *slot = Some(tokio::spawn(async move { tg.poll().await }));
        }
        if self.wa.is_stopping() {
            let handle = slot.take().unwrap();
            return match handle.await {
                Ok(Ok(events)) => {
                    if !events.is_empty() {
                        let _ = self.store.kv_set("last_channel", "telegram");
                    }
                    Ok(events)
                }
                Ok(Err(e)) => Err(e),
                Err(e) => Err(ChannelError::Other(e.to_string())),
            };
        }
        let handle = slot.as_mut().unwrap();
        tokio::select! {
            res = handle => {
                *slot = None;
                match res {
                    Ok(Ok(events)) => {
                        if !events.is_empty() {
                            let _ = self.store.kv_set("last_channel", "telegram");
                        }
                        Ok(events)
                    }
                    Ok(Err(e)) => Err(e),
                    Err(e) => Err(ChannelError::Other(e.to_string())),
                }
            }
            events = self.wa.poll_inbound() => {
                if !events.is_empty() {
                    let _ = self.store.kv_set("last_channel", "whatsapp");
                }
                Ok(events)
            }
        }
    }

    async fn send(&self, msg: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
        if self.route_whatsapp(msg.chat_id) {
            self.wa.send(msg).await
        } else {
            self.tg.send(msg).await
        }
    }

    async fn react(&self, chat_id: i64, message_id: i64, emoji: &str) -> Result<bool, ChannelError> {
        if self.wa.has_message_id(message_id) || self.route_whatsapp(chat_id) {
            self.wa.react(chat_id, message_id, emoji).await
        } else {
            self.tg.react(chat_id, message_id, emoji).await
        }
    }

    async fn answer_callback(&self, callback_id: &str, text: &str) -> Result<(), ChannelError> {
        if callback_id.starts_with("wa:") {
            self.wa.answer_callback(callback_id, text).await
        } else {
            self.tg.answer_callback(callback_id, text).await
        }
    }

    async fn edit_message(
        &self,
        chat_id: i64,
        message_id: i64,
        text: &str,
        verbatim: bool,
    ) -> Result<bool, ChannelError> {
        if self.route_whatsapp(chat_id) {
            self.wa.edit_message(chat_id, message_id, text, verbatim).await
        } else {
            self.tg.edit_message(chat_id, message_id, text, verbatim).await
        }
    }

    async fn fetch_file(&self, file_id: &str, max_bytes: usize) -> Result<Vec<u8>, ChannelError> {
        if file_id.starts_with("wa:") {
            self.wa.fetch_file(file_id, max_bytes).await
        } else {
            self.tg.fetch_file(file_id, max_bytes).await
        }
    }

    async fn send_album(
        &self,
        chat_id: i64,
        paths: &[PathBuf],
        reply_to: Option<i64>,
        thread_id: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        if self.route_whatsapp(chat_id) {
            self.wa.send_album(chat_id, paths, reply_to, thread_id).await
        } else {
            self.tg.send_album(chat_id, paths, reply_to, thread_id).await
        }
    }

    async fn send_file(
        &self,
        chat_id: i64,
        path: &Path,
        reply_to: Option<i64>,
        thread_id: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        if self.route_whatsapp(chat_id) {
            self.wa.send_file(chat_id, path, reply_to, thread_id).await
        } else {
            self.tg.send_file(chat_id, path, reply_to, thread_id).await
        }
    }

    async fn typing(&self, chat_id: i64, thread_id: Option<i64>) {
        if !self.route_whatsapp(chat_id) {
            self.tg.typing(chat_id, thread_id).await;
        }
    }

    fn commit_offset(&self) {
        self.tg.commit_offset();
        self.wa.commit_offset();
    }

    fn rollback_offset(&self) {
        self.tg.rollback_offset();
        self.wa.rollback_offset();
    }

    fn allowed_users(&self) -> Vec<i64> {
        let mut out = self.tg.allowed_users();
        for id in self.wa.allowed_users() {
            if !out.contains(&id) {
                out.push(id);
            }
        }
        out
    }

    fn owner_id(&self) -> Option<i64> {
        if self.last_channel() == "whatsapp" {
            self.wa.owner_id().or_else(|| self.tg.owner_id())
        } else {
            self.tg.owner_id().or_else(|| self.wa.owner_id())
        }
    }
}
