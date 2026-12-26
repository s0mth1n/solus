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
        "turn_path" => "took the {path} route",
        "memory_prestep" => "ran the local memory step ({kind})",
        "keep_pinned" => "pinned a fact",
        "forget_from_text" => "forgot a subject ({topic})",
        "rule_revoked" => "revoked {n} rule(s)",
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
            "SELECT ts, actor, action, detail FROM audit WHERE ts >= ? AND ts <= ? ORDER BY id",
        ) {
            if let Ok(rows) = stmt.query_map(params![win.ts, win.until], |r| {
                Ok((
                    r.get::<_, f64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, Option<String>>(3)?.unwrap_or_default(),
                ))
            }) {
                for row in rows.flatten() {
                    let (ts, actor, action, detail) = row;
                    let what = if detail.is_empty() {
                        format!("{action} ({actor})")
                    } else {
                        format!("{action} ({actor}): {detail}")
                    };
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
        .map(|x| {
            format!(
                "- {} {} (from the {} record)",
                hhmmss(x.ts, tz_name, now),
                x.what,
                x.source
            )
        })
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
        let mut out = vec![head, "What the turn did, from the log record:".to_string()];
        out.extend(body);
        return out.join("\n");
    }
    let head = format!(
        "Why, from the records - {} of them, oldest first, for \"{}\" at {}:",
        got.lines.len(),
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
        assert!(text.contains("remember (agent): tea"), "{text}");
        assert!(text.contains("a rule was put in force: no spam"), "{text}");
        assert!(text.contains("a fact was written: likes tea"), "{text}");
        assert!(text.contains("was started: buy tea"), "{text}");
        assert_eq!(previous_message(&st, 50), 42);

        let missing = say(&st, &log_path, 999, "UTC", now);
        assert!(missing.contains("no record of a turn"), "{missing}");
        let _ = fs::remove_dir_all(&dir);
    }
}
