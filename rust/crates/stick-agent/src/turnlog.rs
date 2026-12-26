//! What became of each message, so that a crash does not run one twice.
//!
//! Telegram sends a message again until it is confirmed, and it is confirmed
//! only when nothing read is still waiting. A process that dies in between gets
//! the message back: a finished one is ignored, one cut before it changed
//! anything is run again, and one cut after it began acting is reported to him
//! instead of being repeated.

use serde::{Deserialize, Serialize};
use stick_core::Store;

const KEY: &str = "turn_log";
const KEEP: usize = 200;
/// A message that takes the process down this often is given up on.
const MAX_TRIES: u32 = 2;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
enum State {
    Open,
    Acted,
    Done,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Row {
    chat: i64,
    msg: i64,
    state: State,
    tries: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Begin {
    Run,
    /// Handled already.
    Skip,
    /// Cut after it had begun to act.
    CutActing,
    /// Cut again and again.
    GiveUp,
}

fn load(store: &dyn Store) -> Vec<Row> {
    store
        .kv_get(KEY)
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_default()
}

fn save(store: &dyn Store, mut rows: Vec<Row>) {
    let extra = rows.len().saturating_sub(KEEP);
    rows.drain(..extra);
    if let Ok(raw) = serde_json::to_string(&rows) {
        let _ = store.kv_set(KEY, &raw);
    }
}

fn find(rows: &mut [Row], chat: i64, msg: i64) -> Option<&mut Row> {
    rows.iter_mut().find(|r| r.chat == chat && r.msg == msg)
}

/// Called before a message is handled.
pub fn begin(store: &dyn Store, chat: i64, msg: i64) -> Begin {
    let mut rows = load(store);
    let Some(row) = find(&mut rows, chat, msg) else {
        rows.push(Row {
            chat,
            msg,
            state: State::Open,
            tries: 1,
        });
        save(store, rows);
        return Begin::Run;
    };
    let verdict = match row.state {
        State::Done => return Begin::Skip,
        State::Acted => Begin::CutActing,
        State::Open if row.tries >= MAX_TRIES => Begin::GiveUp,
        State::Open => Begin::Run,
    };
    row.tries += 1;
    if verdict != Begin::Run {
        // Said once; after that it is finished with.
        row.state = State::Done;
    }
    save(store, rows);
    verdict
}

fn set(store: &dyn Store, chat: i64, msg: i64, state: State) {
    let mut rows = load(store);
    if let Some(row) = find(&mut rows, chat, msg) {
        row.state = state;
        save(store, rows);
    }
}

/// It is about to change something.
pub fn acting(store: &dyn Store, chat: i64, msg: i64) {
    set(store, chat, msg, State::Acted);
}

pub fn done(store: &dyn Store, chat: i64, msg: i64) {
    set(store, chat, msg, State::Done);
}
