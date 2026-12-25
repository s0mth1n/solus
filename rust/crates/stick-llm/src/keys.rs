//! Key pool grouping, health summaries, and exhausted-key reporting (VISION
//! V66, V68, V72) matching `backend/stick/keys.py`.
//!
//! Keys are ALWAYS named by config entry label (e.g. `nim`, `nim-k2`), never by
//! secret value.

use std::collections::{BTreeMap, HashMap};
use stick_core::config::ProviderConfig;
use stick_core::tz;
use stick_core::KeyOutEvent;

/// Strip trailing `-k<digits>` added by `expand_provider_keys` (`"nim-k3"` -> `"nim"`).
pub fn pool_name(entry_name: &str) -> &str {
    if let Some((head, tail)) = entry_name.rsplit_once("-k") {
        if !head.is_empty() && !tail.is_empty() && tail.bytes().all(|b| b.is_ascii_digit()) {
            return head;
        }
    }
    entry_name
}

pub fn usable(
    entry_name: &str,
    down_until: &HashMap<String, f64>,
    parked: &HashMap<String, String>,
    now: f64,
) -> bool {
    if parked.contains_key(entry_name) {
        return false;
    }
    down_until.get(entry_name).copied().unwrap_or(0.0) <= now
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PoolRow {
    pub pool: String,
    pub keys: usize,
    pub usable: usize,
    pub out: Vec<String>,
}

pub fn describe(
    providers: &[ProviderConfig],
    down_until: &HashMap<String, f64>,
    parked: &HashMap<String, String>,
    now: f64,
    only_enabled: bool,
) -> Vec<PoolRow> {
    let mut pools: BTreeMap<String, PoolRow> = BTreeMap::new();
    for p in providers {
        if only_enabled && !p.enabled {
            continue;
        }
        let pname = pool_name(&p.name).to_string();
        let row = pools.entry(pname.clone()).or_insert_with(|| PoolRow {
            pool: pname,
            keys: 0,
            usable: 0,
            out: Vec::new(),
        });
        row.keys += 1;
        if usable(&p.name, down_until, parked, now) {
            row.usable += 1;
            continue;
        }
        let why = if let Some(reason) = parked.get(&p.name) {
            format!("parked, {reason}")
        } else {
            let left = (down_until.get(&p.name).copied().unwrap_or(0.0) - now).ceil() as i64;
            format!("cooling {}s", left.max(1))
        };
        row.out.push(format!("{}: {why}", p.name));
    }
    pools.into_values().collect()
}

pub fn report_line(rows: &[PoolRow]) -> String {
    if rows.is_empty() {
        return String::new();
    }
    rows.iter()
        .map(|r| {
            let mut line = format!("{}: {} of {} keys usable", r.pool, r.usable, r.keys);
            if !r.out.is_empty() {
                line.push_str(" (");
                line.push_str(&r.out.join("; "));
                line.push(')');
            }
            line
        })
        .collect::<Vec<_>>()
        .join("; ")
}

/// Format the one-time owner report when a shared key's daily allowance is
/// exhausted (VISION V66, V72): label, exact reset date+time, affected jobs,
/// and active fallback (or waiting note).
pub fn format_key_out_line(
    ev: &KeyOutEvent,
    tz_name: &str,
    running_titles: &[String],
) -> String {
    let reset_str = tz::fmt_in(tz_name, ev.until, "%Y-%m-%d %H:%M %Z")
        .unwrap_or_else(|_| tz::fmt_in("UTC", ev.until, "%Y-%m-%d %H:%M UTC").unwrap());
    let head = format!(
        "The {} key hit its daily allowance and is paused until {reset_str}.",
        ev.label
    );
    if running_titles.is_empty() {
        return match &ev.fallback {
            Some(fb) => format!("{head} New work uses {fb} until then."),
            None => format!("{head} There is no fallback key ready, so work waits until then."),
        };
    }
    let jobs = running_titles
        .iter()
        .map(|t| format!("\"{t}\""))
        .collect::<Vec<_>>()
        .join(", ");
    match &ev.fallback {
        Some(fb) => format!("{head} {jobs} now runs on {fb}."),
        None => format!("{head} {jobs} waits until then."),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn groups_key_pool_and_formats_exhaustion_report_with_date() {
        assert_eq!(pool_name("nim"), "nim");
        assert_eq!(pool_name("nim-k2"), "nim");
        assert_eq!(pool_name("nim-k12"), "nim");
        assert_eq!(pool_name("nim-fast"), "nim-fast");

        let ev = KeyOutEvent {
            label: "nim".to_string(),
            until: 1_766_707_200.0, // 2025-12-26 00:00 UTC
            reason: "daily cap".to_string(),
            fallback: Some("nim-k2".to_string()),
        };
        let line = format_key_out_line(&ev, "UTC", &["Draft newsletter".to_string()]);
        assert!(line.contains("nim key"));
        assert!(line.contains("daily allowance"));
        assert!(line.contains("2025-12-26 00:00 UTC"));
        assert!(line.contains("\"Draft newsletter\" now runs on nim-k2"));

        let no_fb = KeyOutEvent {
            fallback: None,
            ..ev
        };
        let line2 = format_key_out_line(&no_fb, "UTC", &["Draft newsletter".to_string()]);
        assert!(line2.contains("waits until then"));
    }
}
