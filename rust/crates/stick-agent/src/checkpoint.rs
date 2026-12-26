//! Structured continuity checkpoint for background workers and keep-going loops
//! (mirrors `backend/stick/checkpoint.py`, VISION V63).
//!
//! Adapted from tinyfatco/troublemaker (MIT) `src/handoff-compaction.ts`:
//! explicit version, strict bounds on every field, and rejection of half-formed
//! or legacy bare-list checkpoints. Adds `inflight` outbound call tracking so a
//! resumed worker never silently replays `mail_send` / `send_person` / etc.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use stick_core::{Message, Role};

pub const VERSION: i64 = 1;
pub const MAX_MESSAGES: usize = 4000;
pub const MAX_TOOL_CALLS: usize = 64;
pub const MAX_CONTENT: usize = 4000;
pub const MAX_ID: usize = 128;
pub const MAX_NAME: usize = 64;

pub const OUTBOUND_TOOLS: &[&str] = &[
    "mail_send",
    "send_person",
    "speak",
    "schedule_task",
    "set_reminder",
    "manage_schedule",
];

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Checkpoint {
    pub version: i64,
    pub task_id: i64,
    pub step: i64,
    pub written_at: f64,
    pub inflight: Vec<String>,
    pub messages: Vec<Value>,
}

/// Outbound tool calls present in `msgs` that have no matching tool result yet.
/// Computed before any sanitizing because sanitizers drop unanswered calls.
pub fn inflight_of(msgs: &[Value]) -> Vec<String> {
    let mut answered: HashSet<String> = HashSet::new();
    for m in msgs {
        if m.get("role").and_then(Value::as_str) == Some("tool") {
            if let Some(id) = m.get("tool_call_id").and_then(Value::as_str) {
                answered.insert(id.to_string());
            }
        }
    }
    let mut out: HashSet<String> = HashSet::new();
    for m in msgs {
        if m.get("role").and_then(Value::as_str) != Some("assistant") {
            continue;
        }
        let Some(calls) = m.get("tool_calls").and_then(Value::as_array) else {
            continue;
        };
        for c in calls {
            let id = c.get("id").and_then(Value::as_str).unwrap_or("");
            let name = c
                .get("function")
                .and_then(|f| f.get("name"))
                .and_then(Value::as_str)
                .unwrap_or("");
            if !answered.contains(id) && OUTBOUND_TOOLS.contains(&name) {
                out.insert(name.to_string());
            }
        }
    }
    let mut sorted: Vec<String> = out.into_iter().collect();
    sorted.sort();
    sorted
}

pub fn build(task_id: i64, msgs: &[Message], step: usize, written_at: f64) -> Checkpoint {
    let mut slim = Vec::with_capacity(msgs.len());
    for m in msgs {
        let content: String = m.content.chars().take(MAX_CONTENT).collect();
        let role = match m.role {
            Role::System => "system",
            Role::User => "user",
            Role::Assistant => "assistant",
            Role::Tool => "tool",
        };
        let mut obj = serde_json::Map::new();
        obj.insert("role".to_string(), json!(role));
        obj.insert("content".to_string(), json!(content));
        if let Some(ref tid) = m.tool_call_id {
            obj.insert("tool_call_id".to_string(), json!(tid));
        }
        if !m.tool_calls.is_empty() {
            let calls: Vec<Value> = m
                .tool_calls
                .iter()
                .map(|tc| {
                    json!({
                        "id": tc.id,
                        "type": tc.kind,
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        }
                    })
                })
                .collect();
            obj.insert("tool_calls".to_string(), Value::Array(calls));
        }
        slim.push(Value::Object(obj));
    }
    let inflight = inflight_of(&slim);
    Checkpoint {
        version: VERSION,
        task_id,
        step: step as i64,
        written_at,
        inflight,
        messages: slim,
    }
}

/// What the job had already done, short enough to hand back to it.
pub fn done_so_far(ckpt: &Checkpoint) -> String {
    let clip = |text: &str, n: usize| text.chars().take(n).collect::<String>();
    let mut lines = Vec::new();
    for m in &ckpt.messages {
        match m.get("role").and_then(Value::as_str) {
            Some("assistant") => {
                for call in m.get("tool_calls").and_then(Value::as_array).into_iter().flatten() {
                    let f = &call["function"];
                    lines.push(format!(
                        "- {} {}",
                        f["name"].as_str().unwrap_or(""),
                        clip(f["arguments"].as_str().unwrap_or(""), 160)
                    ));
                }
            }
            Some("tool") => {
                lines.push(format!("  gave: {}", clip(m["content"].as_str().unwrap_or(""), 240)));
            }
            _ => {}
        }
    }
    let from = lines.len().saturating_sub(30);
    lines[from..].join("\n")
}

pub fn save(store: &dyn stick_core::Store, ckpt: &Checkpoint) -> Result<(), String> {
    let raw = serde_json::to_string(ckpt).map_err(|e| e.to_string())?;
    store
        .kv_set(&format!("task_ckpt_{}", ckpt.task_id), &raw)
        .map_err(|e| e.to_string())
}

pub fn load_checked(store: &dyn stick_core::Store, task_id: i64) -> Result<Checkpoint, String> {
    let raw = store
        .kv_get(&format!("task_ckpt_{task_id}"))
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "no saved checkpoint for this task".to_string())?;
    check_str(&raw, task_id)
}

