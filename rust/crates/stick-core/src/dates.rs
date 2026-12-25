//! Shared Gregorian calendar arithmetic, short durations, and plain-word
//! schedule/reminder time parsing without external date crates.

use crate::tz;

/// Howard Hinnant's public-domain Gregorian date conversion from Unix day count.
pub fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (y, m as u32, d as u32)
}

/// Howard Hinnant's inverse conversion from `(year, month 1..=12, day 1..=31)`
/// to Unix days since `1970-01-01`.
pub fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = y - i64::from(m <= 2);
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = m as u64;
    let d = d as u64;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + (doe as i64) - 719_468
}

pub fn is_leap_year(y: i64) -> bool {
    (y % 4 == 0 && y % 100 != 0) || y % 400 == 0
}

pub fn days_in_month(y: i64, m: u32) -> u32 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap_year(y) => 29,
        2 => 28,
        _ => 30,
    }
}

/// Day of week with Sunday = 0 .. Saturday = 6 (cron convention).
pub fn weekday_sun0(y: i64, m: u32, d: u32) -> u32 {
    (days_from_civil(y, m, d) + 4).rem_euclid(7) as u32
}

/// Add `months` calendar months, clamping the day to the target month's length.
pub fn add_months(y: i64, m: u32, d: u32, months: i32) -> (i64, u32, u32) {
    let total = y * 12 + (m as i64 - 1) + (months as i64);
    let ny = total.div_euclid(12);
    let nm = (total.rem_euclid(12) + 1) as u32;
    let nd = d.min(days_in_month(ny, nm));
    (ny, nm, nd)
}

