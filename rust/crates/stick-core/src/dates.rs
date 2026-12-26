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

    if low == "in half an hour" || low == "half an hour" {
        return Some(ParsedWhen::Once(now_unix + 1800.0));
    }

    parse_when_words(&low, now_unix, &zone)
}

const DAY_NAMES: [(&str, &str); 7] = [
    ("sunday", "sun"), ("monday", "mon"), ("tuesday", "tue"), ("wednesday", "wed"),
    ("thursday", "thu"), ("friday", "fri"), ("saturday", "sat"),
];
const MONTH_NAMES: [(&str, &str); 12] = [
    ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may", "may"),
    ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep"),
    ("october", "oct"), ("november", "nov"), ("december", "dec"),
];

/// The ways people say a time, in any order: "tomorrow 9am", "7pm",
/// "friday at 5pm", "every weekday at 9:00", "3 jan at 10am",
/// "2027-01-03 09:00". Any word it does not know means it does not guess.
fn parse_when_words(low: &str, now: f64, zone: &tz::Zone) -> Option<ParsedWhen> {
    let text = low
        .replace("a.m.", "am")
        .replace("p.m.", "pm")
        .replace("everyday", "every day")
        .replace("week day", "weekday")
        .replace("day after tomorrow", "overmorrow");
    let mut words: Vec<String> = Vec::new();
    for raw in text.split(|c: char| c.is_whitespace() || c == ',') {
        let w = raw.trim_end_matches(['.', '!', '?']);
        match (w, words.last_mut()) {
            ("", _) => {}
            ("am" | "pm", Some(prev)) if parse_clock_hm(prev).is_some() => prev.push_str(w),
            _ => words.push(w.to_string()),
        }
    }

    let (mut clock, mut marked, mut at) = (None, false, false);
    let (mut every, mut any_day, mut next) = (false, false, false);
    let (mut late, mut early) = (false, false);
    let mut offset: Option<i64> = None;
    let mut days: Vec<u32> = Vec::new();
    let (mut month, mut mday, mut year) = (None, None, None);
    for w in &words {
        let w = w.as_str();
        let single = w.strip_suffix('s').unwrap_or(w);
        let named_day = DAY_NAMES.iter().position(|(a, b)| w == *a || w == *b || single == *a);
        let named_month = MONTH_NAMES.iter().position(|(a, b)| w == *a || w == *b);
        if let Some(d) = named_day {
            days.push(d as u32);
            every |= w.ends_with("days");
        } else if let Some(m) = named_month {
            month = Some(m as u32 + 1);
        } else if let Some((y, m, d)) = parse_iso_date(w) {
            (year, month, mday) = (Some(y), Some(m), Some(d));
        } else if let Some(d) = ["st", "nd", "rd", "th"]
            .iter()
            .find_map(|s| w.strip_suffix(s))
            .and_then(|n| n.parse::<u32>().ok())
        {
            mday = Some(d);
        } else if let Some(y) = w
            .parse::<i64>()
            .ok()
            .filter(|y| w.len() == 4 && (2000..=2100).contains(y) && !at && (month.is_some() || mday.is_some()))
        {
            // "15 January 2027": a year, not twenty past eight
            year = Some(y);
        } else if let Some(d) = w.parse::<u32>().ok().filter(|d| (24..=31).contains(d)) {
            mday = Some(d);
        } else if w == "noon" || w == "midday" || w == "midnight" {
            clock = match clock {
                None => Some((if w == "midnight" { 0 } else { 12 }, 0)),
                Some(_) => return None,
            };
            marked = true;
        } else if let Some(hm) = parse_clock_hm(w) {
            let is_marked = w.ends_with("am") || w.ends_with("pm") || w.contains(':');
            if !is_marked && !at && mday.is_none() {
                // a bare number beside a month is the day of it
                mday = Some(w.parse().ok()?);
            } else if clock.is_some() {
                return None;
            } else {
                clock = Some(hm);
                marked = is_marked;
            }
        } else {
            match w {
                "at" | "on" | "of" | "the" | "and" | "this" | "coming" | "in" => {}
                "every" | "each" => every = true,
                "next" => next = true,
                "day" => any_day = true,
                "daily" => (every, any_day) = (true, true),
                "weekday" | "weekdays" => {
                    days.extend([1, 2, 3, 4, 5]);
                    every = true;
                }
                "weekend" | "weekends" if every || w == "weekends" => {
                    days.extend([0, 6]);
                    every = true;
                }
                "today" => offset = Some(0),
                "tonight" => (offset, late) = (Some(0), true),
                "tomorrow" | "tmrw" => offset = Some(1),
                "overmorrow" => offset = Some(2),
                "morning" => early = true,
                "afternoon" | "evening" | "night" => late = true,
                _ => return None,
            }
        }
        at = w == "at";
    }

    let (mut hh, mm) = clock?;
    let has_ampm = words.iter().any(|w| w.ends_with("am") || w.ends_with("pm"));
    if late && !has_ampm && hh < 12 {
        if hh < 5 {
            return None;
        }
        hh += 12;
    }

    if every {
        if month.is_some() || mday.is_some() || offset.is_some() {
            return None;
        }
        days.sort_unstable();
        days.dedup();
        let dow = match days.as_slice() {
            [] if any_day || early || late => "*".to_string(),
            [] => return None,
            [1, 2, 3, 4, 5] => "1-5".to_string(),
            some => some.iter().map(u32::to_string).collect::<Vec<_>>().join(","),
        };
        return Some(ParsedWhen::Cron(format!("{mm} {hh} * * {dow}")));
    }

    let today = zone.local_datetime(now);
    let base = days_from_civil(today.year, today.month, today.day);
    let at_day = |day: i64| {
        let (y, m, d) = civil_from_days(day);
        zone.to_unix(y, m, d, hh, mm, 0)
    };
    if month.is_some() || mday.is_some() {
        let (m, d) = (month?, mday?);
        let mut y = year.unwrap_or(today.year);
        if year.is_none() && at_day(days_from_civil(y, m, d)) <= now {
            y += 1;
        }
        if d == 0 || d > days_in_month(y, m) {
            return None;
        }
        return Some(ParsedWhen::Once(at_day(days_from_civil(y, m, d))));
    }
    if let Some(&want) = days.first() {
        if days.len() > 1 || offset.is_some() {
            return None;
        }
        let mut ahead = i64::from((want + 7 - weekday_sun0(today.year, today.month, today.day)) % 7);
        if ahead == 0 && (next || at_day(base) <= now) {
            ahead = 7;
        }
        return Some(ParsedWhen::Once(at_day(base + ahead)));
    }
    if next || any_day {
        return None;
    }
    match offset {
        Some(n) => Some(ParsedWhen::Once(at_day(base + n))),
        // A bare "7" could be either half of the day: not guessed.
        None if !marked && !late && !early => None,
        None => Some(ParsedWhen::Once(at_day(if at_day(base) > now { base } else { base + 1 }))),
    }
}

