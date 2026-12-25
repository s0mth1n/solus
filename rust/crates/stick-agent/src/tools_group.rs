//! `delegate_group` and `briefcase`: several background jobs on parts of one
//! goal, sharing findings through a small key-value case.

use crate::tools::{record_delegated_title, AgentOps};
use crate::{AgentShared, WeakAgentOps};
use async_trait::async_trait;
use serde_json::{json, Value};
use std::sync::{Arc, Mutex};
use stick_core::{AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};

const MIN_TASKS: usize = 2;
const MAX_TASKS: usize = 6;
const MAX_VALUE_CHARS: usize = 1000;

pub(crate) struct DelegateGroupTool {
    ops: Arc<dyn AgentOps>,
    store: Arc<dyn Store>,
}

fn text<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("").trim()
}

#[async_trait]
impl Tool for DelegateGroupTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "delegate_group".to_string(),
            description: "2-6 sibling background tasks on one shared goal. Siblings see each other's titles and share a briefcase: a key one writes, the others can read. Use this when work splits into parallel parts that need each other's findings; a single delegate_task is right for anything else.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "goal": {"type": "string"},
                    "tasks": {"type": "array", "items": {"type": "object", "properties": {
                        "title": {"type": "string"}, "brief": {"type": "string"}},
                        "required": ["title", "brief"]}}
                },
                "required": ["goal", "tasks"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let goal = text(&args, "goal");
        let tasks: Vec<(&str, &str)> = args
            .get("tasks")
            .and_then(Value::as_array)
            .map(|a| a.iter().map(|t| (text(t, "title"), text(t, "brief"))).collect())
            .unwrap_or_default();
        if goal.is_empty()
            || !(MIN_TASKS..=MAX_TASKS).contains(&tasks.len())
            || tasks.iter().any(|(t, b)| t.is_empty() || b.is_empty())
        {
            return Err(ToolError::InvalidArgs(format!(
                "give a goal and {MIN_TASKS} to {MAX_TASKS} tasks, each with a title and a brief"
            )));
        }
        let titles = tasks.iter().map(|(t, _)| *t).collect::<Vec<_>>().join("; ");
        let mut group = None;
        let mut ids = Vec::new();
        for (title, brief) in &tasks {
            let brief = format!(
                "{brief}\n\nShared goal: {goal}\nSibling tasks: {titles}\nShare findings with them through the briefcase tool."
            );
            let tid = self
                .ops
                .delegate(title, &brief, ctx.origin_msg, ctx.chat_id, ctx.thread_id, false, ctx.task_id)
                .await
                .map_err(ToolError::Failed)?;
            let gid = *group.get_or_insert(tid);
            self.store
                .kv_set(&format!("task_group:{tid}"), &gid.to_string())
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            record_delegated_title(ctx, title);
            ids.push(tid.to_string());
        }
        Ok(ToolOutput::ok(format!(
            "Started {} background jobs on one goal (ids {}): {titles}. Acknowledge it in words right now and do not wait for them.",
            ids.len(),
            ids.join(", ")
        )))
    }
}

pub(crate) struct BriefcaseTool {
    store: Arc<dyn Store>,
    /// Siblings write at the same time.
    lock: Mutex<()>,
}

