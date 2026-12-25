//! Quiet periodic self-review driven by `HEARTBEAT.md` in `data_dir`
//! matching `backend/stick/heartbeat.py`.
//!
//! Cheapest checks first so an idle box costs zero tokens:
//! 1. quiet hours -> `"quiet"`
//! 2. missing / comment-only `HEARTBEAT.md` -> `"no_checklist"`
//! 3. `SILENT` / `HEARTBEAT_OK` or duplicate of last sent -> nothing sent.

use crate::quiet;
use std::fs;
use std::path::{Path, PathBuf};
use stick_core::tz;
use stick_core::{ChatRequest, Message, Provider, Store};

pub const FILE_NAME: &str = "HEARTBEAT.md";
pub const MAX_FILE: usize = 4000;
pub const MAX_REPLY: usize = 600;
pub const KV_LAST: &str = "last_heartbeat";
pub const KV_AT: &str = "heartbeat_last_run";

pub const DEFAULT_CHECKLIST: &str = "# Heartbeat checklist\n\
<!-- Stick reads this on every heartbeat tick. Lines below are checks the\n\
owner wants watched. Delete the bullets to silence the heartbeat. -->\n\
- A task has been running far longer than usual, or failed with no report.\n\
- Something was promised to the owner and is not done.\n\
- A reminder is due soon and may be missed.\n";

const SYSTEM: &str = "You are Stick doing a quiet heartbeat review for your owner. \
Use the checklist and the current state. If something needs his attention, reply \
with ONE short message to him, first person, plain text, no ids. If nothing does, \
reply with exactly: SILENT";

pub fn checklist_path(data_dir: &Path) -> PathBuf {
    data_dir.join(FILE_NAME)
}

pub fn ensure_file(data_dir: &Path) -> PathBuf {
    let path = checklist_path(data_dir);
    if !path.exists() {
        let _ = fs::create_dir_all(data_dir);
        let _ = fs::write(&path, DEFAULT_CHECKLIST);
    }
    path
}

fn strip_html_comments(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut rest = raw;
    while let Some(start) = rest.find("<!--") {
        out.push_str(&rest[..start]);
        let after = &rest[start + 4..];
        if let Some(end) = after.find("-->") {
            rest = &after[end + 3..];
        } else {
            return out;
        }
    }
    out.push_str(rest);
    out
}

pub fn read_checklist(data_dir: &Path) -> String {
    let Ok(raw) = fs::read_to_string(checklist_path(data_dir)) else {
        return String::new();
    };
    let stripped = strip_html_comments(&raw);
    let lines: Vec<&str> = stripped.lines().map(str::trim_end).collect();
    let has_body = lines
        .iter()
        .any(|ln| !ln.trim().is_empty() && !ln.trim_start().starts_with('#'));
    if !has_body {
        return String::new();
    }
    lines.join("\n").trim().chars().take(MAX_FILE).collect()
}

pub fn build_state(store: &dyn Store, tz_name: &str, now: f64) -> String {
    let mut lines = Vec::new();
    for t in store.recent_tasks(5).unwrap_or_default() {
        let mut line = format!("{}: {}", t.status, t.title);
        if t.status == "running" {
            let mins = ((now - t.created).max(0.0) / 60.0) as i64;
            line.push_str(&format!(" ({mins}m so far)"));
        }
        lines.push(line);
    }
    for r in store.reminders_upcoming(3).unwrap_or_default() {
        let when = tz::fmt_in(tz_name, r.due, "%a %H:%M")
            .unwrap_or_else(|_| tz::fmt_in("UTC", r.due, "%a %H:%M UTC").unwrap());
        lines.push(format!("reminder due {when}: {}", r.text));
    }
    if lines.is_empty() {
        "No tasks or reminders.".to_string()
    } else {
        lines.join("\n")
    }
}

pub fn parse_reply(text: &str) -> String {
    let t = text.trim();
    if t.is_empty() {
        return String::new();
    }
    let cleaned = t
        .trim_matches(|c: char| matches!(c, ' ' | '.' | '!' | '*' | '`' | '"' | '\''))
        .to_ascii_uppercase();
    if matches!(cleaned.as_str(), "SILENT" | "HEARTBEAT_OK") {
        return String::new();
    }
    let up = t.to_ascii_uppercase();
    if (up.starts_with("SILENT") || up.starts_with("HEARTBEAT_OK")) && t.chars().count() < 40 {
        return String::new();
    }
    t.chars().take(MAX_REPLY).collect()
}

pub fn is_due(store: &dyn Store, minutes: u64, now: f64) -> bool {
    if minutes == 0 {
        return false;
    }
    let last: f64 = store
        .kv_get(KV_AT)
        .ok()
        .flatten()
        .and_then(|s| s.trim().parse().ok())
        .unwrap_or(0.0);
    now - last >= (minutes as f64) * 60.0
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HeartbeatOutcome {
    Quiet,
    NoChecklist,
    Silent,
    Duplicate,
    Sent(String),
    Error,
}

pub async fn tick(
    store: &dyn Store,
    provider: &dyn Provider,
    tz_name: &str,
    quiet_start: u8,
    quiet_end: u8,
    now: f64,
) -> HeartbeatOutcome {
    let hour = tz::hour_in(tz_name, now).unwrap_or(12);
    if quiet::in_window(hour, quiet::window(quiet_start, quiet_end)) {
        return HeartbeatOutcome::Quiet;
    }
    let checklist = read_checklist(store.data_dir());
    if checklist.is_empty() {
        return HeartbeatOutcome::NoChecklist;
    }
    let state = build_state(store, tz_name, now);
    let req = ChatRequest {
        messages: vec![
            Message::system(SYSTEM),
            Message::user(format!("Checklist:\n{checklist}\n\nCurrent state:\n{state}")),
        ],
        max_tokens: Some(200),
        light: true,
        background: true,
        ..Default::default()
    };
    let resp = match provider.chat(&req).await {
        Ok(r) => r,
        Err(_) => return HeartbeatOutcome::Error,
    };
    let _ = store.kv_set(KV_AT, &format!("{now}"));
    let text = parse_reply(&resp.content);
    if text.is_empty() {
        return HeartbeatOutcome::Silent;
    }
    if store.kv_get(KV_LAST).ok().flatten().as_deref() == Some(text.as_str()) {
        return HeartbeatOutcome::Duplicate;
    }
    let _ = store.kv_set(KV_LAST, &text);
    HeartbeatOutcome::Sent(text)
}
