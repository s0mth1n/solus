//! Small world facts the agent can answer without a model: the weather, a
//! conversion, and date arithmetic.
//!
//! Ported from `backend/stick/world.py`. Everything here is computed from the
//! bytes a caller fetched, or from arithmetic; every function returns a line
//! for the owner or an `error:` line, never a guess. Nothing in this module
//! touches the network: the fetchers take the payloads they were given, so the
//! parsing and the wording are testable with no socket open.

use chrono::{Datelike, NaiveDate};
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;

// ---------- weather ----------

fn wmo_words(code: i64) -> Option<&'static str> {
    Some(match code {
        0 => "clear",
        1 => "mostly clear",
        2 => "partly cloudy",
        3 => "overcast",
        45 => "fog",
        48 => "freezing fog",
        51 => "light drizzle",
        53 => "drizzle",
        55 => "heavy drizzle",
        56 | 57 => "freezing drizzle",
        61 => "light rain",
        63 => "rain",
        65 => "heavy rain",
        66 | 67 => "freezing rain",
        71 => "light snow",
        73 => "snow",
        75 => "heavy snow",
        77 => "snow grains",
        80 => "light showers",
        81 => "showers",
        82 => "heavy showers",
        85 => "snow showers",
        86 => "heavy snow showers",
        95 => "a thunderstorm",
        96 => "a thunderstorm with hail",
        99 => "a thunderstorm with heavy hail",
        _ => return None,
    })
}

/// The code as words; an unknown code says so rather than guessing.
pub fn weather_words(code: &Value) -> String {
    let n = code
        .as_i64()
        .or_else(|| code.as_f64().map(|f| f as i64))
        .or_else(|| code.as_str().and_then(|s| s.parse::<i64>().ok()));
    match n {
        Some(n) => wmo_words(n)
            .map(|s| s.to_string())
            .unwrap_or_else(|| format!("an unlisted condition ({n})")),
        None => format!("an unlisted condition ({})", display_value(code)),
    }
}

fn display_value(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

fn as_f64(v: Option<&Value>) -> Option<f64> {
    match v? {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.parse::<f64>().ok(),
        _ => None,
    }
}

fn obj<'a>(payload: &'a Value, key: &str) -> Option<&'a serde_json::Map<String, Value>> {
    payload.get(key).and_then(|v| v.as_object())
}

fn arr<'a>(map: Option<&'a serde_json::Map<String, Value>>, key: &str) -> &'a [Value] {
    map.and_then(|m| m.get(key))
        .and_then(|v| v.as_array())
        .map(|a| a.as_slice())
        .unwrap_or(&[])
}

/// One line per day from an Open-Meteo forecast payload.
pub fn weather_line(place: &str, payload: &Value, days: usize) -> String {
    let cur = obj(payload, "current");
    let daily = obj(payload, "daily");
    let dates = arr(daily, "time");
    let has_current = cur.map(|c| !c.is_empty()).unwrap_or(false);
    if !has_current && dates.is_empty() {
        return "error: the weather service answered without a forecast. Nothing was read from it."
            .into();
    }
    let mut bits: Vec<String> = Vec::new();
    if let Some(cur) = cur {
        if has_current {
            let mut now: Vec<String> = Vec::new();
            if let Some(t) = as_f64(cur.get("temperature_2m")) {
                now.push(format!("{}C", num(t)));
            }
            if let Some(t) = as_f64(cur.get("apparent_temperature")) {
                now.push(format!("feels {}C", num(t)));
            }
            if let Some(code) = cur.get("weather_code") {
                if !code.is_null() {
                    now.push(weather_words(code));
                }
            }
            if let Some(w) = as_f64(cur.get("wind_speed_10m")) {
                now.push(format!("wind {} km/h", num(w)));
            }
            if !now.is_empty() {
                bits.push(format!("now in {place}: {}", now.join(", ")));
            }
        }
    }
    let highs = arr(daily, "temperature_2m_max");
    let lows = arr(daily, "temperature_2m_min");
    let rains = arr(daily, "precipitation_probability_max");
    let codes = arr(daily, "weather_code");
    let want = days.clamp(1, 7);
    for (i, day) in dates.iter().take(want).enumerate() {
        let mut row: Vec<String> = Vec::new();
        let hi = highs.get(i).and_then(|v| as_f64(Some(v)));
        let lo = lows.get(i).and_then(|v| as_f64(Some(v)));
        match (hi, lo) {
            (Some(h), Some(l)) => row.push(format!("{} to {}C", num(l), num(h))),
            (Some(h), None) => row.push(format!("high {}C", num(h))),
            _ => {}
        }
        if let Some(code) = codes.get(i) {
            if !code.is_null() {
                row.push(weather_words(code));
            }
        }
        if let Some(v) = rains.get(i) {
            if let Some(r) = as_f64(Some(v)) {
                row.push(format!("rain {}%", num(r)));
            }
        }
        if row.is_empty() {
            continue;
        }
        let label = if i == 0 {
            "today".to_string()
        } else {
            day_label(day.as_str().unwrap_or(""))
        };
        bits.push(format!("{label} {}", row.join(", ")));
    }
    if bits.is_empty() {
        return "error: the weather service answered, but with no numbers I can read. Nothing was reported.".into();
    }
    format!("{}.", bits.join("; "))
}

