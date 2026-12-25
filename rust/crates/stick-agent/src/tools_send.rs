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
        let now = self.clock.now_unix();
        let sent = self
            .channel
            .send(&OutboundMessage::plain(chat, words, None))
            .await;
        let (status, error) = match &sent {
            Ok(r) if r.message_id.is_some() => ("sent", String::new()),
            Ok(_) => ("accepted", String::new()),
            Err(e) => ("failed", e.to_string()),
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
        Ok(match status {
            "sent" => ToolOutput::ok(format!("Sent to {name} on Telegram.")),
            "accepted" => ToolOutput::ok(format!(
                "Telegram accepted the message for {name}, but I cannot confirm it arrived."
            )),
            _ => ToolOutput::err(format!("Not sent to {name}: {error}")),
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
