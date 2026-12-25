//! Relative-date arithmetic in code: the dates a message names, worked out
//! once, so the model copies them instead of counting.
//!
//! Ported from `backend/stick/dates.py`. Convention: "next <weekday>" and
//! "<weekday>" / "this <weekday>" are the first such day after today (today
//! counts only for "this"/bare when it is that weekday); "last <weekday>" is
//! the most recent before today.
//!
//! The Hinglish half is ported in Latin script. The Python module reads
//! Devanagari through `translit.to_latin`; this crate has no transliterator
//! yet, so Devanagari day and clock words are not read here (see NOTES.md).

use chrono::{Datelike, NaiveDate, Weekday};
use regex::Regex;
use std::sync::OnceLock;

const WEEKDAYS: [&str; 7] = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
];

const MONTHS: [&str; 12] = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
];

fn month_number(name: &str) -> Option<u32> {
    let lower = name.to_lowercase();
    if let Some(i) = MONTHS.iter().position(|m| *m == lower) {
        return Some(i as u32 + 1);
    }
    if lower == "sept" {
        return Some(9);
    }
    MONTHS
        .iter()
        .position(|m| m[..3] == lower)
        .map(|i| i as u32 + 1)
}

fn number_word(s: &str) -> Option<i64> {
    if let Ok(n) = s.parse::<i64>() {
        return Some(n);
    }
    Some(match s {
        "a" | "an" | "one" => 1,
        "two" => 2,
        "three" => 3,
        "four" => 4,
        "five" => 5,
        "six" => 6,
        "seven" => 7,
        "eight" => 8,
        "nine" => 9,
        "ten" => 10,
        "twelve" => 12,
        "fourteen" => 14,
        _ => return None,
    })
}

const HI_DAY: [(&str, i64); 5] = [
    ("aaj", 0),
    ("aj", 0),
    ("kal", 1),
    ("parso", 2),
    ("parason", 2),
];

const HI_PART: [(&str, &str); 6] = [
    ("subah", "morning"),
    ("dopahar", "afternoon"),
    ("sham", "evening"),
    ("shaam", "evening"),
    ("rat", "night"),
    ("raat", "night"),
];

const HI_NUM: [(&str, u32); 19] = [
    ("ek", 1),
    ("do", 2),
    ("tin", 3),
    ("teen", 3),
    ("car", 4),
    ("char", 4),
    ("chaar", 4),
    ("pac", 5),
    ("panc", 5),
    ("panch", 5),
    ("paanch", 5),
    ("chhah", 6),
    ("chhe", 6),
    ("chhey", 6),
    ("sat", 7),
    ("saat", 7),
    ("aath", 8),
    ("nau", 9),
    ("das", 10),
];

fn hi_num(word: &str) -> Option<u32> {
    if let Ok(n) = word.parse::<u32>() {
        return Some(n);
    }
    if word == "gyarah" {
        return Some(11);
    }
    if word == "barah" {
        return Some(12);
    }
    HI_NUM
        .iter()
        .find(|(w, _)| *w == word)
        .map(|(_, n)| *n)
}

fn part_hour(part: &str) -> u32 {
    match part {
        "morning" => 9,
        "afternoon" => 14,
        "evening" => 18,
        _ => 21,
    }
}

/// His message in the Latin letters the vocabulary is written in.
///
/// The Python module transliterates Devanagari first; there is no
/// transliterator here, so Devanagari passes through unchanged and cannot
/// match the Latin vocabulary.
pub fn in_latin(text: &str) -> String {
    text.replace('~', "").to_lowercase()
}

fn word_in(text: &str, word: &str) -> bool {
    let re = Regex::new(&format!(r"\b{}\b", regex::escape(word))).unwrap();
    re.is_match(text)
}