/// The name to print for a geocoded place: the service's own label, with the
/// region so two Springfields are not the same Springfield.
pub fn place_line(results: &[Value], asked: &str) -> String {
    let Some(top) = results.first().and_then(|v| v.as_object()) else {
        return String::new();
    };
    let get = |k: &str| top.get(k).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let mut name = get("name");
    if name.is_empty() {
        name = asked.to_string();
    }
    let region = get("admin1");
    let mut country = get("country_code");
    if country.is_empty() {
        country = get("country");
    }
    let tail = [region, country]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(", ");
    if tail.is_empty() {
        name
    } else {
        format!("{name} ({tail})")
    }
}

/// A geocoder's own label for a place, with the point it picked.
pub fn place_label(result: &Value, asked: &str) -> String {
    let top = result.as_object();
    let get = |k: &str| {
        top.and_then(|m| m.get(k))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string()
    };
    let mut name = get("display_name");
    if name.is_empty() {
        name = asked.to_string();
    }
    let lat = top.and_then(|m| m.get("lat"));
    let lon = top.and_then(|m| m.get("lon"));
    let has_point = |v: Option<&Value>| match v {
        Some(Value::Null) | None => false,
        Some(Value::String(s)) => !s.is_empty(),
        _ => true,
    };
    if !has_point(lat) || !has_point(lon) {
        return name;
    }
    format!(
        "{name} ({}, {})",
        num(as_f64(lat).unwrap_or(0.0)),
        num(as_f64(lon).unwrap_or(0.0))
    )
}

/// The straight-line distance between two points, in kilometres.
pub fn haversine_km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let p1 = lat1.to_radians();
    let p2 = lat2.to_radians();
    let dphi = p2 - p1;
    let dlam = (lon2 - lon1).to_radians();
    let a = (dphi / 2.0).sin().powi(2) + p1.cos() * p2.cos() * (dlam / 2.0).sin().powi(2);
    2.0 * 6371.0088 * a.sqrt().asin()
}

fn duration_words(secs: &Value) -> String {
    let Some(f) = as_f64(Some(secs)) else {
        return "a time I could not read".into();
    };
    let total = (f / 60.0).round() as i64;
    if total < 60 {
        return format!("{total} min");
    }
    let (hours, minutes) = (total / 60, total % 60);
    if hours < 24 {
        return if minutes > 0 {
            format!("{hours} h {minutes:02} min")
        } else {
            format!("{hours} h")
        };
    }
    let (days, hours) = (hours / 24, hours % 24);
    format!("{days} d {hours} h")
}

fn short_label(label: &str) -> String {
    let text = label.trim();
    let (text, point) = if text.ends_with(')') {
        match text.rfind(" (") {
            Some(i) => (text[..i].to_string(), text[i..].to_string()),
            None => (text.to_string(), String::new()),
        }
    } else {
        (text.to_string(), String::new())
    };
    let head = text.split(',').next().unwrap_or("").trim().to_string();
    let name = if head.is_empty() { text } else { head };
    format!("{name}{point}").trim().to_string()
}

/// The distance between two places: straight-line always, road when read.
pub fn distance_line(a: &str, b: &str, straight_km: f64, route: Option<&Value>) -> String {
    let head = format!(
        "{} to {}: {} km as the crow flies",
        short_label(a),
        short_label(b),
        num((straight_km * 10.0).round() / 10.0)
    );
    let Some(route) = route.and_then(|r| r.as_object()) else {
        return format!("{head}; the road distance could not be read.");
    };
    let km = route.get("distance").and_then(|v| as_f64(Some(v)));
    let secs = route.get("duration");
    let (Some(km), Some(secs)) = (km, secs) else {
        return format!("{head}; the road distance could not be read.");
    };
    let road = (km / 1000.0 * 10.0).round() / 10.0;
    format!("{head}; {} km by road (driving), about {}", num(road), duration_words(secs))
}

