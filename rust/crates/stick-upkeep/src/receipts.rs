//! Turn receipts: why something happened, straight from the records rather
//! than from the model. Mirrors `backend/stick/receipts.py`.

#![deny(unsafe_code)]

use rusqlite::{params, OptionalExtension};
use serde_json::Value;
use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::Path;
use stick_core::tz;
use stick_store::SqliteStore;

pub const THIN: &str = "I have the turn and what it changed, and nothing about why: I did not record a reason for this one.";
pub const CHANGE_SOURCES: &[&str] = &["audit", "rule", "memory", "task"];

fn show_template(event: &str) -> Option<&'static str> {
    Some(match event {
        "turn_path" => "chose how to handle it",
        "memory_prestep" => "checked my memory first",
        "keep_pinned" => "pinned a fact",
        "forget_from_text" => "forgot a subject ({topic})",
        "rule_revoked" => "withdrew {n} rule(s)",
        "standing_rule_stored" => "stored a standing rule",
        "offline_memory_step" => "answered from the store with no model",
        "delegated" => "started a job",
        "llm_turn" => "asked the model ({provider})",
        _ => return None,
    })
}

fn format_event(event: &str, row: &serde_json::Map<String, Value>) -> String {
    let Some(tpl) = show_template(event) else {
        return event.replace('_', " ");
    };
    let mut out = String::new();
    let mut rest = tpl;
    while let Some(start) = rest.find('{') {
        out.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        let Some(end) = after.find('}') else {
            return event.replace('_', " ");
        };
        let key = &after[..end];
        if key == "ts" || key == "event" {
            return event.replace('_', " ");
        }
        let val = match row.get(key) {
            Some(Value::String(s)) => s.clone(),
            Some(Value::Number(n)) => n.to_string(),
            _ => return event.replace('_', " "),
        };
        out.push_str(&val);
        rest = &after[end + 1..];
    }
    out.push_str(rest);
    out
}

/// What a tool does, in his words: what was done, and what doing it is called.
fn tool_words(name: &str) -> Option<(&'static str, &'static str)> {
    Some(match name {
        "set_reminder" => ("set a reminder", "set a reminder"),
        "schedule_job" => ("set up a scheduled job", "set up a scheduled job"),
        "manage_schedule" => ("changed a schedule", "change a schedule"),
        "shell" | "repeat_command" => ("ran a command", "run a command"),
        "execute_code" => ("ran some code", "run some code"),
        "write_file" => ("wrote a file", "write a file"),
        "read_file" | "read_document" => ("read a file", "read a file"),
        "code_patch" | "edit_set" | "edit_code" | "edit_document" => ("edited a file", "edit a file"),
        "remember" => ("saved to memory", "save to memory"),
        "forget" => ("removed from memory", "remove something from memory"),
        "memory_update" => ("updated a memory", "update a memory"),
        "memory_file" => ("changed my notes about you", "change my notes"),
        "memory_pin" => ("changed what is pinned in memory", "change what is pinned"),
        "recall" | "history_search" => ("looked through my memory", "look through my memory"),
        "delegate_task" | "delegate_group" => ("started a background job", "start a background job"),
        "stop_task" => ("stopped a job", "stop a job"),
        "note_task" | "redirect_task" => ("passed a note to a job", "pass a note to a job"),
        "web_search" => ("searched the web", "search the web"),
        "web_fetch" | "web_research" => ("read a web page", "read a web page"),
        "browser_open" => ("opened a web page", "open a web page"),
        "send_confirmed" | "send_person" => ("sent a message", "send a message"),
        "mail_send" | "mailbox_send" => ("sent an email", "send an email"),
        "mail_draft" => ("drafted an email", "draft an email"),
        "watch" | "watch_add" => ("started watching", "start watching something"),
        "watch_stop" => ("stopped watching", "stop watching something"),
        "record_decision" => ("recorded a decision", "record a decision"),
        "set_setting" => ("changed a setting", "change a setting"),
        "todo" => ("changed your to-do list", "change your to-do list"),
        "calendar_manage" => ("changed your calendar", "change your calendar"),
        _ => return None,
    })
}

/// "... to {this}", for a tool that is about to be named to him.
pub fn to_do(name: &str) -> String {
    match tool_words(name) {
        Some((_, doing)) => doing.to_string(),
        None if name.starts_with("mcp__") => "use a connected service".to_string(),
        None => format!("use my {} ability", name.replace('_', " ")),
    }
}

fn did(name: &str) -> String {
    match tool_words(name) {
        Some((done, _)) => done.to_string(),
        None if name.starts_with("mcp__") => "used a connected service".to_string(),
        None => format!("used my {} ability", name.replace('_', " ")),
    }
}