/// Shortest duration string that never prints a zero unit (`45s`, `30min`, `2h`, `3d`).
pub fn dur(seconds: f64) -> String {
    let s = if seconds.is_finite() {
        seconds.max(0.0)
    } else {
        0.0
    };
    if s < 60.0 {
        format!("{}s", (s.round() as i64).max(1))
    } else if s < 3600.0 {
        format!("{}min", (s / 60.0).floor() as i64)
    } else if s < 86_400.0 {
        format!("{}h", (s / 3600.0).floor() as i64)
    } else {
        format!("{}d", (s / 86_400.0).floor() as i64)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum ParsedWhen {
    Once(f64),
    Every(u64),
    Cron(String),
}

/// Parse plain-word reminder/schedule expressions (`"every day at 8am"`,
/// `"every 30 minutes"`, `"in 2 hours"`, `"tomorrow at 9:30"`, `"daily at 07:30"`).
pub fn parse_when_simple(text: &str, now_unix: f64, tz_name: &str) -> Option<ParsedWhen> {
    let low = text.trim().to_ascii_lowercase();
    if low.is_empty() {
        return None;
    }

    // "every day at 8am", "each day at 07:30", "daily at 9pm"
    for prefix in ["every day at ", "each day at ", "daily at ", "daily "] {
        if let Some(rest) = low.strip_prefix(prefix) {
            if let Some((hh, mm)) = parse_clock_hm(rest.trim()) {
                return Some(ParsedWhen::Cron(format!("{mm} {hh} * * *")));
            }
        }
    }

    // "every N minutes/hours/days"
    if let Some(rest) = low.strip_prefix("every ") {
        let parts: Vec<&str> = rest.split_whitespace().collect();
        if let Some(secs) = parse_interval_tokens(&parts) {
            return Some(ParsedWhen::Every(secs));
        }
    }

    // "in N minutes/hours/days"
    if let Some(rest) = low.strip_prefix("in ") {
        let parts: Vec<&str> = rest.split_whitespace().collect();
        if let Some(secs) = parse_interval_tokens(&parts) {
            return Some(ParsedWhen::Once(now_unix + secs as f64));
        }
    }

    // "tomorrow at 9am" / "today at 5:30pm"
    let zone = tz::resolve_zone(tz_name).unwrap_or_else(|_| tz::Zone::utc());
    for (word, day_add) in [("tomorrow at ", 1i64), ("tmrw at ", 1i64), ("today at ", 0i64)] {
        if let Some(rest) = low.strip_prefix(word) {
            if let Some((hh, mm)) = parse_clock_hm(rest.trim()) {
                let ldt = zone.local_datetime(now_unix);
                let base_days = days_from_civil(ldt.year, ldt.month, ldt.day) + day_add;
                let (y, m, d) = civil_from_days(base_days);
                return Some(ParsedWhen::Once(zone.to_unix(y, m, d, hh, mm, 0)));
            }
        }
    }

    None
}

fn parse_interval_tokens(parts: &[&str]) -> Option<u64> {
    if parts.is_empty() {
        return None;
    }
    let (n, unit) = if parts.len() == 1 {
        let u = parts[0];
        if matches!(u, "minute" | "min" | "hour" | "hr" | "day") {
            (1u64, u)
        } else {
            return None;
        }
    } else {
        let n = parse_small_num(parts[0])?;
        if n == 0 {
            return None;
        }
        (n, parts[1])
    };
    let mult = match unit.trim_end_matches('s') {
        "second" | "sec" => 1u64,
        "minute" | "min" => 60,
        "hour" | "hr" => 3600,
        "day" => 86_400,
        "week" => 7 * 86_400,
        _ => return None,
    };
    Some(n.saturating_mul(mult))
}

fn parse_small_num(tok: &str) -> Option<u64> {
    if let Ok(n) = tok.parse::<u64>() {
        return Some(n);
    }
    match tok {
        "a" | "an" | "one" => Some(1),
        "two" => Some(2),
        "three" => Some(3),
        "four" => Some(4),
        "five" => Some(5),
        "six" => Some(6),
        "seven" => Some(7),
        "eight" => Some(8),
        "nine" => Some(9),
        "ten" => Some(10),
        "twelve" => Some(12),
        "fourteen" => Some(14),
        "thirty" => Some(30),
        _ => None,
    }
}

/// Parse `"8am"`, `"8:30pm"`, `"07:30"`, `"17:00"` into `(hour 0..=23, min 0..=59)`.
pub fn parse_clock_hm(s: &str) -> Option<(u32, u32)> {
    let trimmed = s.trim().to_ascii_lowercase();
    let (core, ampm) = if let Some(c) = trimmed.strip_suffix("am") {
        (c.trim(), Some(false))
    } else if let Some(c) = trimmed.strip_suffix("pm") {
        (c.trim(), Some(true))
    } else {
        (trimmed.as_str(), None)
    };
    let (h_str, m_str) = match core.split_once(':') {
        Some((h, m)) => (h.trim(), m.trim()),
        None => (core, "0"),
    };
    let mut hh = h_str.parse::<u32>().ok()?;
    let mm = m_str.parse::<u32>().ok()?;
    if mm > 59 {
        return None;
    }
    match ampm {
        Some(false) => {
            if !(1..=12).contains(&hh) {
                return None;
            }
            if hh == 12 {
                hh = 0;
            }
        }
        Some(true) => {
            if !(1..=12).contains(&hh) {
                return None;
            }
            if hh != 12 {
                hh += 12;
            }
        }
        None => {
            if hh > 23 {
                return None;
            }
        }
    }
    Some((hh, mm))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn civil_roundtrip_and_weekday_and_dur() {
        // 2026-12-25 is a Friday (5 in Sun=0 convention).
        let days = days_from_civil(2026, 12, 25);
        assert_eq!(civil_from_days(days), (2026, 12, 25));
        assert_eq!(weekday_sun0(2026, 12, 25), 5);
        assert_eq!(weekday_sun0(1970, 1, 1), 4);
        assert_eq!(days_in_month(2024, 2), 29);
        assert_eq!(days_in_month(2026, 2), 28);
        assert_eq!(add_months(2026, 1, 31, 1), (2026, 2, 28));
        assert_eq!(dur(0.0), "1s");
        assert_eq!(dur(45.0), "45s");
        assert_eq!(dur(1800.0), "30min");
        assert_eq!(dur(7200.0), "2h");
        assert_eq!(dur(3.0 * 86_400.0), "3d");
    }

    #[test]
    fn parses_plain_word_schedules_and_reminders() {
        assert_eq!(
            parse_when_simple("every day at 8am", 0.0, "UTC"),
            Some(ParsedWhen::Cron("0 8 * * *".to_string()))
        );
        assert_eq!(
            parse_when_simple("daily at 7:30pm", 0.0, "UTC"),
            Some(ParsedWhen::Cron("30 19 * * *".to_string()))
        );
        assert_eq!(
            parse_when_simple("every 30 minutes", 0.0, "UTC"),
            Some(ParsedWhen::Every(1800))
        );
        assert_eq!(
            parse_when_simple("in 2 hours", 1000.0, "UTC"),
            Some(ParsedWhen::Once(8200.0))
        );
    }
}
