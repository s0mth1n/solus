//! Vertical-slice Stick agent loop: strict allowlist check, deterministic
//! pre-model stop/pause interception, plain-word `/help` and slash stripping,
//! single-chat history persistence, whole-message reply delivery, and offset
//! commit only after handling completes.

#![deny(unsafe_code)]

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;
use stick_core::clock::Clock;
use stick_core::stop::{match_stop_intent, plain_from_slash, StopIntent};
use stick_core::{
    Channel, ChannelError, ChatRequest, InboundEvent, InboundKind, InterruptSignal, Message,
    OutboundMessage, Provider, ProviderError, SoftInterruptQueue, Store,
};

pub const CHAT_SESSION: &str = "chat";
const SYSTEM_PROMPT: &str = "You are Stick, a concise personal assistant living on your owner's small VPS. Answer directly in plain words.";
const HELP_REPLY: &str = "Just tell me what you need in plain words. You can ask questions, check in on things, or say stop or pause everything to halt running work.";

pub struct Agent {
    history_limit: usize,
    store: Arc<dyn Store>,
    provider: Arc<dyn Provider>,
    channel: Arc<dyn Channel>,
    clock: Arc<dyn Clock>,
    interrupt: InterruptSignal,
    stop_gen: Arc<AtomicU64>,
    #[allow(dead_code)] // Used by Phase 1 mid-turn steering (points B/C/D).
    soft_queue: SoftInterruptQueue,
}

impl Agent {
    pub fn new(
        history_limit: usize,
        store: Arc<dyn Store>,
        provider: Arc<dyn Provider>,
        channel: Arc<dyn Channel>,
        clock: Arc<dyn Clock>,
        interrupt: InterruptSignal,
        soft_queue: SoftInterruptQueue,
    ) -> Self {
        Self {
            history_limit: history_limit.max(1),
            store,
            provider,
            channel,
            clock,
            interrupt,
            stop_gen: Arc::new(AtomicU64::new(0)),
            soft_queue,
        }
    }

    pub fn stop_generation(&self) -> u64 {
        self.stop_gen.load(Ordering::SeqCst)
    }

    pub fn interrupt_signal(&self) -> InterruptSignal {
        self.interrupt.clone()
    }

    /// Handle one batch of inbound events and commit the channel offset only
    /// once every event in the batch has been processed.
    pub async fn process_batch(&self, events: Vec<InboundEvent>) {
        let allowed = self.channel.allowed_users();
        for ev in events {
            if !allowed.is_empty() && !allowed.contains(&ev.from_id) {
                continue;
            }
            if let InboundKind::Message = ev.kind {
                self.handle_message(&ev).await;
            }
        }
        self.channel.commit_offset();
    }

    /// Run long-poll loop until `shutdown` fires or the channel hits a fatal
    /// auth/conflict error.
    pub async fn run_until(&self, shutdown: InterruptSignal) -> Result<(), ChannelError> {
        let mut backoff_secs = 2u64;
        loop {
            if shutdown.is_set() {
                return Ok(());
            }
            let poll_res = tokio::select! {
                _ = shutdown.notified() => return Ok(()),
                res = self.channel.poll() => res,
            };
            match poll_res {
                Ok(events) => {
                    backoff_secs = 2;
                    if !events.is_empty() {
                        self.process_batch(events).await;
                    }
                }
                Err(e @ ChannelError::Unauthorized { .. }) | Err(e @ ChannelError::Conflict) => {
                    return Err(e);
                }
                Err(_) => {
                    self.clock.sleep(Duration::from_secs(backoff_secs)).await;
                    backoff_secs = (backoff_secs * 2).min(60);
                }
            }
        }
    }

