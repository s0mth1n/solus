//! Downtime calculation, catch-up window constants, and plain boot/schedule
//! lines matching `backend/stick/backonline.py`.

pub const LONG_OUTAGE_S: f64 = 6.0 * 3600.0;
pub const MANY_MESSAGES: usize = 4;
pub const CATCHUP_WINDOW_S: f64 = 24.0 * 3600.0;
pub const MAX_GAP_S: f64 = 10.0 * 365.0 * 24.0 * 3600.0;
pub const PULSE_S: f64 = 20.0;

pub fn valid_pulse(raw: Option<&str>, now: f64) -> Option<f64> {
    let v: f64 = raw?.trim().parse().ok()?;
    if !v.is_finite() || v <= 1e9 || v > now + 60.0 {
        return None;
    }
    Some(v)
}

pub fn gap_reason(raw: Option<&str>, now: f64) -> &'static str {
    let Some(s) = raw else {
        return "unreadable";
    };
    let Ok(v) = s.trim().parse::<f64>() else {
        return "unreadable";
    };
    if !v.is_finite() || v <= 0.0 {
        return "unreadable";
    }
    if v <= 1e9 {
        return "implausible";
    }
    if v > now + 60.0 {
        return "future";
    }
    if now - v > MAX_GAP_S {
        return "implausible";
    }
    ""
}

pub fn gap_since(raw: Option<&str>, now: f64) -> Option<f64> {
    let v = valid_pulse(raw, now)?;
    let gap = now - v;
    if gap < 0.0 || gap > MAX_GAP_S {
        None
    } else {
        Some(gap)
    }
}

/// Exact `(gap, gap)` after a clean stop; `[gap - period, gap]` range after a kill.
pub fn downtime(
    prev_exit: &str,
    last_pulse: Option<&str>,
    clean_ts: Option<&str>,
    now: f64,
    period: f64,
) -> Option<(f64, f64)> {
    if prev_exit == "clean" {
        if let Some(c) = valid_pulse(clean_ts, now) {
            let gap = (now - c).max(0.0);
            if gap <= MAX_GAP_S {
                return Some((gap, gap));
            }
        }
    }
    let gap = gap_since(last_pulse, now)?;
    if prev_exit == "killed" {
        Some(((gap - period).max(0.0), gap))
    } else {
        Some((gap, gap))
    }
}

pub fn phrase(seconds: f64) -> String {
    let s = seconds.max(0.0) as i64;
    if s < 90 {
        format!("{s} seconds")
    } else if s < 3600 {
        format!("{} minutes", s / 60)
    } else if s < 86_400 {
        let h = s / 3600;
        let m = (s % 3600) / 60;
        if m > 0 {
            format!("{h} hours {m} minutes")
        } else {
            format!("{h} hours")
        }
    } else {
        let d = s / 86_400;
        let h = (s % 86_400) / 3600;
        if h > 0 {
            format!("{d} days {h} hours")
        } else {
            format!("{d} days")
        }
    }
}

pub fn down_words(least: f64, most: f64) -> String {
    let lo = least.max(0.0) as i64;
    let hi = most.max(0.0) as i64;
    if lo == hi || (hi - lo) * 10 < hi {
        return phrase(hi as f64);
    }
    if hi < 60 {
        return format!("under a minute (between {lo} and {hi} seconds)");
    }
    if hi < 90 {
        return format!("between {lo} and {hi} seconds");
    }
    let pl = phrase(lo as f64);
    let ph = phrase(hi as f64);
    if pl == ph {
        ph
    } else {
        format!("between {pl} and {ph}")
    }
}

fn count_noun(n: usize, one: &str, many: &str) -> String {
    if n == 1 {
        format!("1 {one}")
    } else {
        format!("{n} {many}")
    }
}

pub fn boot_line(
    down_s: f64,
    messages: &[String],
    schedules: &[String],
    tasks: &[String],
    cause: &str,
    down_override: &str,
) -> String {
    let mut head = if down_s > 0.0 {
        let d = if down_override.is_empty() {
            phrase(down_s)
        } else {
            down_override.to_string()
        };
        format!("I was down for {d}.")
    } else {
        "I was away, and the record carries no readable time to say how long.".to_string()
    };
    if !cause.trim().is_empty() {
        head = format!("{} {head}", cause.trim());
    }
    let long = down_s >= LONG_OUTAGE_S;
    let mut parts = Vec::new();
    if !messages.is_empty() {
        if long || messages.len() > MANY_MESSAGES {
            parts.push(format!(
                "{} while I was away; I am answering them in order now",
                count_noun(messages.len(), "message arrived", "messages arrived")
            ));
        } else {
            let named = messages
                .iter()
                .take(3)
                .map(|m| format!("\"{}\"", m.chars().take(60).collect::<String>()))
                .collect::<Vec<_>>()
                .join("; ");
            parts.push(format!(
                "{} ({named}); I am answering them in order now",
                count_noun(messages.len(), "message arrived", "messages arrived")
            ));
        }
    }
    if !schedules.is_empty() {
        if long || schedules.len() > MANY_MESSAGES {
            parts.push(format!(
                "{} while I was away",
                count_noun(schedules.len(), "schedule came due", "schedules came due")
            ));
        } else {
            let named = schedules
                .iter()
                .take(3)
                .map(|s| s.chars().take(60).collect::<String>())
                .collect::<Vec<_>>()
                .join("; ");
            parts.push(format!(
                "{} ({named})",
                count_noun(schedules.len(), "schedule came due", "schedules came due")
            ));
        }
    }
    if !tasks.is_empty() {
        if long || tasks.len() > MANY_MESSAGES {
            parts.push(count_noun(
                tasks.len(),
                "task was cut off",
                "tasks were cut off",
            ));
        } else {
            let named = tasks
                .iter()
                .take(3)
                .map(|t| format!("\"{}\"", t.chars().take(50).collect::<String>()))
                .collect::<Vec<_>>()
                .join("; ");
            parts.push(format!(
                "{} ({named})",
                count_noun(tasks.len(), "task was cut off", "tasks were cut off")
            ));
        }
    }
    if parts.is_empty() {
        format!("{head} Nothing came in while I was away.")
    } else {
        format!("{head} {}.", parts.join("; "))
    }
}

pub fn late_line(what: &str, when: &str) -> String {
    let w: String = what.chars().take(60).collect();
    format!("The {when} run of \"{w}\" was due while I was down; I am running it now, late.")
}

pub fn held_line(what: &str, when: &str, until: &str) -> String {
    let w: String = what.chars().take(60).collect();
    format!("The {when} run of \"{w}\" fell in your quiet hours, so I held it until {until}.")
}

pub fn held_down_line(what: &str, when: &str, until: &str) -> String {
    let w: String = what.chars().take(60).collect();
    format!(
        "The {when} run of \"{w}\" was due while I was down and fell in your quiet hours, so I held it until {until}."
    )
}

pub fn missed_line(what: &str, when: &str, nxt: &str, n: usize) -> String {
    let w: String = what.chars().take(60).collect();
    let head = format!("The {when} run of \"{w}\" was missed while I was down and is too old to run now; ");
    if n > 1 {
        format!("{head}{n} of its runs went by, so I am picking up at {nxt}.")
    } else {
        format!("{head}next at {nxt}.")
    }
}
