//! `tool_search`: find a tool the front was not offered. It only changes what
//! a turn can see, never what it may do.

#![deny(unsafe_code)]

use crate::tools_approval::str_arg;
use crate::{front_surface, AgentShared};
use async_trait::async_trait;
use serde_json::{json, Value};
use std::sync::{Arc, Weak};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};

const NAME: &str = "tool_search";
const FILLER: &[&str] = &[
    "a", "an", "and", "the", "to", "of", "on", "in", "for", "my", "me", "his", "with", "it",
    "is", "can", "do", "some", "someone", "something", "tool", "please",
];

fn words(text: &str) -> Vec<String> {
    text.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| w.len() > 1 && !FILLER.contains(w))
        .map(|w| match w.strip_suffix('s') {
            Some(stem) if stem.len() > 2 && !stem.ends_with('s') => stem.to_string(),
            _ => w.to_string(),
        })
        .collect()
}

fn first_sentence(text: &str) -> String {
    let cut = text.find(". ").map_or(text.len(), |i| i + 1);
    text[..cut].chars().take(140).collect()
}

/// The specs that answer `query`, best first. A word in the name counts for
/// more than one in the description.
pub fn rank<'a>(specs: &'a [ToolSpec], query: &str, limit: usize) -> Vec<&'a ToolSpec> {
    let asked = words(query);
    let mut scored: Vec<(usize, &ToolSpec)> = specs
        .iter()
        .filter(|s| s.name != NAME)
        .filter_map(|s| {
            let name = words(&s.name);
            let said = words(&s.description);
            let score = asked
                .iter()
                .map(|w| 4 * usize::from(name.contains(w)) + usize::from(said.contains(w)))
                .sum::<usize>();
            (score > 0).then_some((score, s))
        })
        .collect();
    scored.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.name.cmp(&b.1.name)));
    scored.into_iter().take(limit).map(|(_, s)| s).collect()
}

struct ToolSearchTool {
    shared: Weak<AgentShared>,
}

#[async_trait]
impl Tool for ToolSearchTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: NAME.to_string(),
            description: "Find a tool you were not offered, by what you want to do (\"make a spreadsheet\", \"read a pdf\"). It names the matches and how to reach each one.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                "required": ["query"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let query = str_arg(&args, "query");
        if query.trim().is_empty() {
            return Ok(ToolOutput::err("error: say what you want to do"));
        }
        let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(5).clamp(1, 10) as usize;
        let Some(shared) = self.shared.upgrade() else {
            return Err(ToolError::Failed("the agent is stopping".to_string()));
        };
        let specs_of = |set: &std::sync::Mutex<crate::tools::ToolRegistry>| {
            set.lock().unwrap_or_else(|e| e.into_inner()).specs(false)
        };
        let jobs = specs_of(&shared.worker_tools);
        let mut all = specs_of(&shared.front_tools);
        let front: Vec<String> = all.iter().map(|s| s.name.clone()).collect();
        all.extend(jobs.iter().filter(|s| !front.contains(&s.name)).cloned());
        let found = rank(&all, &query, limit);
        if found.is_empty() {
            return Ok(ToolOutput::ok(format!(
                "Nothing among {} tools matches that. What you already have is unchanged.",
                all.len()
            )));
        }
        let lines: Vec<String> = found
            .iter()
            .map(|s| {
                let how = if front.contains(&s.name) && front_surface::offered(&s.name) {
                    "you have it"
                } else if jobs.iter().any(|j| j.name == s.name) {
                    "a background job has it: delegate_task"
                } else {
                    "not reachable from this turn"
                };
                format!("- {} ({how}): {}", s.name, first_sentence(&s.description))
            })
            .collect();
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(ToolSearchTool {
        shared: Arc::downgrade(shared),
    });
    shared.front_tools.lock().unwrap_or_else(|e| e.into_inner()).register(tool);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_name_counts_most_and_nothing_matches_nothing() {
        let spec = |name: &str, said: &str| ToolSpec {
            name: name.to_string(),
            description: said.to_string(),
            parameters: json!({}),
        };
        let all = [
            spec("spreadsheet", "Make an xlsx file of rows."),
            spec("write_file", "Write text to a file, such as a spreadsheet export."),
            spec("weather", "Today's forecast."),
        ];
        let got: Vec<&str> = rank(&all, "make some spreadsheets", 5).iter().map(|s| s.name.as_str()).collect();
        assert_eq!(got, ["spreadsheet", "write_file"]);
        assert!(rank(&all, "order a pizza", 5).is_empty());
    }
}
