//! Detect tool calls written as prose or leaked protocol markup.
//! Ported from `backend/stick/leakguard.py` (originally from
//! senara-solutions/mika, `crates/mika-agent/src/agent.rs`).

use std::collections::HashSet;
use std::sync::OnceLock;

use regex::Regex;

pub const LEAKED_MARKUP: &[&str] = &["<function=", "</tool_call>", "<tool_call>"];

fn prose_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b(\w+)\s*\(\s*\{").unwrap())
}

pub fn prose_tool_call(text: &str, tool_names: &HashSet<&str>) -> Option<String> {
    if !text.contains('(') {
        return None;
    }
    for cap in prose_re().captures_iter(text) {
        let name = cap.get(1)?.as_str();
        if tool_names.contains(name) {
            return Some(name.to_string());
        }
    }
    None
}

pub fn leaked_markup(text: &str) -> Option<&'static str> {
    LEAKED_MARKUP.iter().copied().find(|frag| text.contains(frag))
}

pub fn looks_leaked(text: &str, tool_names: &HashSet<&str>) -> Option<String> {
    prose_tool_call(text, tool_names).or_else(|| leaked_markup(text).map(str::to_string))
}

pub fn correction(what: &str) -> String {
    format!(
        "[Your reply contained a tool call written as text ({what}). Do not write tool calls as text - use the tool calling mechanism you were given. Answer the question in words, or call the tool properly.]"
    )
}