/// A number the way a person reads it: no trailing .0, one decimal otherwise.
fn num(value: f64) -> String {
    if (value - value.round()).abs() < 0.05 {
        format!("{}", value.round() as i64)
    } else {
        format!("{value:.1}")
    }
}

fn day_label(day: &str) -> String {
    let head: String = day.chars().take(10).collect();
    match NaiveDate::parse_from_str(&head, "%Y-%m-%d") {
        Ok(d) => weekday_name(d),
        Err(_) => day.to_string(),
    }
}

fn weekday_name(d: NaiveDate) -> String {
    d.format("%A").to_string()
}

// ---------- conversion ----------

struct Family {
    units: &'static [(&'static str, f64)],
}

const LENGTH: &[(&str, f64)] = &[
    ("m", 1.0),
    ("km", 1000.0),
    ("cm", 0.01),
    ("mm", 0.001),
    ("mi", 1609.344),
    ("mile", 1609.344),
    ("miles", 1609.344),
    ("yd", 0.9144),
    ("ft", 0.3048),
    ("foot", 0.3048),
    ("feet", 0.3048),
    ("in", 0.0254),
    ("inch", 0.0254),
    ("inches", 0.0254),
];
const MASS: &[(&str, f64)] = &[
    ("kg", 1.0),
    ("g", 0.001),
    ("mg", 1e-06),
    ("lb", 0.45359237),
    ("lbs", 0.45359237),
    ("pound", 0.45359237),
    ("pounds", 0.45359237),
    ("oz", 0.028349523125),
    ("ounce", 0.028349523125),
    ("tonne", 1000.0),
    ("t", 1000.0),
];
const VOLUME: &[(&str, f64)] = &[
    ("l", 1.0),
    ("litre", 1.0),
    ("liter", 1.0),
    ("ml", 0.001),
    ("gal", 3.785411784),
    ("gallon", 3.785411784),
    ("qt", 0.946352946),
    ("pint", 0.473176473),
    ("cup", 0.2365882365),
    ("tbsp", 0.0147867648),
    ("tsp", 0.00492892159),
];
const SPEED: &[(&str, f64)] = &[
    ("mps", 1.0),
    ("kmh", 0.277777778),
    ("kph", 0.277777778),
    ("mph", 0.44704),
    ("knot", 0.514444444),
    ("knots", 0.514444444),
];
const DATA: &[(&str, f64)] = &[
    ("byte", 1.0),
    ("kb", 1000.0),
    ("mb", 1e06),
    ("gb", 1e09),
    ("tb", 1e12),
    ("kib", 1024.0),
    ("mib", 1048576.0),
    ("gib", 1073741824.0),
    ("tib", 1099511627776.0),
];
const TIME: &[(&str, f64)] = &[
    ("s", 1.0),
    ("sec", 1.0),
    ("second", 1.0),
    ("min", 60.0),
    ("minute", 60.0),
    ("h", 3600.0),
    ("hr", 3600.0),
    ("hour", 3600.0),
    ("day", 86400.0),
    ("week", 604800.0),
];

fn families() -> [Family; 6] {
    [
        Family { units: LENGTH },
        Family { units: MASS },
        Family { units: VOLUME },
        Family { units: SPEED },
        Family { units: DATA },
        Family { units: TIME },
    ]
}

fn temp_alias(unit: &str) -> Option<&'static str> {
    Some(match unit {
        "c" | "celsius" | "centigrade" => "c",
        "f" | "fahrenheit" => "f",
        "k" | "kelvin" => "k",
        _ => return None,
    })
}

/// The list a refusal quotes, so an unknown unit is answered with the ones
/// that would have worked.
pub fn known_units() -> String {
    "length, mass, volume, speed, data and time units (m, km, mi, ft, in, kg, lb, oz, l, ml, gal, km/h, mph, MB, GB, s, min, h, day ...), C/F/K, and currency codes".into()
}