/// The one thing in a recorded call worth saying: what it was about.
fn subject(detail: &str) -> String {
    const KEYS: [&str; 16] = [
        "text", "title", "subject", "fact", "name", "path", "file", "command", "query", "url", "to",
        "person", "topic", "target", "content", "decision",
    ];
    let detail = detail.trim();
    if detail.starts_with('{') {
        let parsed = serde_json::from_str::<Value>(detail).ok();
        for key in KEYS {
            let found = match &parsed {
                Some(v) => v.get(key).and_then(Value::as_str).map(str::to_string),
                // The record keeps only the start of a long call.
                None => detail
                    .split_once(&format!("\"{key}\":\""))
                    .map(|(_, rest)| match rest.split_once('"') {
                        Some((whole, _)) => whole.to_string(),
                        None => format!("{rest}..."),
                    }),
            };
            if let Some(found) = found.filter(|f| !f.trim().is_empty()) {
                return clip(&found, 80);
            }
        }
        return String::new();
    }
    // "msg=4 channel=telegram" and the like is bookkeeping.
    if detail.starts_with(['(', '[']) || detail.split_whitespace().all(|w| w.contains('=')) {
        return String::new();
    }
    clip(detail, 80)
}

fn audit_words(action: &str, actor: &str, detail: &str, ok: bool) -> String {
    let mut out = did(action);
    let about = subject(detail);
    if !about.is_empty() {
        out = format!("{out}: {about}");
    }
    if let Some(job) = actor.strip_prefix("worker#") {
        out = format!("in job #{job}, {out}");
    }
    if !ok {
        out.push_str(" (that did not work)");
    }
    out
}

fn hhmmss(ts: f64, tz_name: &str, now: f64) -> String {
    if !ts.is_finite() {
        return "--:--:--".to_string();
    }
    let rec_day = tz::day_in(tz_name, ts).or_else(|_| tz::day_in("UTC", ts));
    let cur_day = tz::day_in(tz_name, now).or_else(|_| tz::day_in("UTC", now));
    let fmt = match (rec_day, cur_day) {
        (Ok(a), Ok(b)) if a != b => "%a %d %b, %H:%M:%S",
        _ => "%H:%M:%S",
    };
    tz::fmt_in(tz_name, ts, fmt)
        .or_else(|_| tz::fmt_in("UTC", ts, fmt))
        .unwrap_or_else(|_| "--:--:--".to_string())
}