/// (hour, minute) for a Hinglish clock in the text, or None.
pub fn clock(text: &str) -> Option<(u32, u32)> {
    static BAJE: OnceLock<Regex> = OnceLock::new();
    let t = in_latin(text);
    let mut part: Option<&str> = None;
    for (w, name) in HI_PART {
        if word_in(&t, w) {
            part = Some(name);
            break;
        }
    }
    let baje = BAJE.get_or_init(|| Regex::new(r"\b([a-z]+|\d{1,2})\s*baje\b").unwrap());
    let Some(c) = baje.captures(&t) else {
        return part.map(|p| (part_hour(p), 0));
    };
    let word = &c[1];
    let mut hour = match hi_num(word) {
        Some(h) => h,
        None => return None,
    };
    if !(1..=12).contains(&hour) {
        return None;
    }
    if let Some(part) = part {
        match part {
            "morning" => hour %= 12,
            "night" if hour <= 4 => hour %= 12,
            _ if hour < 12 => hour += 12,
            _ => {}
        }
    } else if hour <= 4 {
        hour += 12;
    }
    Some((hour % 24, 0))
}

/// (day, hour, minute) for a Hinglish day and clock phrase, or None.
pub fn when(text: &str, today: NaiveDate) -> Option<(Option<NaiveDate>, Option<u32>, Option<u32>)> {
    let t = in_latin(text);
    let mut day = None;
    for (w, k) in HI_DAY {
        if word_in(&t, w) {
            day = Some(today + chrono::Duration::days(k));
            break;
        }
    }
    let c = clock(&t);
    if day.is_none() && c.is_none() {
        return None;
    }
    match c {
        None => Some((day, None, None)),
        Some((h, m)) => Some((day.or(Some(today)), Some(h), Some(m))),
    }
}

pub fn fmt(d: NaiveDate) -> String {
    format!("{} {}", d.format("%A"), d.format("%Y-%m-%d"))
}

fn add_months(d: NaiveDate, n: i64) -> Option<NaiveDate> {
    let total = d.month0() as i64 + n;
    let year = d.year() as i64 + total.div_euclid(12);
    let month = total.rem_euclid(12) as u32 + 1;
    let day = d.day();
    let mut day = day;
    loop {
        if let Some(out) = NaiveDate::from_ymd_opt(year as i32, month, day) {
            return Some(out);
        }
        if day <= 28 {
            return None;
        }
        day -= 1;
    }
}

fn weekday_on_or_after(today: NaiveDate, wd: Weekday, strict: bool) -> NaiveDate {
    let mut delta = (wd.num_days_from_monday() as i64
        - today.weekday().num_days_from_monday() as i64)
        .rem_euclid(7);
    if strict && delta == 0 {
        delta = 7;
    }
    today + chrono::Duration::days(delta)
}

fn month_day(today: NaiveDate, day: u32, mon: u32, year: Option<i32>) -> Option<NaiveDate> {
    if let Some(y) = year {
        return NaiveDate::from_ymd_opt(y, mon, day);
    }
    let d = NaiveDate::from_ymd_opt(today.year(), mon, day)?;
    if d >= today {
        Some(d)
    } else {
        NaiveDate::from_ymd_opt(today.year() + 1, mon, day)
    }
}

fn month_alternation() -> String {
    let mut names: Vec<&str> = MONTHS.to_vec();
    names.extend(["sept", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]);
    // Longest first, so "september" is not read as "sep".
    names.sort_by_key(|n| std::cmp::Reverse(n.len()));
    names.dedup();
    names.join("|")
}

