//! Offline local-state answers when every model provider is down or cooling
//! (mirrors `backend/stick/offline.py`).
//!
//! Answers time, schedules/reminders, waiting items, recent files, and stored
//! facts with zero model calls. Model-needing asks are deferred once to
//! `kv["deferred_asks"]` + `pending_work` and announced when a model returns.

use stick_core::tz;
use stick_core::{RecallOptions, Store};

pub const DEFERRED_KV: &str = "deferred_asks";

pub fn answer_local(
    store: &dyn Store,
    text: &str,
    tz_name: &str,
    pending_approvals: usize,
    now: f64,
) -> Option<String> {
    let t = text.trim();
    let low = t.to_ascii_lowercase();

    if low.contains("what time is it")
        || low.contains("what's the time")
        || low.contains("what is the time")
        || low.contains("time now")
    {
        let when = tz::fmt_in(tz_name, now, "%H:%M on %a %d %b")
            .unwrap_or_else(|_| tz::fmt_in("UTC", now, "%H:%M UTC").unwrap_or_default());
        return Some(format!("It is {when}."));
    }

    if low.contains("schedule")
        || low.contains("reminder")
        || low.contains("coming up")
        || low.contains("what's on")
        || low.contains("what is on")
    {
        let mut lines = Vec::new();
        for s in store.schedules_active().unwrap_or_default().into_iter().take(5) {
            let when = tz::fmt_in(tz_name, s.next_due, "%a %d %b %H:%M").unwrap_or_default();
            let short: String = s.text.chars().take(60).collect();
            lines.push(format!("{short} at {when}"));
        }
        for r in store.reminders_upcoming(3).unwrap_or_default() {
            let when = tz::fmt_in(tz_name, r.due, "%a %d %b %H:%M").unwrap_or_default();
            let short: String = r.text.chars().take(60).collect();
            lines.push(format!("{short} at {when}"));
        }
        return Some(if lines.is_empty() {
            "Nothing is scheduled and no reminder is waiting.".to_string()
        } else {
            format!("Coming up: {}.", lines.join("; "))
        });
    }

    if low.contains("waiting on me")
        || low.contains("pending")
        || low.contains("approval")
        || low.contains("owe")
    {
        let mut bits = Vec::new();
        for c in store.commitments_list("open").unwrap_or_default().into_iter().take(3) {
            let short: String = c.text.chars().take(80).collect();
            bits.push(short);
        }
        for c in store.constraints_list().unwrap_or_default().into_iter().take(2) {
            let short: String = c.text.chars().take(60).collect();
            bits.push(format!("standing rule: {short}"));
        }
        if pending_approvals > 0 {
            bits.push(format!("{pending_approvals} approval card(s) waiting on you"));
        }
        return Some(if bits.is_empty() {
            "Nothing is waiting on you that I can see.".to_string()
        } else {
            format!("Waiting on you: {}.", bits.join("; "))
        });
    }

    if low.contains("where is") || low.contains("that file") || low.contains("the file") || low.contains("send me") {
        let mut names = Vec::new();
        for f in store.recent_sent_files(5).unwrap_or_default() {
            if !f.name.is_empty() && !names.contains(&f.name) {
                names.push(f.name);
            }
        }
        return Some(if names.is_empty() {
            "I have no files from recent work.".to_string()
        } else {
            format!("Files I still have: {}.", names.join(", "))
        });
    }

    if low.starts_with("what is ")
        || low.starts_with("what's ")
        || low.starts_with("who is ")
        || low.starts_with("who's ")
        || low.starts_with("do you remember")
        || low.starts_with("did i tell you")
    {
        let opts = RecallOptions::new(now);
        if let Ok((hits, _)) = store.memory_recall(t, &opts) {
            if !hits.is_empty() {
                let short: Vec<String> = hits
                    .into_iter()
                    .take(2)
                    .map(|h| h.chars().take(120).collect())
                    .collect();
                return Some(format!("From what I hold: {}.", short.join("; ")));
            }
        }
    }

    None
}

pub fn deferred(store: &dyn Store) -> Vec<String> {
    store
        .kv_get(DEFERRED_KV)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str::<Vec<String>>(&s).ok())
        .unwrap_or_default()
}

pub fn defer(store: &dyn Store, text: &str, msg_id: Option<i64>, now: f64) -> Vec<String> {
    let mut rows = deferred(store);
    let norm: String = text
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(160)
        .collect();
    if !norm.is_empty() && !rows.contains(&norm) {
        rows.push(norm.clone());
        if rows.len() > 10 {
            let start = rows.len() - 10;
            rows = rows[start..].to_vec();
        }
        if let Ok(raw) = serde_json::to_string(&rows) {
            let _ = store.kv_set(DEFERRED_KV, &raw);
        }
        let _ = store.pending_work_add(&norm, msg_id, now);
    }
    rows
}

pub fn refusal(
    store: &dyn Store,
    text: &str,
    msg_id: Option<i64>,
    provider_names: &[String],
    now: f64,
) -> String {
    let rows = defer(store, text, msg_id, now);
    let what = if provider_names.is_empty() {
        "no provider".to_string()
    } else {
        provider_names
            .iter()
            .take(3)
            .cloned()
            .collect::<Vec<_>>()
            .join(", ")
    };
    let verb = if provider_names.len() == 1 { "is" } else { "are" };
    let mut line = format!(
        "No model is reachable right now ({what} {verb} down or rate-limited), so I cannot answer this one."
    );
    if rows.len() > 1 {
        line.push_str(&format!(
            " I am holding it, with {} earlier ask(s), and will say so when a model is back.",
            rows.len() - 1
        ));
    } else {
        line.push_str(" I am holding it and will say so when a model is back.");
    }
    line
}

pub fn returned_line(store: &dyn Store) -> String {
    let rows = deferred(store);
    if rows.is_empty() {
        return String::new();
    }
    let _ = store.kv_set(DEFERRED_KV, "[]");
    let listed: Vec<String> = rows
        .iter()
        .take(3)
        .map(|r| r.chars().take(80).collect())
        .collect();
    let tail = if rows.len() <= 3 { "." } else { "; and more." };
    format!(
        "A model is back. While it was down I could not answer: {}{tail}",
        listed.join("; ")
    )
}
