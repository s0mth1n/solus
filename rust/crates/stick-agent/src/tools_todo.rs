//! His to-do list and projects, kept by plain words. Reading it back is
//! `his_things`; this is the writing half.

use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{AccessMode, Clock, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};

pub(crate) struct TodoTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl TodoTool {
    pub(crate) fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }

    fn open_list(&self) -> Result<String, ToolError> {
        let rows = self.store.todos_open().map_err(failed)?;
        if rows.is_empty() {
            return Ok("No open todos.".to_string());
        }
        let projects = self.store.projects_summary().map_err(failed)?;
        Ok(rows
            .iter()
            .map(|r| {
                let project = r
                    .project_id
                    .and_then(|id| projects.iter().find(|p| p.id == id))
                    .map(|p| format!(" [{}]", p.name))
                    .unwrap_or_default();
                let urgent = if r.priority == "high" { " (high)" } else { "" };
                format!("{}. {}{urgent}{project}", r.id, r.text)
            })
            .collect::<Vec<_>>()
            .join("\n"))
    }
}

fn failed(e: impl std::fmt::Display) -> ToolError {
    ToolError::Failed(e.to_string())
}

#[async_trait]
impl Tool for TodoTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "todo".to_string(),
            description: "His to-do list. add (text; optional priority and project), done or remove (id), list, or new_project (project). Something to be reminded of at a time is set_reminder, not a todo.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "done", "remove", "list", "new_project"]},
                    "text": {"type": "string"},
                    "id": {"type": "integer"},
                    "priority": {"type": "string", "enum": ["high", "med", "low"]},
                    "project": {"type": "string"}
                },
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let field = |key: &str| args.get(key).and_then(Value::as_str).unwrap_or("").trim();
        let id = args.get("id").and_then(|v| v.as_i64().or_else(|| v.as_str()?.trim().parse().ok()));
        let now = self.clock.now_unix();
        let text = match field("action") {
            "add" => {
                let what = field("text");
                if what.is_empty() {
                    return Err(ToolError::InvalidArgs("what should the todo say?".to_string()));
                }
                let project = match field("project") {
                    "" => None,
                    name => Some(self.store.project_add(name, now).map_err(failed)?),
                };
                let priority = match field("priority") {
                    "high" => "high",
                    "low" => "low",
                    _ => "med",
                };
                let what = stick_safety::redact::scrub_ingest(what).0;
                let new = self.store.todo_add(&what, priority, project, now).map_err(failed)?;
                format!("Todo {new} added.")
            }
            act @ ("done" | "remove") => {
                let Some(id) = id else {
                    return Err(ToolError::InvalidArgs(format!(
                        "give the id of the todo. Open ones:\n{}",
                        self.open_list()?
                    )));
                };
                let changed = if act == "done" {
                    self.store.todo_done(id, now)
                } else {
                    self.store.todo_remove(id)
                }
                .map_err(failed)?;
                if !changed {
                    return Ok(ToolOutput::ok(format!(
                        "There is no open todo {id}. Open ones:\n{}",
                        self.open_list()?
                    )));
                }
                if act == "done" {
                    format!("Todo {id} done.")
                } else {
                    format!("Todo {id} removed.")
                }
            }
            "list" => self.open_list()?,
            "new_project" => {
                let name = field("project");
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs("name the project".to_string()));
                }
                self.store.project_add(name, now).map_err(failed)?;
                format!("Project {name} is there.")
            }
            other => {
                return Err(ToolError::InvalidArgs(format!("unknown action {other:?}")));
            }
        };
        Ok(ToolOutput::ok(text))
    }
}