/// `1.5 km` in miles, `30 C` in F, or `20 usd` in inr.
///
/// Currency is not converted here: it needs a rate, and a rate this function
/// invented would be the same guess the tool exists to avoid.
pub fn convert(value: f64, frm: &str, to: &str) -> String {
    let a = frm.trim().to_lowercase().trim_end_matches('.').to_string();
    let b = to.trim().to_lowercase().trim_end_matches('.').to_string();
    if a.is_empty() || b.is_empty() {
        return "error: give me the unit to convert from and to.".into();
    }
    if let (Some(fa), Some(fb)) = (temp_alias(&a), temp_alias(&b)) {
        return temp(value, fa, fb);
    }
    for family in families() {
        let get = |u: &str| family.units.iter().find(|(k, _)| *k == u).map(|(_, v)| *v);
        if let (Some(factor_a), Some(factor_b)) = (get(&a), get(&b)) {
            let out = value * factor_a / factor_b;
            return format!("{} {} is {} {}", fmt_num(value), a, fmt_num(out), b);
        }
    }
    if temp_alias(&a).is_some() || temp_alias(&b).is_some() {
        return "error: temperature converts only to another temperature unit (C, F or K).".into();
    }
    format!(
        "error: I do not know {a} to {b}. I can do {}.",
        known_units()
    )
}

/// Currency with a rate the caller fetched. `rate` is how many `to` one `frm`
/// buys.
pub fn convert_with_rate(value: f64, frm: &str, to: &str, rate: f64, as_of: &str) -> String {
    let out = value * rate;
    let mut line = format!(
        "{} {} is {} {}",
        fmt_num(value),
        frm.to_uppercase(),
        fmt_num(out),
        to.to_uppercase()
    );
    if !as_of.is_empty() {
        line += &format!(" at the rate published {as_of}");
    }
    line
}

pub fn is_currency(unit: &str) -> bool {
    let u = unit.trim();
    let upper = u.to_uppercase();
    u.chars().count() == 3
        && u.chars().all(|c| c.is_ascii_alphabetic())
        && !matches!(
            upper.as_str(),
            "SEC" | "MIN" | "DAY" | "MIB" | "GIB" | "KIB" | "TIB" | "MB"
        )
}

fn temp(v: f64, a: &str, b: &str) -> String {
    let kelvin = match a {
        "c" => v + 273.15,
        "f" => (v - 32.0) * 5.0 / 9.0 + 273.15,
        _ => v,
    };
    let out = match b {
        "c" => kelvin - 273.15,
        "f" => (kelvin - 273.15) * 9.0 / 5.0 + 32.0,
        _ => kelvin,
    };
    format!(
        "{} {} is {} {}",
        fmt_num(v),
        a.to_uppercase(),
        fmt_num(out),
        b.to_uppercase()
    )
}

fn fmt_num(x: f64) -> String {
    if (x - x.round()).abs() < 1e-9 {
        return format!("{}", x.round() as i64);
    }
    if x.abs() >= 1000.0 {
        return format!("{x:.1}");
    }
    let s = format!("{x:.4}");
    s.trim_end_matches('0').trim_end_matches('.').to_string()
}

// ---------- dates ----------

