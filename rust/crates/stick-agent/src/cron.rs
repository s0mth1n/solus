//! 5-field cron parser, aliases, clamped month-end (`31L`), DST-aware next
//! fire calculation (via `stick_core::tz::Zone`), and plain `cadence_words`
//! matching `backend/stick/cron.py`.

use std::collections::BTreeSet;
use stick_core::dates::{days_from_civil, days_in_month, weekday_sun0};
use stick_core::tz;

const MONTHS: [(&str, u32); 12] = [
    ("jan", 1),
    ("feb", 2),
    ("mar", 3),
    ("apr", 4),
    ("may", 5),
    ("jun", 6),
    ("jul", 7),
    ("aug", 8),
    ("sep", 9),
    ("oct", 10),
    ("nov", 11),
    ("dec", 12),
];

const DAYS: [(&str, u32); 7] = [
    ("sun", 0),
    ("mon", 1),
    ("tue", 2),
    ("wed", 3),
    ("thu", 4),
    ("fri", 5),
    ("sat", 6),
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedCron {
    pub mins: BTreeSet<u32>,
    pub hrs: BTreeSet<u32>,
    pub dom: BTreeSet<u32>,
    pub mon: BTreeSet<u32>,
    pub dow: BTreeSet<u32>,
}

fn expand_alias(expr: &str) -> &str {
    match expr.trim().to_ascii_lowercase().as_str() {
        "@yearly" | "@annually" => "0 0 1 1 *",
        "@monthly" => "0 0 1 * *",
        "@weekly" => "0 0 * * 0",
        "@daily" | "@midnight" => "0 0 * * *",
        "@hourly" => "0 * * * *",
        _ => expr.trim(),
    }
}

fn parse_named(tok: &str, names: Option<&[(&str, u32)]>) -> Result<u32, String> {
    if let Some(table) = names {
        if tok.is_ascii() && tok.len() >= 3 {
            let low = tok.to_ascii_lowercase();
            let pfx = &low[..3];
            if let Some(&(_, v)) = table.iter().find(|&&(n, _)| n == pfx) {
                // Reject tokens like "MON#2" so "second Monday" is never read as every Monday.
                let tail = low[3..].trim();
                if tail.is_empty() || tail == "s" {
                    return Ok(v);
                }
                return Err(format!("cannot read '{tok}' as a day or month"));
            }
        }
    }
    tok.parse::<u32>()
        .map_err(|_| format!("invalid cron value '{tok}'"))
}

fn parse_field(
    spec: &str,
    lo: u32,
    hi: u32,
    names: Option<&[(&str, u32)]>,
) -> Result<BTreeSet<u32>, String> {
    let mut out = BTreeSet::new();
    for part in spec.split(',') {
        let (range_part, step) = match part.split_once('/') {
            Some((r, s)) => {
                let st: u32 = s.parse().map_err(|_| format!("bad step '{s}'"))?;
                if st < 1 {
                    return Err("bad step: must be >= 1".to_string());
                }
                (r, st)
            }
            None => (part, 1),
        };
        let (a, b) = if range_part == "*" {
            (lo, hi)
        } else if let Some((l, r)) = range_part.split_once('-') {
            (parse_named(l, names)?, parse_named(r, names)?)
        } else {
            let v = parse_named(range_part, names)?;
            (v, v)
        };
        if a < lo || b > hi || a > b {
            return Err(format!("field value {a}-{b} outside {lo}-{hi}"));
        }
        let mut cur = a;
        while cur <= b {
            out.insert(cur);
            match cur.checked_add(step) {
                Some(next) => cur = next,
                None => break,
            }
        }
    }
    if out.is_empty() {
        return Err(format!("empty cron field '{spec}'"));
    }
    Ok(out)
}

/// `"mm hh (29|30|31)L * *"` -> `(minute, hour, target_day)`.
pub fn clamped_day(expr: &str) -> Option<(u32, u32, u32)> {
    let parts: Vec<&str> = expr.split_whitespace().collect();
    if parts.len() != 5 || parts[3] != "*" || parts[4] != "*" {
        return None;
    }
    let day_str = parts[2].strip_suffix('L')?;
    let day: u32 = day_str.parse().ok()?;
    if !matches!(day, 29 | 30 | 31) {
        return None;
    }
    let mm: u32 = parts[0].parse().ok()?;
    let hh: u32 = parts[1].parse().ok()?;
    if mm > 59 || hh > 23 {
        return None;
    }
    Some((mm, hh, day))
}

pub fn parse_cron(expr: &str) -> Result<ParsedCron, String> {
    let expanded = expand_alias(expr);
    let fields: Vec<&str> = expanded.split_whitespace().collect();
    if fields.len() != 5 {
        return Err("want exactly 5 fields".to_string());
    }
    let mins = parse_field(fields[0], 0, 59, None)?;
    let hrs = parse_field(fields[1], 0, 23, None)?;
    let dom = parse_field(fields[2], 1, 31, None)?;
    let mon = parse_field(fields[3], 1, 12, Some(&MONTHS))?;
    let raw_dow = parse_field(fields[4], 0, 7, Some(&DAYS))?;
    let dow: BTreeSet<u32> = raw_dow.into_iter().map(|d| d % 7).collect();
    Ok(ParsedCron {
        mins,
        hrs,
        dom,
        mon,
        dow,
    })
}

pub fn parse_cron_checked(expr: &str) -> bool {
    clamped_day(expr).is_some() || parse_cron(expr).is_ok()
}

fn clamped_next(mm: u32, hh: u32, target_day: u32, after: f64, tz_name: &str) -> Result<f64, String> {
    let zone = tz::resolve_zone(tz_name).map_err(|e| e.to_string())?;
    let start = zone.local_datetime(after);
    let mut y = start.year;
    let mut mo = start.month;
    for _ in 0..14 {
        let d = target_day.min(days_in_month(y, mo));
        let cand = zone.to_unix(y, mo, d, hh, mm, 0);
        if cand > after {
            return Ok(cand);
        }
        if mo == 12 {
            y += 1;
            mo = 1;
        } else {
            mo += 1;
        }
    }
    Err("no fire time within a year".to_string())
}

/// Epoch timestamp of the next cron fire strictly after `after`, in `tz_name`.
/// Skips by month, day, and hour so distant dates (e.g. Feb 29) resolve quickly.
pub fn cron_next(expr: &str, after: f64, tz_name: &str) -> Result<f64, String> {
    if let Some((mm, hh, day)) = clamped_day(expr) {
        return clamped_next(mm, hh, day, after, tz_name);
    }
    let parsed = parse_cron(expr)?;
    let zone = tz::resolve_zone(tz_name).map_err(|e| e.to_string())?;
    let dom_any = parsed.dom.len() == 31;
    let dow_any = parsed.dow.len() == 7;

    let start_secs = (after.floor() as i64).div_euclid(60) * 60 + 60;
    let start = zone.local_datetime(start_secs as f64);
    let mut y = start.year;
    let mut mo = start.month;
    let mut d = start.day;
    let mut hh = start.hour;
    let mut mm = start.minute;
    let limit_year = y + 10;

    while y <= limit_year {
        if !parsed.mon.contains(&mo) {
            if mo == 12 {
                y += 1;
                mo = 1;
            } else {
                mo += 1;
            }
            d = 1;
            hh = 0;
            mm = 0;
            continue;
        }
        let dim = days_in_month(y, mo);
        if d > dim {
            if mo == 12 {
                y += 1;
                mo = 1;
            } else {
                mo += 1;
            }
            d = 1;
            hh = 0;
            mm = 0;
            continue;
        }
        let cdow = weekday_sun0(y, mo, d);
        let day_ok = if dom_any && dow_any {
            true
        } else if dom_any {
            parsed.dow.contains(&cdow)
        } else if dow_any {
            parsed.dom.contains(&d)
        } else {
            parsed.dom.contains(&d) || parsed.dow.contains(&cdow)
        };
        if !day_ok {
            d += 1;
            hh = 0;
            mm = 0;
            continue;
        }
        if !parsed.hrs.contains(&hh) {
            hh += 1;
            mm = 0;
            if hh > 23 {
                hh = 0;
                d += 1;
            }
            continue;
        }
        if !parsed.mins.contains(&mm) {
            mm += 1;
            if mm > 59 {
                mm = 0;
                hh += 1;
                if hh > 23 {
                    hh = 0;
                    d += 1;
                }
            }
            continue;
        }
        let cand = zone.to_unix(y, mo, d, hh, mm, 0);
        if cand > after {
            return Ok(cand);
        }
        mm += 1;
        if mm > 59 {
            mm = 0;
            hh += 1;
            if hh > 23 {
                hh = 0;
                d += 1;
            }
        }
    }
    let _ = days_from_civil(y, mo, d);
    Err("no fire time within ten years".to_string())
}

/// "every weekday at 09:00" for a weekly pattern, so he is not shown cron.
fn weekly_words(parts: &[&str]) -> Option<String> {
    let [mm, hh, "*", "*", dow] = parts else {
        return None;
    };
    let (mm, hh) = (mm.parse::<u32>().ok()?, hh.parse::<u32>().ok()?);
    const NAMES: [&str; 7] = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
    let days = match *dow {
        "1-5" => "weekday".to_string(),
        "0,6" => "weekend day".to_string(),
        list => list
            .split(',')
            .map(|d| d.parse::<usize>().ok().and_then(|d| NAMES.get(d % 7).copied()))
            .collect::<Option<Vec<_>>>()?
            .join(" and "),
    };
    (mm <= 59 && hh <= 23).then(|| format!("every {days} at {hh:02}:{mm:02}"))
}

pub fn cadence_words(every_seconds: Option<i64>, cron: Option<&str>) -> String {
    if let Some(expr) = cron.map(str::trim).filter(|s| !s.is_empty()) {
        if let Some((mm, hh, day)) = clamped_day(expr) {
            let nth = match day {
                29 => "29th",
                30 => "30th",
                _ => "31st",
            };
            return format!(
                "on the {nth} of every month at {hh:02}:{mm:02}, or the last day in a shorter month"
            );
        }
        let parts: Vec<&str> = expr.split_whitespace().collect();
        if parts.len() == 5 && parts[2] == "*" && parts[3] == "*" && parts[4] == "*" {
            if let (Ok(mm), Ok(hh)) = (parts[0].parse::<u32>(), parts[1].parse::<u32>()) {
                if mm <= 59 && hh <= 23 {
                    return format!("every day at {hh:02}:{mm:02}");
                }
            }
        }
        if let Some(words) = weekly_words(&parts) {
            return words;
        }
        return format!("on the cron {expr}");
    }
    let every = every_seconds.unwrap_or(0).max(0);
    if every > 0 && every % 86_400 == 0 {
        let n = every / 86_400;
        return if n == 1 {
            "every day".to_string()
        } else {
            format!("every {n} days")
        };
    }
    if every > 0 && every % 3600 == 0 {
        let n = every / 3600;
        return if n == 1 {
            "every hour".to_string()
        } else {
            format!("every {n} hours")
        };
    }
    let n = (every / 60).max(1);
    if n == 1 {
        "every minute".to_string()
    } else {
        format!("every {n} minutes")
    }
}