pub fn check_str(raw: &str, task_id: i64) -> Result<Checkpoint, String> {
    let value: Value =
        serde_json::from_str(raw).map_err(|_| "the saved state is not JSON".to_string())?;
    let Some(obj) = value.as_object() else {
        return Err(
            "the saved state has no version and no fields, so nothing in it can be checked"
                .to_string(),
        );
    };
    let ver = obj
        .get("version")
        .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
        .ok_or_else(|| "the saved state is missing a valid version".to_string())?;
    if ver != VERSION {
        return Err(format!(
            "the saved state is version {ver}; this build writes {VERSION}"
        ));
    }
    let tid = obj
        .get("task_id")
        .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
        .ok_or_else(|| "the saved state does not say which task it belongs to".to_string())?;
    if tid != task_id {
        return Err(format!(
            "the saved state belongs to task {tid}, not {task_id}"
        ));
    }
    let step = obj
        .get("step")
        .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
        .filter(|&s| s >= 0)
        .ok_or_else(|| "the saved state does not say what step it reached".to_string())?;
    let written_at = obj
        .get("written_at")
        .and_then(|v| if v.is_boolean() { None } else { v.as_f64() })
        .filter(|t| t.is_finite())
        .ok_or_else(|| "the saved state does not say when it was written".to_string())?;
    let msgs = obj
        .get("messages")
        .and_then(Value::as_array)
        .filter(|a| !a.is_empty())
        .ok_or_else(|| "the saved state holds no messages".to_string())?;
    if msgs.len() > MAX_MESSAGES {
        return Err(format!(
            "the saved state holds {} messages, over the {MAX_MESSAGES} this build writes",
            msgs.len()
        ));
    }
    let mut call_ids: HashSet<String> = HashSet::new();
    for (i, m) in msgs.iter().enumerate() {
        let Some(mobj) = m.as_object() else {
            return Err(format!("message {i} is not a message"));
        };
        let role = mobj.get("role").and_then(Value::as_str).unwrap_or("");
        if !matches!(role, "system" | "user" | "assistant" | "tool") {
            return Err(format!("message {i} has role {role:?}"));
        }
        if let Some(c) = mobj.get("content") {
            match c {
                Value::Null => {}
                Value::String(s) if s.chars().count() <= MAX_CONTENT => {}
                _ => {
                    return Err(format!(
                        "message {i} carries a body this build cannot check"
                    ));
                }
            }
        }
        if let Some(tcs) = mobj.get("tool_calls") {
            if !tcs.is_null() {
                let Some(arr) = tcs.as_array() else {
                    return Err(format!("message {i} carries invalid tool calls"));
                };
                if arr.len() > MAX_TOOL_CALLS {
                    return Err(format!(
                        "message {i} carries more tool calls than this build writes"
                    ));
                }
                for c in arr {
                    let Some(cobj) = c.as_object() else {
                        return Err(format!("message {i} has a malformed tool call"));
                    };
                    let id = cobj
                        .get("id")
                        .and_then(Value::as_str)
                        .filter(|s| s.len() <= MAX_ID)
                        .ok_or_else(|| format!("message {i} has a tool call with no id"))?;
                    let fn_obj = cobj
                        .get("function")
                        .and_then(Value::as_object)
                        .ok_or_else(|| format!("message {i} has a tool call with no function"))?;
                    let name = fn_obj
                        .get("name")
                        .and_then(Value::as_str)
                        .filter(|s| s.len() <= MAX_NAME)
                        .ok_or_else(|| format!("message {i} has a tool call with no name"))?;
                    let _ = name;
                    if !fn_obj.get("arguments").map(Value::is_string).unwrap_or(false) {
                        return Err(format!(
                            "message {i}'s call {id} carries arguments that are not text"
                        ));
                    }
                    call_ids.insert(id.to_string());
                }
            }
        }
    }
    for (i, m) in msgs.iter().enumerate() {
        if m.get("role").and_then(Value::as_str) != Some("tool") {
            continue;
        }
        let tcid = m
            .get("tool_call_id")
            .and_then(Value::as_str)
            .filter(|s| s.len() <= MAX_ID)
            .ok_or_else(|| format!("message {i} is a tool result with no call id"))?;
        if !call_ids.contains(tcid) {
            return Err(format!(
                "a tool result answers call {tcid}, which is not in the tree"
            ));
        }
    }
    let declared_arr = obj
        .get("inflight")
        .and_then(Value::as_array)
        .ok_or_else(|| {
            "the saved state does not list the calls that were in flight".to_string()
        })?;
    let mut declared_set: HashSet<String> = HashSet::new();
    for v in declared_arr {
        let s = v
            .as_str()
            .filter(|s| s.len() <= MAX_NAME)
            .ok_or_else(|| "the saved state has an invalid inflight entry".to_string())?;
        declared_set.insert(s.to_string());
    }
    let mut declared: Vec<String> = declared_set.into_iter().collect();
    declared.sort();
    let actual = inflight_of(msgs);
    if declared != actual {
        let d_s = if declared.is_empty() {
            "none".to_string()
        } else {
            declared.join(", ")
        };
        let a_s = if actual.is_empty() {
            "none".to_string()
        } else {
            actual.join(", ")
        };
        return Err(format!(
            "the saved state says calls [{d_s}] were in flight but its own messages say [{a_s}]"
        ));
    }
    Ok(Checkpoint {
        version: ver,
        task_id: tid,
        step,
        written_at,
        inflight: declared,
        messages: msgs.clone(),
    })
}

pub fn refused_text(title: &str) -> String {
    let trimmed = title.trim();
    let name: String = if trimmed.is_empty() {
        "that task".to_string()
    } else if trimmed.chars().count() > 50 {
        let p: String = trimmed.chars().take(49).collect();
        format!("{p}...")
    } else {
        trimmed.to_string()
    };
    format!(
        "I couldn't pick \"{name}\" back up: its saved state did not check out, so I stopped it instead of guessing where it had got to. Nothing was replayed and nothing was sent twice. Say retry and I'll run it again from the top."
    )
}