fn parse_iso_date(w: &str) -> Option<(i64, u32, u32)> {
    let mut it = w.split('-');
    let (y, m, d) = (it.next()?, it.next()?, it.next()?);
    if y.len() != 4 || it.next().is_some() {
        return None;
    }
    let (y, m, d) = (y.parse().ok()?, m.parse().ok()?, d.parse().ok()?);
    ((1..=12).contains(&m) && d >= 1 && d <= days_in_month(y, m)).then_some((y, m, d))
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

    #[test]
    fn parses_the_ways_people_say_a_time() {
        // 2026-12-26 10:00 UTC, a Saturday.
        let now = 1_798_279_200.0;
        let day = |n: i64, h: u32, m: u32| {
            Some(ParsedWhen::Once(now + (n * 86_400) as f64 + (i64::from(h * 3600 + m * 60) - 36_000) as f64))
        };
        for (words, want) in [
            ("7pm", day(0, 19, 0)),
            ("at 7 pm", day(0, 19, 0)),
            ("9am", day(1, 9, 0)),
            ("tomorrow 9am", day(1, 9, 0)),
            ("9am tomorrow", day(1, 9, 0)),
            ("tomorrow evening at 7", day(1, 19, 0)),
            ("tonight at 9", day(0, 21, 0)),
            ("day after tomorrow at noon", day(2, 12, 0)),
            ("friday at 5pm", day(6, 17, 0)),
            ("on saturday at 5pm", day(0, 17, 0)),
            ("next saturday at 5pm", day(7, 17, 0)),
            ("2026-12-28 18:00", day(2, 18, 0)),
            ("28 december at 6pm", day(2, 18, 0)),
            ("dec 28th at 6pm", day(2, 18, 0)),
        ] {
            assert_eq!(parse_when_simple(words, now, "UTC"), want, "{words}");
        }
        for (words, cron) in [
            ("every weekday at 9am", "0 9 * * 1-5"),
            ("weekdays at 09:00", "0 9 * * 1-5"),
            ("every monday at 10am", "0 10 * * 1"),
            ("every monday and thursday at 9:30am", "30 9 * * 1,4"),
            ("every weekend at 11am", "0 11 * * 0,6"),
            ("every night at 10", "0 22 * * *"),
            ("everyday at 8am", "0 8 * * *"),
        ] {
            assert_eq!(parse_when_simple(words, now, "UTC"), Some(ParsedWhen::Cron(cron.to_string())), "{words}");
        }
        for words in ["7", "at 7", "tomorrow", "sometime next week", "every 9am", "lunch at 1pm with Ravi"] {
            assert_eq!(parse_when_simple(words, now, "UTC"), None, "{words}");
        }
    }
}

#[cfg(test)]
mod year_tests {
    use super::*;

    #[test]
    fn a_year_beside_a_date_is_a_year() {
        let now = 1_798_268_000.0;
        let want = parse_when_simple("2027-01-15 at 9am", now, "UTC");
        assert!(matches!(want, Some(ParsedWhen::Once(_))));
        for said in ["15 January 2027 at 9am", "january 15, 2027 at 9am", "15 jan at 9am"] {
            assert_eq!(parse_when_simple(said, now, "UTC"), want, "{said}");
        }
    }
}