fn month_number(name: &str) -> Option<u32> {
    let lower = name.to_lowercase();
    let full = [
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
    if let Some(i) = full.iter().position(|m| *m == lower) {
        return Some(i as u32 + 1);
    }
    let abbrev = [
        "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
    ];
    abbrev
        .iter()
        .position(|m| *m == lower)
        .map(|i| i as u32 + 1)
}

fn make_date(y: i32, m: u32, d: u32) -> Option<NaiveDate> {
    NaiveDate::from_ymd_opt(y, m, d)
}

/// A string the way Python's `%r` prints it: single quotes, unless the text
/// holds one and no double quote.
fn repr(text: &str) -> String {
    if text.contains('\'') {
        format!("\"{}\"", text.replace('\\', "\\\\").replace('"', "\\\""))
    } else {
        format!("'{}'", text.replace('\\', "\\\\"))
    }
}

fn parse_date(text: &str) -> Result<NaiveDate, String> {
    static DASH_YMD: OnceLock<Regex> = OnceLock::new();
    static DASH_DMY: OnceLock<Regex> = OnceLock::new();
    static SLASH_DMY: OnceLock<Regex> = OnceLock::new();
    static SLASH_YMD: OnceLock<Regex> = OnceLock::new();
    static D_MON_Y: OnceLock<Regex> = OnceLock::new();
    static MON_D_Y: OnceLock<Regex> = OnceLock::new();
    let s = text.trim();
    let ymd = DASH_YMD.get_or_init(|| Regex::new(r"^(\d{4})-(\d{1,2})-(\d{1,2})$").unwrap());
    let dmy = DASH_DMY.get_or_init(|| Regex::new(r"^(\d{1,2})-(\d{1,2})-(\d{4})$").unwrap());
    let sdmy = SLASH_DMY.get_or_init(|| Regex::new(r"^(\d{1,2})/(\d{1,2})/(\d{4})$").unwrap());
    let symd = SLASH_YMD.get_or_init(|| Regex::new(r"^(\d{4})/(\d{1,2})/(\d{1,2})$").unwrap());
    let dmon = D_MON_Y.get_or_init(|| Regex::new(r"(?i)^(\d{1,2}) ([a-z]+) (\d{4})$").unwrap());
    let mond = MON_D_Y.get_or_init(|| Regex::new(r"(?i)^([a-z]+) (\d{1,2}) (\d{4})$").unwrap());
    let bad = || {
        format!(
            "error: {} is not a date I can read. Give it as 2027-02-03, or 3 February 2027.",
            repr(text)
        )
    };
    if let Some(c) = ymd.captures(s) {
        let d = make_date(c[1].parse().ok().unwrap_or(0), c[2].parse().ok().unwrap_or(0), c[3].parse().ok().unwrap_or(0));
        return d.ok_or_else(bad);
    }
    for re in [dmy, sdmy] {
        if let Some(c) = re.captures(s) {
            let d = make_date(
                c[3].parse().unwrap_or(0),
                c[2].parse().unwrap_or(0),
                c[1].parse().unwrap_or(0),
            );
            return d.ok_or_else(bad);
        }
    }
    if let Some(c) = symd.captures(s) {
        return make_date(
            c[1].parse().unwrap_or(0),
            c[2].parse().unwrap_or(0),
            c[3].parse().unwrap_or(0),
        )
        .ok_or_else(bad);
    }
    if let Some(c) = dmon.captures(s) {
        let mon = month_number(&c[2]).unwrap_or(0);
        return make_date(c[3].parse().unwrap_or(0), mon, c[1].parse().unwrap_or(0))
            .ok_or_else(bad);
    }
    if let Some(c) = mond.captures(s) {
        let mon = month_number(&c[1]).unwrap_or(0);
        return make_date(c[3].parse().unwrap_or(0), mon, c[2].parse().unwrap_or(0))
            .ok_or_else(bad);
    }
    Err(bad())
}

fn relative_when(days: i64) -> String {
    match days {
        0 => "today".into(),
        1 => "tomorrow".into(),
        -1 => "yesterday".into(),
        n if n > 0 => format!("in {n} days"),
        n => format!("{} days ago", -n),
    }
}

/// Weekday of a date, days between two dates, or a date shifted by days.
pub fn date_math(op: &str, date: &str, date2: &str, days: i64, today: NaiveDate) -> String {
    let op = op.trim().to_lowercase();
    match op.as_str() {
        "" | "weekday" | "day" => {
            if date.is_empty() {
                return "error: which date? Give one as 2027-02-03.".into();
            }
            let d = match parse_date(date) {
                Ok(d) => d,
                Err(e) => return e,
            };
            let rel = (d - today).num_days();
            format!(
                "{} is a {} ({}).",
                d.format("%Y-%m-%d"),
                weekday_name(d),
                relative_when(rel)
            )
        }
        "between" | "diff" | "days_between" => {
            let a = match parse_date(date) {
                Ok(d) => d,
                Err(e) => return e,
            };
            let b = match parse_date(date2) {
                Ok(d) => d,
                Err(e) => return e,
            };
            let n = (b - a).num_days();
            if n == 0 {
                return format!(
                    "{} and {} are the same day.",
                    a.format("%Y-%m-%d"),
                    b.format("%Y-%m-%d")
                );
            }
            format!(
                "{} to {} is {} day{}.",
                a.format("%Y-%m-%d"),
                b.format("%Y-%m-%d"),
                n.abs(),
                if n.abs() == 1 { "" } else { "s" }
            )
        }
        "add" | "shift" | "plus" | "minus" => {
            let d = match parse_date(date) {
                Ok(d) => d,
                Err(e) => return e,
            };
            let out = match d.checked_add_signed(chrono::Duration::days(days)) {
                Some(o) => o,
                None => return "error: that shift leaves the calendar.".into(),
            };
            format!(
                "{} plus {} days is {}, a {}.",
                d.format("%Y-%m-%d"),
                days,
                out.format("%Y-%m-%d"),
                weekday_name(out)
            )
        }
        _ => format!(
            "error: I know three date operations: weekday, between and add. {} is not one of them.",
            repr(&op)
        ),
    }
}

/// The weekday index (Monday 0) of a date, for callers that compare days.
pub fn weekday_index(d: NaiveDate) -> u32 {
    d.weekday().num_days_from_monday()
}

/// A calendar date from its ISO form, or None.
pub fn parse_iso_date(text: &str) -> Option<NaiveDate> {
    let head: String = text.chars().take(10).collect();
    NaiveDate::parse_from_str(&head, "%Y-%m-%d").ok()
}