    async fn handle_message(&self, ev: &InboundEvent) {
        let raw_text = ev.text.trim();
        if raw_text.is_empty() {
            return;
        }
        let now = self.clock.now_unix();
        let chat_key = format!("tg:{}", ev.chat_id);

        // 1. Deterministic stop/pause interception BEFORE any model call.
        if let Some(intent) = match_stop_intent(raw_text, ev.is_forwarded()) {
            self.stop_gen.fetch_add(1, Ordering::SeqCst);
            self.interrupt.fire();
            let cancelled = self.store.cancel_running_tasks(now).unwrap_or_default();
            let reply = match (intent, cancelled.len()) {
                (StopIntent::Stop, 0) => "Nothing is running.".to_string(),
                (StopIntent::Stop, 1) => {
                    format!("Stopped 1 running task: {}.", cancelled[0].title)
                }
                (StopIntent::Stop, n) => format!("Stopped {n} running tasks."),
                (StopIntent::Pause, 0) => "Nothing is running to pause.".to_string(),
                (StopIntent::Pause, 1) => {
                    format!("Paused 1 running task: {}.", cancelled[0].title)
                }
                (StopIntent::Pause, n) => format!("Paused {n} running tasks."),
            };
            let _ = self
                .store
                .add_message(CHAT_SESSION, "user", raw_text, ev.message_id, now);
            let mut out = OutboundMessage::plain(ev.chat_id, &reply, ev.message_id);
            out.thread_id = ev.thread_id;
            if let Ok(receipt) = self.channel.send(&out).await {
                if receipt.message_id.is_some() {
                    let _ = self.store.add_message(
                        CHAT_SESSION,
                        "assistant",
                        &reply,
                        None,
                        self.clock.now_unix(),
                    );
                }
            }
            return;
        }

        // 2. Telegram /help answers in plain words and lists no commands.
        let first_word = raw_text
            .split_whitespace()
            .next()
            .unwrap_or("")
            .to_ascii_lowercase();
        if first_word == "/help" {
            let mut out = OutboundMessage::plain(ev.chat_id, HELP_REPLY, ev.message_id);
            out.thread_id = ev.thread_id;
            let _ = self.channel.send(&out).await;
            return;
        }

        // 3. No commands: /start keeps its slash, every other slash word is stripped.
        let plain_text = plain_from_slash(raw_text);
        let turn_id = self
            .store
            .turn_start(ev.message_id, &chat_key, plain_text, now)
            .ok();
        let _ = self
            .store
            .add_message(CHAT_SESSION, "user", plain_text, ev.message_id, now);

        let mut messages = vec![Message::system(SYSTEM_PROMPT)];
        if let Ok(hist) = self.store.history(CHAT_SESSION, self.history_limit) {
            for row in hist {
                match row.role.as_str() {
                    "assistant" => messages.push(Message::assistant(row.content)),
                    _ => messages.push(Message::user(row.content)),
                }
            }
        } else {
            messages.push(Message::user(plain_text));
        }

        let req = ChatRequest {
            messages,
            ..Default::default()
        };

        let (reply, stage) = match self.provider.chat(&req).await {
            Ok(resp) => (resp.content, "answered"),
            Err(err) => (user_facing_error(&err), "interrupted"),
        };

        let mut out = OutboundMessage::plain(ev.chat_id, &reply, ev.message_id);
        out.thread_id = ev.thread_id;
        let sent_ok = match self.channel.send(&out).await {
            Ok(receipt) => receipt.message_id.is_some(),
            Err(_) => false,
        };
        if sent_ok && stage == "answered" {
            let _ = self.store.add_message(
                CHAT_SESSION,
                "assistant",
                &reply,
                None,
                self.clock.now_unix(),
            );
        }
        if let Some(tid) = turn_id {
            let _ = self
                .store
                .turn_finish(tid, if sent_ok { stage } else { "interrupted" });
        }
    }
}

fn user_facing_error(err: &ProviderError) -> String {
    match err {
        ProviderError::AllDown {
            permanent: true,
            reason,
            ..
        } => {
            if reason.is_empty() {
                "The model rejected that request.".to_string()
            } else {
                format!("The model rejected that request: {reason}")
            }
        }
        ProviderError::AllDown { kind, .. } if kind == "empty" => {
            "The model answered nothing.".to_string()
        }
        ProviderError::AllDown {
            retry_after_secs, ..
        } => format!(
            "All configured models are unavailable right now. Try again in about {:.0} seconds.",
            retry_after_secs.max(5.0)
        ),
        other => format!("Could not reach the model: {other}"),
    }
}
