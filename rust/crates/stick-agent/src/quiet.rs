//! Quiet hours gate for autonomous messages matching `backend/stick/quiet.py`.
//!
//! Never held: `"reminder"` (the owner chose the time) and `"answer"` (a reply
//! to his own message). Urgent kinds (`"failure"`, `"money"`, `"safety"`) or
//! urgent wording break quiet hours and explain why.

use stick_core::tz::{self, TzError};
use stick_core::HeldMessageRow;

pub const URGENT_KINDS: &[&str] = &["failure", "money", "safety"];
pub const NEVER_HELD: &[&str] = &["reminder", "answer"];

const URGENT_WORDS: &[&str] = &[
    "fail", "failed", "failure", "error", "broke", "broken", "down", "expired",
    "unauthorized", "unauthorised", "suspicious", "breach", "password", "leak",
    "charged", "declined", "overdraft", "refund", "money", "urgent", "emergency",
    "asap", "immediately", "hospital", "accident",
];

const URGENT_PHRASES: &[&str] = &[
    "could not", "couldn't", "did not run", "did not finish", "payment failed",
    "payment declined", "right now",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HoldDecision {
    Send,
    Hold,
}

/// `(start_hour, end_hour)` in owner local time, or `None` when disabled.
pub fn window(start: u8, end: u8) -> Option<(u8, u8)> {
    if start == end || start > 23 || end > 23 {
        None
    } else {
        Some((start, end))
    }
}

pub fn in_window(hour: u8, win: Option<(u8, u8)>) -> bool {
    let Some((start, end)) = win else {
        return false;
    };
    if start > end {
        hour >= start || hour < end
    } else {
        hour >= start && hour < end
    }
}

pub fn is_urgent(text: &str, kind: &str) -> bool {
    let k = kind.trim().to_ascii_lowercase();
    if URGENT_KINDS.contains(&k.as_str()) {
        return true;
    }
    let low = text.to_ascii_lowercase();
    if URGENT_PHRASES.iter().any(|p| low.contains(p)) {
        return true;
    }
    if low.contains('₹') {
        return true;
    }
    for tok in low.split(|c: char| !c.is_alphanumeric()) {
        if tok.is_empty() {
            continue;
        }
        if URGENT_WORDS.contains(&tok) {
            return true;
        }
    }
    // Check "rupee(s) <digit>"
    let words: Vec<&str> = low
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .collect();
    for pair in words.windows(2) {
        if matches!(pair[0], "rupee" | "rupees")
            && pair[1].chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false)
        {
            return true;
        }
    }
    false
}

/// Single decision point for all autonomous messages.
pub fn hold(text: &str, kind: &str, hour: u8, win: Option<(u8, u8)>) -> HoldDecision {
    let k = kind.trim().to_ascii_lowercase();
    if NEVER_HELD.contains(&k.as_str()) {
        return HoldDecision::Send;
    }
    if !in_window(hour, win) {
        return HoldDecision::Send;
    }
    if is_urgent(text, kind) {
        return HoldDecision::Send;
    }
    HoldDecision::Hold
}

/// True when today's unprompted messages have reached the owner's ceiling.
/// Cap 0 means no ceiling; replies/reminders and urgent messages bypass it.
pub fn over_cap(n: usize, cap: usize, text: &str, kind: &str) -> bool {
    if cap == 0 {
        return false;
    }
    let k = kind.trim().to_ascii_lowercase();
    // The daily brief is where held messages are read, so it is never one.
    if NEVER_HELD.contains(&k.as_str()) || k == "brief" {
        return false;
    }
    !is_urgent(text, kind) && n >= cap
}

pub fn why_now(text: &str, kind: &str) -> String {
    let k = kind.trim().to_ascii_lowercase();
    let what = match k.as_str() {
        "failure" => "something you were waiting on failed",
        "money" => "it is about money",
        "safety" => "it is a safety matter",
        _ if is_urgent(text, kind) => "it reads as something that could not wait",
        _ => "it could not wait",
    };
    format!("(Sent during your quiet hours because {what}.)")
}

pub fn morning_line(held: &[HeldMessageRow]) -> String {
    let n = held.len();
    let why = if held.iter().any(|item| item.kind == "capped") {
        "Held back earlier"
    } else {
        "Held while you were asleep"
    };
    let head = if n > 1 {
        format!("{why} ({n}):")
    } else {
        format!("{why}:")
    };
    let mut lines = vec![head];
    for (i, item) in held.iter().enumerate() {
        let collapsed = item.text.split_whitespace().collect::<Vec<_>>().join(" ");
        if n > 1 {
            lines.push(format!("{}. {collapsed}", i + 1));
        } else {
            lines.push(collapsed);
        }
    }
    lines.join("\n")
}

/// Explicit clock + zone lookup: refuses missing clock rather than silently
/// reading the box's OS wall clock.
pub fn local_hour(tz_name: &str, now_unix: Option<f64>) -> Result<u8, TzError> {
    let ts = now_unix.ok_or_else(|| TzError::InvalidName("missing explicit clock".to_string()))?;
    tz::hour_in(tz_name, ts)
}

#[cfg(test)]
mod cap_tests {
    use super::*;

    #[test]
    fn over_cap_respects_exemptions_and_morning_heading() {
        assert!(!over_cap(5, 0, "hello", "task"));
        assert!(over_cap(3, 3, "weekly summary", "task"));
        assert!(!over_cap(3, 3, "payment failed", "task"));
        assert!(!over_cap(3, 3, "call dentist", "reminder"));
        assert!(!over_cap(3, 3, "reply", "answer"));
        let rows = vec![HeldMessageRow {
            id: 1,
            ts: 0.0,
            text: "digest".to_string(),
            reply_to: None,
            kind: "capped".to_string(),
        }];
        assert!(morning_line(&rows).starts_with("Held back earlier:"));
    }
}
