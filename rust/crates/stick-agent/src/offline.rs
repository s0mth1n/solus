//! Offline local-state answers when every model provider is down or cooling
//! (mirrors `backend/stick/offline.py`).
//!
//! Answers time, schedules/reminders, waiting items, recent files, and stored
//! facts with zero model calls. Model-needing asks are deferred once to
//! `kv["deferred_asks"]` + `pending_work` and announced when a model returns.

use serde::{Deserialize, Serialize};
use stick_core::tz;
use stick_core::{RecallOptions, Store};

pub const DEFERRED_KV: &str = "deferred_asks";
/// Questions to be answered by themselves once a model is reachable again.
pub const HELD_KV: &str = "held_asks";
const HELD_KEEP: usize = 20;
/// A question older than this is stale: it is named and let go.
pub const HELD_AGE_S: f64 = 24.0 * 3600.0;
pub const HELD_TRIES: u32 = 3;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum HeldState {
    Waiting,
    /// Being answered; nothing changed so far, so it may be run again.
    Running,
    /// It has begun to change something: never run again.
    Acted,
    /// The answer was on its way out: never sent again.
    Answering,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Held {
    pub chat: i64,
    pub msg: Option<i64>,
    pub thread: Option<i64>,
    pub text: String,
    pub at: f64,
    pub tries: u32,
    pub state: HeldState,
    /// What the model was shown about a file sent with it.
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub image: String,
}

impl Held {
    fn same(&self, other: &Held) -> bool {
        self.chat == other.chat && self.msg == other.msg && self.text == other.text
    }

    /// The question in a few words, for naming it to him.
    pub fn named(&self) -> String {
        let flat = self.text.split_whitespace().collect::<Vec<_>>().join(" ");
        if flat.chars().count() > 120 {
            format!("{}...", flat.chars().take(120).collect::<String>())
        } else {
            flat
        }
    }
}

pub fn held(store: &dyn Store) -> Vec<Held> {
    store
        .kv_get(HELD_KV)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_held(store: &dyn Store, rows: &[Held]) {
    let from = rows.len().saturating_sub(HELD_KEEP);
    if let Ok(raw) = serde_json::to_string(&rows[from..]) {
        let _ = store.kv_set(HELD_KV, &raw);
    }
}

/// Keep a question, or update the one already kept.
pub fn hold(store: &dyn Store, ask: &Held) {
    let mut rows = held(store);
    match rows.iter_mut().find(|r| r.same(ask)) {
        Some(row) => *row = ask.clone(),
        None => rows.push(ask.clone()),
    }
    save_held(store, &rows);
}

pub fn release(store: &dyn Store, ask: &Held) {
    let mut rows = held(store);
    rows.retain(|r| !r.same(ask));
    save_held(store, &rows);
}

/// He asked it again and was answered: the held one is not owed any more.
pub fn answered(store: &dyn Store, text: &str) {
    let norm = |s: &str| s.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase();
    let mut rows = held(store);
    let before = rows.len();
    rows.retain(|r| r.state != HeldState::Waiting || norm(&r.text) != norm(text));
    if rows.len() != before {
        save_held(store, &rows);
    }
}

/// The question being answered from the hold is about to change something.
pub fn held_acting(store: &dyn Store, chat: i64, msg: Option<i64>) {
    let mut rows = held(store);
    for row in rows.iter_mut() {
        if row.chat == chat && row.msg == msg && row.state == HeldState::Running {
            row.state = HeldState::Acted;
        }
    }
    save_held(store, &rows);
}

/// Drop what matches, and say how many went.
pub fn drop_held(store: &dyn Store, gone: impl Fn(&Held) -> bool) -> usize {
    let mut rows = held(store);
    let before = rows.len();
    rows.retain(|r| !gone(r));
    let n = before - rows.len();
    if n > 0 {
        save_held(store, &rows);
    }
    n
}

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
            " I am holding it, with {} earlier ask(s), and will answer it when a model is back.",
            rows.len() - 1
        ));
    } else {
        line.push_str(" I am holding it and will answer it when a model is back.");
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
