//! Daily brief built strictly from real store rows (zero LLM calls) matching
//! `backend/stick/brief.py`.
//!
//! Empty sections are omitted; when all sections are empty, returns `""` so
//! nothing pointless is ever sent.

use crate::quiet;
use serde_json::Value;
use stick_core::tz;
use stick_core::Store;

pub const CAP: usize = 900;
/// How much of a message held over the daily limit the brief repeats.
pub const CAPPED_SHOWN: usize = 300;
pub const DEFAULT_HOUR: u8 = 8;

#[derive(Debug, Clone, Default)]
pub struct BriefSections {
    pub carrying: Vec<String>,
    pub today: Vec<String>,
    pub held: Vec<String>,
    pub waiting: Vec<String>,
    pub failed: Vec<String>,
    pub due: Vec<String>,
}

/// Configured `(hour, minute)` accounting for owner kv override `brief_at`.
pub fn scheduled_time(store: &dyn Store, default_hour: u8, default_minute: u8) -> (u8, u8) {
    if let Ok(Some(raw)) = store.kv_get("brief_at") {
        if let Some((h, m)) = stick_core::dates::parse_clock_hm(raw.trim()) {
            return (h as u8, m as u8);
        }
    }
    if default_hour <= 23 && default_minute <= 59 {
        (default_hour, default_minute)
    } else {
        (DEFAULT_HOUR, 0)
    }
}

pub fn is_enabled(store: &dyn Store, config_default: bool) -> bool {
    match store.kv_get("brief_on").ok().flatten().as_deref() {
        Some("0") | Some("off") | Some("false") => false,
        Some("1") | Some("on") | Some("true") => true,
        _ => config_default,
    }
}

pub fn is_due(
    store: &dyn Store,
    config_enabled: bool,
    hour: u8,
    minute: u8,
    quiet_start: u8,
    quiet_end: u8,
    tz_name: &str,
    now: f64,
) -> bool {
    if !is_enabled(store, config_enabled) {
        return false;
    }
    let Ok(zone) = tz::resolve_zone(tz_name) else {
        return false;
    };
    let ldt = zone.local_datetime(now);
    if quiet::in_window(ldt.hour as u8, quiet::window(quiet_start, quiet_end)) {
        return false;
    }
    let today = format!("{:04}-{:02}-{:02}", ldt.year, ldt.month, ldt.day);
    if store.kv_get("brief_last").ok().flatten().as_deref() == Some(today.as_str()) {
        return false;
    }
    let (hh, mm) = scheduled_time(store, hour, minute);
    (ldt.hour as u8, ldt.minute as u8) >= (hh, mm)
}

pub fn collect_sections(
    store: &dyn Store,
    tz_name: &str,
    open_approvals: &[(String, String)], // (id, summary)
    now: f64,
) -> BriefSections {
    let mut out = BriefSections::default();
    for t in store.running_tasks().unwrap_or_default() {
        let short: String = t.title.chars().take(60).collect();
        out.carrying.push(format!("Running: {short}"));
    }
    if !open_approvals.is_empty() {
        let n = open_approvals.len();
        out.carrying.push(format!(
            "{n} approval{} waiting on you",
            if n == 1 { "" } else { "s" }
        ));
    }

    let today_str = tz::day_in(tz_name, now).unwrap_or_else(|_| tz::day_in("UTC", now).unwrap());
    let end_ts = tz::end_of_day_unix(tz_name, now).unwrap_or(now + 86_400.0);
    for s in store.schedules_active().unwrap_or_default() {
        if s.next_due <= 0.0 {
            continue;
        }
        let d_day = tz::day_in(tz_name, s.next_due).unwrap_or_default();
        if d_day == today_str {
            let hm = tz::fmt_in(tz_name, s.next_due, "%H:%M").unwrap_or_default();
            let short: String = s.text.chars().take(60).collect();
            out.today.push(format!("Due {hm}: {short}"));
        }
    }
    for r in store.reminders_due(end_ts).unwrap_or_default() {
        let d_day = tz::day_in(tz_name, r.due).unwrap_or_default();
        if d_day == today_str {
            let hm = tz::fmt_in(tz_name, r.due, "%H:%M").unwrap_or_default();
            let short: String = r.text.chars().take(60).collect();
            out.today.push(format!("Reminder {hm}: {short}"));
        }
    }

    if let Ok(Some(raw)) = store.kv_get("quiet_flush") {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            let n = val.get("n").and_then(Value::as_u64).unwrap_or(0);
            let dt = val.get("date").and_then(Value::as_str).unwrap_or("");
            if n > 0 && dt == today_str {
                let at = val.get("at").and_then(Value::as_str).unwrap_or("dawn");
                out.held.push(format!(
                    "{n} held message{} went out at {at}",
                    if n == 1 { "" } else { "s" }
                ));
            }
        }
    }
    for h in store.held_all().unwrap_or_default() {
        let capped = h.kind == "capped";
        let limit = if capped { CAPPED_SHOWN } else { 70 };
        let short: String = h.text.chars().take(limit).collect();
        let prefix = if capped {
            "Held back (over your daily limit): "
        } else {
            "Held: "
        };
        out.held.push(format!("{prefix}{short}"));
    }

    for d in stick_knowledge::people::due(store, now + 86_400.0).iter().take(4) {
        let who = d.get("name").or_else(|| d.get("person")).and_then(Value::as_str).unwrap_or("someone");
        let what = d.get("text").and_then(Value::as_str).unwrap_or("");
        let what: String = what.chars().take(70).collect();
        out.due.push(format!("{who}: {what}"));
    }

    for (aid, summary) in open_approvals {
        let key = format!("approval_mentioned:{aid}");
        if store.kv_get(&key).ok().flatten().is_some() {
            continue;
        }
        let _ = store.kv_set(&key, "1");
        let short: String = summary.chars().take(60).collect();
        out.waiting.push(format!("{short} - approve or deny"));
    }

    for t in store.recent_tasks(20).unwrap_or_default() {
        if matches!(t.status.as_str(), "failed" | "error") {
            let short: String = t.title.chars().take(60).collect();
            out.failed.push(format!("Failed: {short} - say retry or drop"));
        }
    }
    out
}

pub fn render(sec: &BriefSections, cap: usize) -> String {
    let groups: [(&str, &[String]); 6] = [
        ("Carrying", &sec.carrying),
        ("Today", &sec.today),
        ("Come back to", &sec.due),
        ("Held overnight", &sec.held),
        ("Waiting on you", &sec.waiting),
        ("Needs a decision", &sec.failed),
    ];
    let mut lines = Vec::new();
    for (head, items) in groups {
        if items.is_empty() {
            continue;
        }
        lines.push(format!("{head}:"));
        for item in items {
            lines.push(format!("- {item}"));
        }
    }
    if lines.is_empty() {
        return String::new();
    }
    let full = lines.join("\n");
    if full.chars().count() <= cap {
        return full;
    }
    let mut kept = Vec::new();
    let mut used = 0usize;
    let budget = cap.saturating_sub(40);
    for line in &lines {
        let len = line.chars().count() + 1;
        if used + len > budget {
            break;
        }
        kept.push(line.clone());
        used += len;
    }
    let left = lines.len() - kept.len();
    kept.push(format!(
        "...and {left} more line{}.",
        if left == 1 { "" } else { "s" }
    ));
    kept.join("\n")
}

pub fn build(
    store: &dyn Store,
    tz_name: &str,
    open_approvals: &[(String, String)],
    now: f64,
) -> String {
    render(&collect_sections(store, tz_name, open_approvals, now), CAP)
}