/// [(phrase, date)] for the dates the text names, in order.
pub fn resolve(text: &str, today: NaiveDate) -> Vec<(String, NaiveDate)> {
    let t = in_latin(text);
    let mut out: Vec<(String, NaiveDate)> = Vec::new();
    let mut seen: Vec<String> = Vec::new();
    let mut add = |phrase: &str, d: Option<NaiveDate>| {
        if let Some(d) = d {
            let phrase = phrase.trim().to_string();
            if !seen.contains(&phrase) {
                seen.push(phrase.clone());
                out.push((phrase, d));
            }
        }
    };

    static EN_DAY: OnceLock<Regex> = OnceLock::new();
    let en_day = EN_DAY.get_or_init(|| {
        Regex::new(r"\b(day after tomorrow|tomorrow|tmrw|today|tonight|yesterday)\b").unwrap()
    });
    for c in en_day.captures_iter(&t) {
        let w = &c[1];
        let k = match w {
            "day after tomorrow" => 2,
            "tomorrow" | "tmrw" => 1,
            "yesterday" => -1,
            _ => 0,
        };
        add(w, Some(today + chrono::Duration::days(k)));
    }

    static HI: OnceLock<Regex> = OnceLock::new();
    let hi = HI.get_or_init(|| Regex::new(r"\b(aaj|aj|kal|parso|parason)\b").unwrap());
    for c in hi.captures_iter(&t) {
        let w = &c[1];
        let k = HI_DAY
            .iter()
            .find(|(n, _)| *n == w)
            .map(|(_, k)| *k)
            .unwrap_or(0);
        add(w, Some(today + chrono::Duration::days(k)));
    }

    static WD: OnceLock<Regex> = OnceLock::new();
    let wd = WD.get_or_init(|| {
        Regex::new(
            r"\b(next|this|last|coming)?\s*(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        )
        .unwrap()
    });
    for c in wd.captures_iter(&t) {
        let modifier = c.get(1).map(|m| m.as_str()).unwrap_or("");
        let name = &c[2];
        let wd_index = WEEKDAYS.iter().position(|w| *w == name).unwrap_or(0);
        let weekday = match wd_index {
            0 => Weekday::Mon,
            1 => Weekday::Tue,
            2 => Weekday::Wed,
            3 => Weekday::Thu,
            4 => Weekday::Fri,
            5 => Weekday::Sat,
            _ => Weekday::Sun,
        };
        let d = match modifier {
            "last" => {
                let back = (today.weekday().num_days_from_monday() as i64
                    - weekday.num_days_from_monday() as i64)
                    .rem_euclid(7);
                let back = if back == 0 { 7 } else { back };
                today - chrono::Duration::days(back)
            }
            "next" | "coming" => weekday_on_or_after(today, weekday, true),
            _ => weekday_on_or_after(today, weekday, false),
        };
        let phrase = if modifier.is_empty() {
            name.to_string()
        } else {
            format!("{modifier} {name}")
        };
        add(&phrase, Some(d));
    }

    static IN_N: OnceLock<Regex> = OnceLock::new();
    let in_n = IN_N.get_or_init(|| {
        Regex::new(
            r"\bin\s+(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fourteen)\s+(day|week|month)s?\b",
        )
        .unwrap()
    });
    for c in in_n.captures_iter(&t) {
        let Some(n) = number_word(&c[1]) else { continue };
        let unit = &c[2];
        let d = if unit == "month" {
            add_months(today, n)
        } else {
            Some(today + chrono::Duration::days(n * if unit == "week" { 7 } else { 1 }))
        };
        add(c.get(0).map(|m| m.as_str()).unwrap_or(""), d);
    }

    static AGO_N: OnceLock<Regex> = OnceLock::new();
    let ago_n = AGO_N.get_or_init(|| {
        Regex::new(
            r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fourteen)\s+(day|week|month)s?\s+(ago|from now|later)\b",
        )
        .unwrap()
    });
    for c in ago_n.captures_iter(&t) {
        let Some(mut n) = number_word(&c[1]) else { continue };
        if &c[3] == "ago" {
            n = -n;
        }
        let unit = &c[2];
        let d = if unit == "month" {
            add_months(today, n)
        } else {
            Some(today + chrono::Duration::days(n * if unit == "week" { 7 } else { 1 }))
        };
        add(c.get(0).map(|m| m.as_str()).unwrap_or(""), d);
    }

    if word_in(&t, "next week") {
        add(
            "next week (Monday)",
            Some(weekday_on_or_after(today, Weekday::Mon, true)),
        );
    }
    if word_in(&t, "next month") {
        add("next month", add_months(today, 1));
    }

    let mons = month_alternation();
    let in_month = Regex::new(&format!(r"\bin\s+({mons})\b")).unwrap();
    for c in in_month.captures_iter(&t) {
        let mon = month_number(&c[1]).unwrap_or(0);
        add(c.get(0).map(|m| m.as_str()).unwrap_or(""), month_day(today, 1, mon, None));
    }
    let dmy = Regex::new(&format!(
        r"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({mons})\b(?:,?\s+(\d{{4}}))?"
    ))
    .unwrap();
    for c in dmy.captures_iter(&t) {
        let mon = month_number(&c[2]).unwrap_or(0);
        add(
            c.get(0).map(|m| m.as_str()).unwrap_or(""),
            month_day(today, c[1].parse().unwrap_or(0), mon, c.get(3).and_then(|m| m.as_str().parse().ok())),
        );
    }
    let mdy = Regex::new(&format!(
        r"\b({mons})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?"
    ))
    .unwrap();
    for c in mdy.captures_iter(&t) {
        let mon = month_number(&c[1]).unwrap_or(0);
        add(
            c.get(0).map(|m| m.as_str()).unwrap_or(""),
            month_day(today, c[2].parse().unwrap_or(0), mon, c.get(3).and_then(|m| m.as_str().parse().ok())),
        );
    }
    out
}

