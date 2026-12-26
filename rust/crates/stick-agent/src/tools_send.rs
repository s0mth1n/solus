//! `send_person` (his words to someone else, after his tap) and `memory_file`
//! (one line of USER.md, MEMORY.md, PEOPLE.md or PROJECTS.md).

use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{
    AccessMode, Channel, Clock, OutboundMessage, Store, Tool, ToolContext, ToolError, ToolOutput,
    ToolSpec,
};
use stick_knowledge::{memfiles, people};

use crate::tools::ApprovalBroker;
use crate::tools_approval::{is_worker_ctx, looks_secret, ApprovalNonces};
use crate::{AgentShared, WeakAgentOps};

/// The whole message has to fit on the card he taps.
const MAX_WORDS: usize = 1500;

fn arg<'a>(args: &'a Value, key: &str) -> &'a str {
    args.get(key).and_then(Value::as_str).unwrap_or("").trim()
}

fn telegram_says(err: &str) -> &'static str {
    let low = err.to_ascii_lowercase();
    if low.contains("chat not found") {
        "Telegram does not know that chat, so the id on their record is wrong or the chat is gone"
    } else if low.contains("blocked") {
        "they have blocked the bot, so nothing reaches them on Telegram until they unblock it"
    } else if low.contains("can't initiate") || low.contains("cant initiate") {
        "they have never started a chat with the bot, so it cannot write to them first"
    } else if low.contains("deactivated") {
        "that Telegram account is deactivated"
    } else if low.contains("not enough rights") || low.contains("chat_write_forbidden") {
        "the bot is not allowed to post in that chat"
    } else if low.contains("nothing to send") {
        "there were no words to send"
    } else if low.contains("429") || low.contains("too many requests") || low.contains("flood") {
        "Telegram is rate-limiting sends right now"
    } else if low.contains("connection reset") || low.contains("broken pipe") || low.contains("disconnected") {
        "the connection to Telegram dropped while it was being sent"
    } else if low.contains("timed out") || low.contains("timeout") {
        "Telegram did not answer in time"
    } else if low.contains("403") {
        "Telegram refused that chat"
    } else {
        "Telegram did not confirm it, for a reason this box does not recognise"
    }
}

fn may_have_landed_err(err: &stick_core::ChannelError) -> bool {
    !matches!(
        err,
        stick_core::ChannelError::Transport { never_left: true, .. }
            | stick_core::ChannelError::Api { code: Some(400 | 403 | 404 | 429), .. }
    )
}

pub(crate) struct SendPersonTool {
    store: Arc<dyn Store>,
    channel: Arc<dyn Channel>,
    clock: Arc<dyn Clock>,
    broker: Arc<dyn ApprovalBroker>,
    nonces: ApprovalNonces,
}

