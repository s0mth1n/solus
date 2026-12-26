//! Clock-jump and wall-vs-monotonic drift guard. It holds the upkeep jobs
//! (nightly tidy-up, weekly backup) while the clock cannot be trusted;
//! reminders and schedules fire on the wall clock regardless.
//!
//! The monotonic reading is the machine's uptime, which starts again at a
//! reboot, so the baseline starts again with it: kept across one, every later
//! reading looked days wrong and the upkeep never ran again.

use serde::{Deserialize, Serialize};
use stick_core::Store;

pub const KV_LAST: &str = "clock_last";
pub const KV_FIRST: &str = "clock_first";
pub const KV_EPISODE: &str = "clock_episode";
pub const KV_SAID: &str = "clock_skew_said";
pub const KV_STATE: &str = "clock_state";
pub const KV_OBS: &str = "clock_obs";

pub const BACK_S: f64 = 120.0;
/// Forwards this much more than really passed.
pub const FORWARD_S: f64 = 6.0 * 3600.0;
pub const DRIFT_S: f64 = 300.0;
/// This long steady against the monotonic clock ends a hold: the clock was
/// corrected, and this is the time now.
pub const SETTLE_S: f64 = 120.0;
const AGREE_S: f64 = 5.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Stamp {
    wall: f64,
    mono: f64,
    #[serde(default)]
    boot: String,
}

/// A hold in progress.
#[derive(Debug, Clone, Serialize, Deserialize)]
struct Episode {
    wall: f64,
    mono: f64,
    from_mono: f64,
    at: f64,
    state: String,
    jump: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct SavedObs {
    wall: f64,
    mono: f64,
    state: String,
    jump: Option<f64>,
    drift: Option<f64>,
    episode: Option<f64>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ClockObservation {
    pub state: &'static str, // "ok" | "jumped" | "wrong"
    pub jump: Option<f64>,
    pub drift: Option<f64>,
    /// When the hold started.
    pub episode: Option<f64>,
}

fn known(state: &str) -> &'static str {
    match state {
        "jumped" => "jumped",
        "wrong" => "wrong",
        _ => "ok",
    }
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

/// Seconds since the machine started, suspend included.
pub fn uptime_s() -> Option<f64> {
    let text = std::fs::read_to_string("/proc/uptime").ok()?;
    text.split_whitespace().next()?.parse().ok()
}

fn boot_id() -> String {
    std::fs::read_to_string("/proc/sys/kernel/random/boot_id")
        .map(|s| s.trim().to_string())
        .unwrap_or_default()
}

/// Did both clocks move by the same amount (2% over long gaps)?
fn agrees(wall_run: f64, mono_run: f64) -> bool {
    (wall_run - mono_run).abs() <= (0.02 * mono_run.abs()).min(60.0).max(AGREE_S)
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
    observe_boot(store, wall, mono, &boot_id())
}

/// Record a reading and say what changed since the last one.
pub fn observe_boot(store: &dyn Store, wall: f64, mono: f64, boot: &str) -> ClockObservation {
    let prev = load_stamp(store, KV_LAST);
    let mut first = load_stamp(store, KV_FIRST);
    let mut ep: Option<Episode> = store
        .kv_get(KV_EPISODE)
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str(&raw).ok());
    let rebooted = prev.as_ref().is_some_and(|p| {
        mono < p.mono - 1.0 || (!boot.is_empty() && !p.boot.is_empty() && p.boot != boot)
    });
    if rebooted {
        first = None;
        if let Some(e) = ep.as_mut() {
            e.wall = wall;
            e.mono = mono;
            e.from_mono = mono;
        }
    }
    let mut state = "ok";
    let mut jump = None;
    if let Some(p) = &prev {
        let j = wall - p.wall;
        jump = Some(round1(j));
        // Across a reboot only going backwards is evidence: a machine that
        // was off for a day came back a day later, as it should.
        if j < -BACK_S || (!rebooted && j - (mono - p.mono) > FORWARD_S) {
            state = "jumped";
        }
    }
    let stamp = Stamp {
        wall,
        mono,
        boot: boot.to_string(),
    };
    let mut drift = None;
    match &first {
        Some(f) => {
            let d = (wall - f.wall) - (mono - f.mono);
            drift = Some(round1(d));
            if d.abs() > DRIFT_S && state == "ok" {
                state = "wrong";
            }
        }
        None => {
            save_stamp(store, KV_FIRST, &stamp);
            first = Some(stamp.clone());
        }
    }
    if let Some(mut e) = ep.take() {
        let back = drift.is_some_and(|d| d.abs() <= 60.0)
            && first.as_ref().is_some_and(|f| f.mono < e.from_mono);
        let steady = agrees(wall - e.wall, mono - e.mono);
        if back || (steady && mono - e.mono >= SETTLE_S) {
            // It agrees again: this clock is the baseline now.
            state = "ok";
            save_stamp(store, KV_FIRST, &stamp);
        } else {
            if !steady {
                // Still moving: the window starts again.
                e.wall = wall;
                e.mono = mono;
                if state != "ok" {
                    e.state = state.to_string();
                }
            }
            state = known(&e.state);
            if state == "ok" {
                state = "wrong";
            }
            jump = e.jump.or(jump);
            ep = Some(e);
        }
    } else if state != "ok" {
        ep = Some(Episode {
            wall,
            mono,
            from_mono: mono,
            at: wall,
            state: state.to_string(),
            jump,
        });
    }
    let episode = ep.as_ref().map(|e| e.at);
    let saved = ep.and_then(|e| serde_json::to_string(&e).ok()).unwrap_or_default();
    let _ = store.kv_set(KV_EPISODE, &saved);
    save_stamp(store, KV_LAST, &stamp);
    let _ = store.kv_set(KV_STATE, state);
    if let Ok(json) = serde_json::to_string(&SavedObs {
        wall,
        mono,
        state: state.to_string(),
        jump,
        drift,
        episode,
    }) {
        let _ = store.kv_set(KV_OBS, &json);
    }
    ClockObservation {
        state,
        jump,
        drift,
        episode,
    }
}

pub fn allows_run(store: &dyn Store, wall: f64, mono: f64) -> (bool, String) {
    let o = observe(store, wall, mono);
    match o.state {
        "ok" => (true, String::new()),
        "jumped" => (
            false,
            format!(
                "the clock moved {:+.0}s between two checks, so upkeep jobs are held until it settles",
                o.jump.unwrap_or(0.0)
            ),
        ),
        _ => (
            false,
            format!(
                "the clock has run {:+.0}s against the monotonic clock, so it looks wrong and upkeep jobs are held",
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
            state: known(&saved.state),
            jump: saved.jump,
            drift: saved.drift,
            episode: saved.episode,
        },
        _ => observe(store, wall, mono),
    };
    if o.state == "ok" {
        let _ = store.kv_set(KV_SAID, "");
        return String::new();
    }
    let episode = format!("{}:{:?}", o.state, o.episode);
    if store.kv_get(KV_SAID).ok().flatten().as_deref() == Some(episode.as_str()) {
        return String::new();
    }
    let _ = store.kv_set(KV_SAID, &episode);
    // Only the upkeep waits; the line must not claim more.
    let held = "My backup and housekeeping wait until it settles; reminders and schedules still fire on the clock as it is.";
    if o.state == "jumped" {
        format!(
            "clock: it moved {:+.0}s between two checks, which is not a clock drifting. {held}",
            o.jump.unwrap_or(0.0)
        )
    } else {
        format!(
            "clock: it is {:+.0}s off the monotonic clock, so it looks wrong. {held}",
            o.drift.unwrap_or(0.0)
        )
    }
}
