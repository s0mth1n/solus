//! Clock-jump and wall-vs-monotonic drift guard matching
//! `backend/stick/clockskew.py`.

use serde::{Deserialize, Serialize};
use stick_core::Store;

pub const KV_LAST: &str = "clock_last";
pub const KV_FIRST: &str = "clock_first";
pub const KV_SAID: &str = "clock_skew_said";
pub const KV_STATE: &str = "clock_state";
pub const KV_OBS: &str = "clock_obs";

pub const BACK_S: f64 = 120.0;
pub const FORWARD_S: f64 = 6.0 * 3600.0;
pub const DRIFT_S: f64 = 300.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Stamp {
    wall: f64,
    mono: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct SavedObs {
    wall: f64,
    mono: f64,
    state: String,
    jump: Option<f64>,
    drift: Option<f64>,
    since: Option<f64>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ClockObservation {
    pub state: &'static str, // "ok" | "jumped" | "wrong"
    pub jump: Option<f64>,
    pub drift: Option<f64>,
    pub since: Option<f64>,
}

fn load_stamp(store: &dyn Store, key: &str) -> Option<Stamp> {
    let raw = store.kv_get(key).ok().flatten()?;
    serde_json::from_str(&raw).ok()
}

fn save_stamp(store: &dyn Store, key: &str, s: &Stamp) {
    if let Ok(json) = serde_json::to_string(s) {
        let _ = store.kv_set(key, &json);
    }
}

fn load_obs(store: &dyn Store) -> Option<SavedObs> {
    let raw = store.kv_get(KV_OBS).ok().flatten()?;
    serde_json::from_str(&raw).ok()
}

pub fn observe(store: &dyn Store, wall: f64, mono: f64) -> ClockObservation {
    let mut state = "ok";
    let mut jump = None;
    let mut since = None;
    if let Some(prev) = load_stamp(store, KV_LAST) {
        let j = wall - prev.wall;
        jump = Some((j * 10.0).round() / 10.0);
        since = Some(((mono - prev.mono) * 10.0).round() / 10.0);
        if j < -BACK_S || j > FORWARD_S {
            state = "jumped";
        }
    }
    let mut drift = None;
    if let Some(first) = load_stamp(store, KV_FIRST) {
        let d = (wall - first.wall) - (mono - first.mono);
        drift = Some((d * 10.0).round() / 10.0);
        if d.abs() > DRIFT_S && state == "ok" {
            state = "wrong";
        }
    } else {
        save_stamp(store, KV_FIRST, &Stamp { wall, mono });
    }
    save_stamp(store, KV_LAST, &Stamp { wall, mono });
    let _ = store.kv_set(KV_STATE, state);
    if let Ok(json) = serde_json::to_string(&SavedObs {
        wall,
        mono,
        state: state.to_string(),
        jump,
        drift,
        since,
    }) {
        let _ = store.kv_set(KV_OBS, &json);
    }
    ClockObservation {
        state,
        jump,
        drift,
        since,
    }
}

pub fn allows_run(store: &dyn Store, wall: f64, mono: f64) -> (bool, String) {
    let o = observe(store, wall, mono);
    match o.state {
        "ok" => (true, String::new()),
        "jumped" => (
            false,
            format!(
                "the clock moved {:+.0}s since the last check, so schedules are held until it settles",
                o.jump.unwrap_or(0.0)
            ),
        ),
        _ => (
            false,
            format!(
                "the clock has run {:+.0}s against the monotonic clock, so it looks wrong and schedules are held",
                o.drift.unwrap_or(0.0)
            ),
        ),
    }
}

/// One plain line, emitted once per skew episode. Reuses the observation when
/// `allows_run` already recorded this exact `(wall, mono)` pair so the jump is
/// not consumed before the message is built.
pub fn line(store: &dyn Store, wall: f64, mono: f64) -> String {
    let o = match load_obs(store) {
        Some(saved) if saved.wall == wall && saved.mono == mono => ClockObservation {
            state: match saved.state.as_str() {
                "jumped" => "jumped",
                "wrong" => "wrong",
                _ => "ok",
            },
            jump: saved.jump,
            drift: saved.drift,
            since: saved.since,
        },
        _ => observe(store, wall, mono),
    };
    if o.state == "ok" {
        let _ = store.kv_set(KV_SAID, "");
        return String::new();
    }
    let bucket = (wall / 100.0).round() as i64 * 100;
    let episode = format!("{}:{bucket}", o.state);
    if store.kv_get(KV_SAID).ok().flatten().as_deref() == Some(episode.as_str()) {
        return String::new();
    }
    let _ = store.kv_set(KV_SAID, &episode);
    if o.state == "jumped" {
        format!(
            "clock: it moved {:+.0}s between two checks, which is not a clock drifting. Schedules are held so nothing runs early or twice; they resume when it settles.",
            o.jump.unwrap_or(0.0)
        )
    } else {
        format!(
            "clock: it is {:+.0}s off the monotonic clock, so it looks wrong. Schedules are held until it settles.",
            o.drift.unwrap_or(0.0)
        )
    }
}