impl BriefcaseTool {
    fn act(&self, args: &Value, task_id: i64) -> Result<ToolOutput, ToolError> {
        let fail = |e: stick_core::StoreError| ToolError::Failed(e.to_string());
        let Some(gid) = self.store.kv_get(&format!("task_group:{task_id}")).map_err(fail)? else {
            return Ok(ToolOutput::err(
                "error: this task has no sibling group, so it has no shared briefcase. Keep findings in your final report.",
            ));
        };
        let op = text(args, "op");
        let mut key: String = text(args, "key")
            .chars()
            .filter(|c| c.is_alphanumeric() || "_ .:/-".contains(*c))
            .take(60)
            .collect();
        // Each sibling's STATUS line is its own, so none overwrites another.
        if matches!(op, "set" | "get") && key.eq_ignore_ascii_case("STATUS") {
            key = format!("STATUS:{task_id}");
        }
        let prefix = format!("briefcase:{gid}:");
        let _held = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        let shared = |store: &Arc<dyn Store>| store.kv_prefix(&prefix).map_err(fail);
        let mut out = match op {
            "set" | "get" | "del" if key.is_empty() => {
                return Ok(ToolOutput::err(format!("error: briefcase {op} needs a key")));
            }
            "set" => {
                let value: String = text(args, "value").chars().take(MAX_VALUE_CHARS).collect();
                self.store.kv_set(&format!("{prefix}{key}"), &value).map_err(fail)?;
                format!("set {key}")
            }
            "get" => self
                .store
                .kv_get(&format!("{prefix}{key}"))
                .map_err(fail)?
                .unwrap_or_else(|| format!("(nothing under {key})")),
            "del" => {
                self.store.kv_del(&format!("{prefix}{key}")).map_err(fail)?;
                format!("deleted {key}")
            }
            "list" => {
                let keys: Vec<String> = shared(&self.store)?
                    .iter()
                    .filter_map(|(k, _)| k.strip_prefix(&prefix))
                    .filter(|k| !k.starts_with("STATUS:"))
                    .map(str::to_string)
                    .collect();
                if keys.is_empty() {
                    "(the briefcase is empty)".to_string()
                } else {
                    keys.join("\n")
                }
            }
            _ => return Ok(ToolOutput::err("error: op must be set, get, del or list")),
        };
        for (k, v) in shared(&self.store)? {
            if let Some(id) = k.strip_prefix(&prefix).and_then(|k| k.strip_prefix("STATUS:")) {
                out.push_str(&format!("\nSTATUS of task {id}: {v}"));
            }
        }
        Ok(ToolOutput::ok(out))
    }
}

#[async_trait]
impl Tool for BriefcaseTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "briefcase".to_string(),
            description: "The shared key-value case this task's sibling group works from. op set: key + value (findings a sibling needs; one-line progress goes under key STATUS). op get: key. op del: key. op list: every shared key. Every reply ends with your siblings' STATUS lines. Only sibling-group tasks have a briefcase.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["set", "get", "del", "list"]},
                    "key": {"type": "string"},
                    "value": {"type": "string"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        match ctx.task_id {
            Some(id) => self.act(&args, id),
            None => Ok(ToolOutput::err("error: only a background task in a group has a briefcase.")),
        }
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let ops: Arc<dyn AgentOps> = Arc::new(WeakAgentOps(Arc::downgrade(shared)));
    shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(Arc::new(DelegateGroupTool { ops, store: Arc::clone(&shared.store) }));
    shared
        .worker_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(Arc::new(BriefcaseTool { store: Arc::clone(&shared.store), lock: Mutex::new(()) }));
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_store::SqliteStore;

    #[test]
    fn siblings_share_findings_and_keep_their_own_status() {
        let tmp = std::env::temp_dir().join(format!("stick-brief-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        store.kv_set("task_group:1", "1").unwrap();
        store.kv_set("task_group:2", "1").unwrap();
        let case = BriefcaseTool { store, lock: Mutex::new(()) };
        case.act(&json!({"op":"set","key":"price","value":"40"}), 1).unwrap();
        case.act(&json!({"op":"set","key":"status","value":"reading"}), 1).unwrap();
        case.act(&json!({"op":"set","key":"status","value":"writing"}), 2).unwrap();
        let got = case.act(&json!({"op":"get","key":"price"}), 2).unwrap();
        assert!(got.text.starts_with("40"), "{}", got.text);
        assert!(got.text.contains("task 1: reading") && got.text.contains("task 2: writing"), "{}", got.text);
        assert!(!case.act(&json!({"op":"list"}), 3).unwrap().ok, "no group, no case");
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