#[async_trait]
impl Tool for SendPersonTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "send_person".to_string(),
            description: "Send his words to another person. The exact words go on a card with the recipient named, and nothing leaves without his tap. Draft from what he said; if you had to add anything, put it in 'added' verbatim and the card says so. Only for other people: telling him something is a reply.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "words": {"type": "string", "description": "the exact words to send"},
                    "added": {"type": "string", "description": "anything you added to his words, verbatim"}
                },
                "required": ["name", "words"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "refused: sending to another person is his call and his tap. Put the words in your report and he sends them from the chat.",
            ));
        }
        if ctx.chat_id < 0 {
            return Ok(ToolOutput::err(
                "refused: nothing is sent out of a group on its own. Ask him in his own chat.",
            ));
        }
        let approved = self.nonces.consume_if_valid("send_person", &args);
        let args = ApprovalNonces::strip_nonce(&args).1;
        let (name, words, added) = (arg(&args, "name"), arg(&args, "words"), arg(&args, "added"));
        if name.is_empty() || words.is_empty() {
            return Err(ToolError::InvalidArgs("name and words are required".to_string()));
        }
        if words.chars().count() > MAX_WORDS {
            return Ok(ToolOutput::err(
                "error: that is too long to approve on one card. Nothing was sent. Cut it down, or put it in a file for him to send.",
            ));
        }
        let found = people::matches(self.store.as_ref(), name);
        let (id, name, chat) = match found.as_slice() {
            [one] => one.clone(),
            [] => {
                return Ok(ToolOutput::err(format!(
                    "error: I have no record of anyone called {name}, so nothing was sent. Ask him who they are."
                )))
            }
            many => {
                let names: Vec<&str> = many.iter().map(|p| p.1.as_str()).collect();
                return Ok(ToolOutput::err(format!(
                    "error: which one: {}? Nothing was sent. Ask him for the full name.",
                    names.join(", ")
                )));
            }
        };
        let Some(chat) = chat else {
            return Ok(ToolOutput::err(format!(
                "error: I have no way to reach {name}: there is no Telegram chat on their record, so they have not started the bot. Nothing was sent and no card was shown."
            )));
        };
        if chat == ctx.chat_id || self.channel.owner_id() == Some(chat) {
            return Ok(ToolOutput::ok(format!(
                "That is him, so nothing needs sending: say it here instead: {words}"
            )));
        }
        if approved.is_none() {
            let mut head = format!("Send this to {name} on Telegram?");
            if !added.is_empty() {
                head.push_str(&format!(" I added: {added}"));
            }
            head.push_str(&format!("\n\n{words}"));
            return self
                .nonces
                .ask_card(
                    Some(self.broker.as_ref()),
                    ctx,
                    "send_person",
                    args.clone(),
                    head,
                    String::new(),
                )
                .await;
        }
        // He tapped: what leaves is what the card showed.
        // Note: "sent" means the transport accepted it, never a read receipt (#126).
        let now = self.clock.now_unix();
        let sent = self
            .channel
            .send(&OutboundMessage::plain(chat, words, None))
            .await;
        let (status, error, in_doubt, plain_why) = match &sent {
            Ok(r) if r.ambiguous || r.queued_tail => (
                "accepted",
                if r.queued_tail {
                    "partial send; tail queued".to_string()
                } else {
                    "delivery ambiguous".to_string()
                },
                true,
                "Telegram stopped part way or did not confirm the message",
            ),
            Ok(r) if r.message_id.is_some() => ("sent", String::new(), false, ""),
            Ok(_) => ("accepted", String::new(), false, ""),
            Err(e) => {
                let raw = e.to_string();
                (
                    "failed",
                    raw.clone(),
                    may_have_landed_err(e),
                    telegram_says(&raw),
                )
            }
        };
        let _ = people::ledger_add(
            self.store.as_ref(),
            id,
            &name,
            &chat.to_string(),
            words,
            added,
            status,
            &error,
            now,
        );
        if status == "sent" {
            let detail = match ctx.origin_msg {
                Some(mid) => format!("msg={mid} channel=telegram"),
                None => "channel=telegram".to_string(),
            };
            let _ = self.store.audit_add("front", "send_confirmed", Some(&detail), true, now);
        }
        Ok(match status {
            "sent" => ToolOutput::ok(format!("Sent to {name} on Telegram.")),
            _ if in_doubt => ToolOutput::err(format!(
                "error: could not confirm send to {name} on Telegram: {plain_why}. Part or all of it may already be there, so do not send it again until he has heard this and asked for it."
            )),
            "accepted" => ToolOutput::ok(format!(
                "Telegram accepted the message for {name}, but I cannot confirm it arrived."
            )),
            _ => ToolOutput::err(format!(
                "error: could not send to {name} on Telegram: {plain_why}. Nothing was sent. Tell him, and say retry if he wants it tried again."
            )),
        })
    }
}

pub(crate) struct MemoryFileTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

#[async_trait]
impl Tool for MemoryFileTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "memory_file".to_string(),
            description: "Edit one line of USER.md (who the owner is), MEMORY.md (durable notes, lessons), PEOPLE.md or PROJECTS.md; he reads and edits them too. op add: text. op replace: find (part of the old line) and text. op remove: find. Never secrets. SOUL.md is his.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "file": {"type": "string", "enum": ["user", "memory", "people", "projects", "soul"]},
                    "op": {"type": "string", "enum": ["add", "replace", "remove"]},
                    "text": {"type": "string"},
                    "find": {"type": "string"}
                },
                "required": ["file", "op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err("denied: only the owner's chat edits the memory files"));
        }
        let (file, op, text) = (arg(&args, "file"), arg(&args, "op"), arg(&args, "text"));
        if looks_secret(text) {
            return Ok(ToolOutput::err("refused: that looks like a password or a key, and these files are plain text"));
        }
        Ok(
            match memfiles::agent_edit(
                &ctx.data_dir,
                self.store.as_ref(),
                file,
                op,
                text,
                arg(&args, "find"),
            ) {
                Ok(done) => {
                    let _ = self.store.audit_add(
                        "model",
                        "memory_file",
                        Some(&format!("{file} {op}")),
                        true,
                        self.clock.now_unix(),
                    );
                    ToolOutput::ok(done)
                }
                Err(e) => ToolOutput::err(format!("refused: {}", e.0)),
            },
        )
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let mut front = shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    front.register(Arc::new(SendPersonTool {
        store: Arc::clone(&shared.store),
        channel: Arc::clone(&shared.channel),
        clock: Arc::clone(&shared.clock),
        broker: Arc::new(WeakAgentOps(Arc::downgrade(shared))),
        nonces: ApprovalNonces::new(),
    }));
    front.register(Arc::new(MemoryFileTool {
        store: Arc::clone(&shared.store),
        clock: Arc::clone(&shared.clock),
    }));
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_core::ChannelError;

    #[test]
    fn telegram_errors_are_plain_and_doubt_is_accurate() {
        assert!(telegram_says("Forbidden: bot was blocked by the user").contains("blocked the bot"));
        assert!(telegram_says("Bad Request: chat not found").contains("does not know that chat"));
        assert!(!may_have_landed_err(&ChannelError::Api {
            code: Some(403),
            message: "blocked".to_string(),
        }));
        assert!(!may_have_landed_err(&ChannelError::Transport {
            never_left: true,
            message: "dns".to_string(),
        }));
        assert!(may_have_landed_err(&ChannelError::Transport {
            never_left: false,
            message: "timeout".to_string(),
        }));
    }
}
