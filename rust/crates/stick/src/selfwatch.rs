//! The box notices when it is unhealthy, and says so once (port of
//! `backend/stick/watch.py`).
//!
//! Every check is local: no model call and no network. A change has to hold
//! for two looks before it is said, recovery is said once too, and the state
//! is kept in the store so a restart does not say it again.

use std::path::Path;
use stick_agent::mempressure::{MemoryProbe, ProcMemoryProbe};
use stick_core::{tz, Store};
use stick_llm::ProviderChain;
use stick_upkeep::{diskfull, diskguard};

const CONFIRM: u32 = 2;

pub struct Signal {
    pub name: &'static str,
    /// What is wrong and what to do about it; empty when healthy.
    pub bad: String,
    pub good: &'static str,
    /// It cannot serve him at all, so this does not wait for morning.
    pub urgent: bool,
}

pub struct Settings<'a> {
    pub data_dir: &'a Path,
    pub telegram: bool,
    pub disk_warn_percent: i64,
    pub mem_pause_percent: u8,
}

pub fn signals(s: &Settings, store: &dyn Store, router: &ProviderChain, now: f64) -> Vec<Signal> {
    let mut out = Vec::new();
    let mut push = |name, bad: String, good, urgent| out.push(Signal { name, bad, good, urgent });

    let store_bad = match store.kv_get("poll_stopped") {
        Ok(_) => String::new(),
        Err(e) => format!(
            "the database will not read ({e}) - run `stick-ctl doctor`; if it stays broken, restore a backup from data/backups"
        ),
    };
    push("store", store_bad, "the database reads again", true);

    if s.telegram {
        let stopped = store.kv_get("poll_stopped").ok().flatten().unwrap_or_default();
        let since = |key: &str| {
            store
                .kv_get(key)
                .ok()
                .flatten()
                .and_then(|v| v.trim().parse::<f64>().ok())
                .map(|t| now - t)
        };
        // Before the first round trip the wait is counted from the start.
        let age = since("tg_last_poll").or_else(|| since("poll_started"));
        let bad = if !stopped.is_empty() {
            format!("the Telegram poller gave up ({stopped}) - check the bot token, then `stick-ctl restart`")
        } else {
            match age {
                Some(a) if a > crate::ops::health::POLL_DEAF_S => format!(
                    "I have not heard from Telegram for {} minutes - check the server's network",
                    (a / 60.0) as i64
                ),
                _ => String::new(),
            }
        };
        push("poller", bad, "Telegram is answering again", true);
    }

    let m = diskguard::measure(s.data_dir);
    let disk_bad = if diskfull::active(store) {
        diskfull::line(store).trim_start_matches("disk: ").to_string()
    } else if !m.ok || diskguard::over(&m, s.disk_warn_percent) {
        diskguard::line(&m, s.disk_warn_percent).trim_start_matches("disk: ").to_string()
    } else {
        String::new()
    };
    push("disk", disk_bad, "the disk has room again", false);

    let mem = ProcMemoryProbe.measure();
    let mem_bad = match mem.used_percent {
        Some(p) if p >= f64::from(s.mem_pause_percent) => format!(
            "memory is at {p:.0}% of the {} MB limit, so new work may be held back",
            mem.limit_mb
        ),
        _ => String::new(),
    };
    push("memory", mem_bad, "memory is back to normal", false);

    let providers_bad = if router.any_available() {
        String::new()
    } else {
        "no model provider can take a request - run `stick-ctl doctor` to see which and why".to_string()
    };
    push("providers", providers_bad, "a model provider is answering again", false);
    out
}

/// What should be said now. `quiet` holds back everything that can wait.
pub fn step(store: &dyn Store, signals: &[Signal], quiet: bool) -> Vec<String> {
    let mut lines = Vec::new();
    for sig in signals {
        let key = format!("selfmon:{}", sig.name);
        let saved = store.kv_get(&key).ok().flatten().unwrap_or_default();
        let (told_bad, count) = saved
            .split_once(' ')
            .map(|(a, b)| (a == "bad", b.parse::<u32>().unwrap_or(0)))
            .unwrap_or((false, 0));
        let bad = !sig.bad.is_empty();
        let mut told = told_bad;
        let mut count = if bad == told_bad { 0 } else { count.saturating_add(1) };
        if count >= CONFIRM && (sig.urgent || !quiet) {
            lines.push(if bad {
                format!("stick: {}", sig.bad)
            } else {
                format!("stick: {}. Nothing to do.", sig.good)
            });
            told = bad;
            count = 0;
        }
        let state = format!("{} {count}", if told { "bad" } else { "ok" });
        if state != saved {
            let _ = store.kv_set(&key, &state);
        }
    }
    lines
}

pub fn quiet_now(timezone: &str, start: u8, end: u8, now: f64) -> bool {
    let Ok(hour) = tz::hour_in(timezone, now) else {
        return false;
    };
    match start.cmp(&end) {
        std::cmp::Ordering::Less => hour >= start && hour < end,
        std::cmp::Ordering::Greater => hour >= start || hour < end,
        std::cmp::Ordering::Equal => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_store::SqliteStore;

    fn sig(bad: &str, urgent: bool) -> [Signal; 1] {
        [Signal { name: "disk", bad: bad.to_string(), good: "the disk has room again", urgent }]
    }

    #[test]
    fn says_it_once_after_two_looks_and_says_when_it_is_over() {
        let tmp = std::env::temp_dir().join(format!("stick-selfwatch-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        let store = SqliteStore::open(&tmp).unwrap();
        assert!(step(&store, &sig("full", false), false).is_empty(), "one look is a flap");
        assert_eq!(step(&store, &sig("full", false), false), ["stick: full"]);
        assert!(step(&store, &sig("full", false), false).is_empty(), "said once");
        assert!(step(&store, &sig("", false), false).is_empty());
        assert_eq!(
            step(&store, &sig("", false), false),
            ["stick: the disk has room again. Nothing to do."]
        );
        // at night only the urgent ones speak; the rest wait
        for _ in 0..3 {
            assert!(step(&store, &sig("full", false), true).is_empty());
        }
        assert_eq!(step(&store, &sig("full", false), false), ["stick: full"]);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn quiet_window_wraps_midnight() {
        assert!(quiet_now("UTC", 23, 7, 0.0));
        assert!(!quiet_now("UTC", 23, 7, 12.0 * 3600.0));
    }
}