fn clip(text: &str, n: usize) -> String {
    let collapsed = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if collapsed.chars().count() <= n {
        collapsed
    } else {
        let head: String = collapsed.chars().take(n).collect();
        format!("{}...", head.trim_end())
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct ReceiptLine {
    pub ts: f64,
    pub what: String,
    pub source: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ReceiptReport {
    pub ask: String,
    pub at: f64,
    pub lines: Vec<ReceiptLine>,
    pub found: bool,
}

struct TurnWindow {
    text: String,
    ts: f64,
    until: f64,
}

fn turn_window(store: &SqliteStore, msg_id: i64) -> Option<TurnWindow> {
    store
        .with_conn(|c| {
            let turn_row: Option<(String, f64)> = c
                .query_row(
                    "SELECT text, ts FROM turns WHERE msg_id=? ORDER BY id DESC LIMIT 1",
                    params![msg_id],
                    |r| Ok((r.get::<_, Option<String>>(0)?.unwrap_or_default(), r.get::<_, f64>(1)?)),
                )
                .optional()
                .map_err(|e| stick_core::StoreError::Sqlite(e.to_string()))?;

            let (text, ts) = match turn_row {
                Some(pair) => pair,
                None => {
                    let msg_row: Option<(String, f64)> = c
                        .query_row(
                            "SELECT content, ts FROM messages WHERE rowid=? LIMIT 1",
                            params![msg_id],
                            |r| {
                                Ok((
                                    r.get::<_, Option<String>>(0)?.unwrap_or_default(),
                                    r.get::<_, Option<f64>>(1)?.unwrap_or(0.0),
                                ))
                            },
                        )
                        .optional()
                        .map_err(|e| stick_core::StoreError::Sqlite(e.to_string()))?;
                    let Some((content, raw_ts)) = msg_row else {
                        return Ok(None);
                    };
                    // Plain-command writes can land slightly before the chat row.
                    (content, raw_ts - 5.0)
                }
            };

            let nxt1: Option<f64> = c
                .query_row("SELECT min(ts) FROM turns WHERE ts > ?", params![ts], |r| r.get(0))
                .optional()
                .unwrap_or(None)
                .flatten();
            let nxt2: Option<f64> = c
                .query_row(
                    "SELECT min(ts) FROM messages WHERE ts > ? AND role='user'",
                    params![ts],
                    |r| r.get(0),
                )
                .optional()
                .unwrap_or(None)
                .flatten();
            let until = match (nxt1, nxt2) {
                (Some(a), Some(b)) => a.min(b),
                (Some(a), None) => a,
                (None, Some(b)) => b,
                (None, None) => ts + 120.0,
            };
            Ok(Some(TurnWindow { text, ts, until }))
        })
        .ok()
        .flatten()
}

fn log_lines(log_path: &Path, start: f64, until: f64) -> Vec<ReceiptLine> {
    if log_path.as_os_str().is_empty() || !log_path.is_file() {
        return Vec::new();
    }
    let Ok(f) = File::open(log_path) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for line in BufReader::new(f).lines().map_while(Result::ok) {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        let Ok(Value::Object(row)) = serde_json::from_str::<Value>(trimmed) else {
            continue;
        };
        let ts = row.get("ts").and_then(Value::as_f64).unwrap_or(0.0);
        if ts < start || ts > until {
            continue;
        }
        let event = row.get("event").and_then(Value::as_str).unwrap_or("");
        if show_template(event).is_none() {
            continue;
        }
        out.push(ReceiptLine {
            ts,
            what: format_event(event, &row),
            source: "log".to_string(),
        });
    }
    out
}

pub fn for_message(store: &SqliteStore, log_path: &Path, msg_id: i64) -> ReceiptReport {
    let Some(win) = turn_window(store, msg_id) else {
        return ReceiptReport {
            ask: String::new(),
            at: 0.0,
            lines: Vec::new(),
            found: false,
        };
    };
    let mut lines = log_lines(log_path, win.ts, win.until);
    let _ = store.with_conn(|c| {
        if let Ok(mut stmt) = c.prepare(
            "SELECT ts, actor, action, detail, ok FROM audit WHERE ts >= ? AND ts <= ? ORDER BY id",
        ) {
            if let Ok(rows) = stmt.query_map(params![win.ts, win.until], |r| {
                Ok((
                    r.get::<_, f64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, Option<String>>(3)?.unwrap_or_default(),
                    r.get::<_, bool>(4)?,
                ))
            }) {
                for row in rows.flatten() {
                    let (ts, actor, action, detail, ok) = row;
                    let what = audit_words(&action, &actor, &detail, ok);
                    lines.push(ReceiptLine {
                        ts,
                        what,
                        source: "audit".to_string(),
                    });
                }
            }
        }
        if let Ok(mut stmt) = c.prepare(
            "SELECT created_at, text FROM constraints WHERE created_at >= ? AND created_at <= ?",
        ) {
            if let Ok(rows) = stmt.query_map(params![win.ts, win.until], |r| {
                Ok((r.get::<_, f64>(0)?, r.get::<_, String>(1)?))
            }) {
                for (ts, text) in rows.flatten() {
                    lines.push(ReceiptLine {
                        ts,
                        what: format!("a rule was put in force: {text}"),
                        source: "rule".to_string(),
                    });
                }
            }
        }
        if let Ok(mut stmt) =
            c.prepare("SELECT ts, kind, text FROM memory WHERE source_message_id=?")
        {
            if let Ok(rows) = stmt.query_map(params![msg_id], |r| {
                Ok((
                    r.get::<_, f64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            }) {
                for (ts, kind, text) in rows.flatten() {
                    lines.push(ReceiptLine {
                        ts,
                        what: format!("a {kind} was written: {text}"),
                        source: "memory".to_string(),
                    });
                }
            }
        }
        if let Ok(mut stmt) = c.prepare("SELECT id, title FROM tasks WHERE origin_msg=?") {
            if let Ok(rows) = stmt.query_map(params![msg_id], |r| {
                Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
            }) {
                for (id, title) in rows.flatten() {
                    lines.push(ReceiptLine {
                        ts: win.ts,
                        what: format!("job #{id} was started: {title}"),
                        source: "task".to_string(),
                    });
                }
            }
        }
        Ok(())
    });
    lines.sort_by(|a, b| a.ts.partial_cmp(&b.ts).unwrap_or(std::cmp::Ordering::Equal));
    ReceiptReport {
        ask: win.text,
        at: win.ts,
        lines,
        found: true,
    }
}

/// Said to him, so he is "you".
const TAIL: &str = "That is what the records hold. None of it is a reason I wrote down: a reason comes from what you said, and the message above is the record of it.";

pub fn say(store: &SqliteStore, log_path: &Path, msg_id: i64, tz_name: &str, now: f64) -> String {
    let got = for_message(store, log_path, msg_id);
    if !got.found {
        return "I have no record of a turn for that message, so there is nothing to explain from."
            .to_string();
    }
    let has_changes = got
        .lines
        .iter()
        .any(|x| CHANGE_SOURCES.contains(&x.source.as_str()));
    let body: Vec<String> = got
        .lines
        .iter()
        .take(12)
        .map(|x| format!("- {} {}", hhmmss(x.ts, tz_name, now), x.what))
        .collect();
    if !has_changes {
        let head = format!(
            "For \"{}\" at {}: {THIN}",
            clip(&got.ask, 70),
            hhmmss(got.at, tz_name, now)
        );
        if body.is_empty() {
            return head;
        }
        let mut out = vec![head, "What happened, from my log:".to_string()];
        out.extend(body);
        return out.join("\n");
    }
    let head = format!(
        "Here is what happened for \"{}\" at {}, oldest first:",
        clip(&got.ask, 70),
        hhmmss(got.at, tz_name, now)
    );
    let mut out = vec![head];
    out.extend(body);
    out.push(TAIL.to_string());
    out.join("\n")
}

pub fn previous_message(store: &SqliteStore, before_msg_id: i64) -> i64 {
    store
        .with_conn(|c| {
            let from_turns: Option<i64> = c
                .query_row(
                    "SELECT msg_id FROM turns WHERE msg_id IS NOT NULL AND msg_id < ? ORDER BY id DESC LIMIT 1",
                    params![before_msg_id],
                    |r| r.get(0),
                )
                .optional()
                .unwrap_or(None);
            if let Some(id) = from_turns {
                return Ok(id);
            }
            let from_msgs: Option<i64> = c
                .query_row(
                    "SELECT rowid FROM messages WHERE rowid < ? AND role='user' ORDER BY rowid DESC LIMIT 1",
                    params![before_msg_id],
                    |r| r.get(0),
                )
                .optional()
                .unwrap_or(None);
            Ok(from_msgs.unwrap_or(0))
        })
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_closing_line_speaks_to_him() {
        assert!(super::TAIL.contains("what you said"));
    }
    use super::*;
    use std::fs;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    #[test]
    fn a_recorded_call_reads_as_a_sentence() {
        let said = audit_words("set_reminder", "front", r#"{"in_minutes":30,"text":"drink water"}"#, true);
        assert_eq!(said, "set a reminder: drink water");
        let cut = audit_words("write_file", "worker#3", r#"{"path":"a.md","content":"very lo"#, true);
        assert_eq!(cut, "in job #3, wrote a file: a.md");
        assert_eq!(
            audit_words("send_confirmed", "front", "msg=4 channel=telegram", false),
            "sent a message (that did not work)"
        );
        assert_eq!(audit_words("some_new_tool", "front", r#"{"n":1}"#, true), "used my some new tool ability");
    }

    #[test]
    fn collects_turn_log_audit_rule_memory_and_task() {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "stick-receipts-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let st = SqliteStore::open(&dir).unwrap();
        let now = 1_766_664_000.0;
        st.with_conn(|c| {
            let map = |e: rusqlite::Error| stick_core::StoreError::Sqlite(e.to_string());
            c.execute(
                "INSERT INTO turns (msg_id, chat, text, ts, stage) VALUES (42, 'chat', 'remember tea', ?, 'done')",
                params![now - 10.0],
            )
            .map_err(map)?;
            c.execute(
                "INSERT INTO audit (ts, actor, action, detail) VALUES (?, 'agent', 'remember', 'tea')",
                params![now - 8.0],
            )
            .map_err(map)?;
            c.execute(
                "INSERT INTO constraints (text, origin, created_at) VALUES ('no spam', 'owner', ?)",
                params![now - 7.0],
            )
            .map_err(map)?;
            c.execute(
                "INSERT INTO memory (kind, text, ts, source_message_id) VALUES ('fact', 'likes tea', ?, 42)",
                params![now - 6.0],
            )
            .map_err(map)?;
            c.execute(
                "INSERT INTO tasks (origin_msg, title, brief, created) VALUES (42, 'buy tea', 'b', ?)",
                params![now - 5.0],
            )
            .map_err(map)?;
            Ok(())
        })
        .unwrap();
        let log_path = dir.join("log.jsonl");
        fs::write(
            &log_path,
            format!("{{\"ts\":{},\"event\":\"llm_turn\",\"provider\":\"nim\"}}\n", now - 9.0),
        )
        .unwrap();

        let text = say(&st, &log_path, 42, "UTC", now);
        assert!(text.contains("asked the model (nim)"), "{text}");
        assert!(text.contains("saved to memory: tea"), "{text}");
        assert!(!text.contains("(agent)") && !text.contains("audit"), "{text}");
        assert!(text.contains("a rule was put in force: no spam"), "{text}");
        assert!(text.contains("a fact was written: likes tea"), "{text}");
        assert!(text.contains("was started: buy tea"), "{text}");
        assert_eq!(previous_message(&st, 50), 42);

        let missing = say(&st, &log_path, 999, "UTC", now);
        assert!(missing.contains("no record of a turn"), "{missing}");
        let _ = fs::remove_dir_all(&dir);
    }
}