/// The prompt block for a message, or "".
pub fn hint(text: &str, today: NaiveDate) -> String {
    let rs = resolve(text, today);
    if rs.is_empty() {
        return String::new();
    }
    let c = clock(text);
    let mut lines = Vec::new();
    for (phrase, d) in rs.iter().take(6) {
        let gap = (*d - today).num_days();
        let rel = if gap == 0 {
            "today".to_string()
        } else if gap > 0 {
            format!("in {gap} days")
        } else {
            format!("{} days ago", -gap)
        };
        let phrase = phrase.trim();
        let at = if c.is_some() && HI_DAY.iter().any(|(w, _)| *w == phrase) {
            let (h, m) = c.unwrap();
            format!(" {h:02}:{m:02}")
        } else {
            String::new()
        };
        lines.push(format!("- \"{phrase}\" = {}{at} ({rel})", fmt(*d)));
    }
    format!(
        "\nDates in his message, worked out in code from today ({}); use these exactly, do not recount:\n{}\n",
        fmt(today),
        lines.join("\n")
    )
}

fn relative_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(day after tomorrow|tomorrow|tmrw|yesterday|tonight|(?:next|this|last|coming)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)|in\s+(?:\d+|a|an|one|two|three|four|five|six|seven|ten|twelve|fourteen)\s+(?:day|week|month)s?|(?:\d+|a|an|one|two|three|four|five|six|seven|ten)\s+(?:day|week|month)s?\s+(?:ago|from now)|in\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec))\b",
        )
        .unwrap()
    })
}

/// A stored fact keeps a relative phrase as the owner said it, plus the
/// absolute date worked out when it was told.
pub fn annotate(text: &str, today: NaiveDate) -> String {
    if text.is_empty() || text.contains("(resolved: ") || !relative_pattern().is_match(text) {
        return text.to_string();
    }
    let mut notes = Vec::new();
    for (phrase, d) in resolve(text, today) {
        let p = phrase.trim();
        if relative_pattern().find(p).map(|m| m.as_str() == p).unwrap_or(false)
            || relative_pattern().is_match(p)
        {
            notes.push(format!("{p} = {}", fmt(d)));
        }
    }
    if notes.is_empty() {
        return text.to_string();
    }
    format!(
        "{} (resolved: {})",
        text.trim_end(),
        notes.iter().take(3).cloned().collect::<Vec<_>>().join("; ")
    )
}

/// `annotate` with today given as "YYYY-MM-DD".
pub fn annotate_day(text: &str, today: &str) -> String {
    match NaiveDate::parse_from_str(today, "%Y-%m-%d") {
        Ok(day) => annotate(text, day),
        Err(_) => text.to_string(),
    }
}

/// A duration in the shortest unit that still carries what is left.
pub fn dur(seconds: f64) -> String {
    let s = seconds.max(0.0);
    if s < 60.0 {
        return format!("{}s", 1.max(s.round() as i64));
    }
    if s < 3600.0 {
        return format!("{}min", (s / 60.0) as i64);
    }
    if s < 86400.0 {
        return format!("{}h", (s / 3600.0) as i64);
    }
    format!("{}d", (s / 86400.0) as i64)
}

/// The owner's calendar day, parsed from a `YYYY-MM-DD` key.
pub fn day_from_key(key: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(key, "%Y-%m-%d").ok()
}
