//! Rows we hold, and the markdown table rendered from them.
//!
//! Ported from `_ref/tables/rows.py`. The model returns rows as data; this
//! module accepts or refuses each row against its own shape, arithmetic, and
//! verbatim source text, checks the assembled set for contradictions, and
//! renders the table and covering sentence strictly from the accepted rows.

use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::fs;
use std::path::Path;
use std::sync::OnceLock;

pub const CARRIED_NO_BASIS: &str = "carried no basis";
pub const NOT_STATED: &str = "not stated";
pub const FIELDS: [&str; 6] = ["flight", "airline", "dep", "arr", "duration", "fare"];
const EXTRA_FILE: &str = "airline_codes.json";

const AIRLINES: &[(&str, &str)] = &[
    ("6E", "IndiGo"),
    ("AI", "Air India"),
    ("IX", "Air India Express"),
    ("QP", "Akasa Air"),
    ("SG", "SpiceJet"),
    ("UK", "Vistara"),
    ("I5", "AirAsia India"),
    ("G8", "Go First"),
    ("9I", "Alliance Air"),
    ("S5", "Star Air"),
    ("EK", "Emirates"),
    ("EY", "Etihad"),
    ("QR", "Qatar"),
    ("SQ", "Singapore Airlines"),
    ("TG", "Thai"),
    ("MH", "Malaysia"),
    ("BA", "British Airways"),
    ("LH", "Lufthansa"),
    ("AF", "Air France"),
    ("KL", "KLM"),
    ("TK", "Turkish"),
    ("CX", "Cathay"),
    ("NH", "ANA"),
    ("JL", "Japan Airlines"),
    ("KE", "Korean Air"),
    ("OZ", "Asiana"),
    ("QF", "Qantas"),
    ("NZ", "Air New Zealand"),
    ("AC", "Air Canada"),
    ("UA", "United"),
    ("AA", "American"),
    ("DL", "Delta"),
    ("WN", "Southwest"),
    ("SU", "Aeroflot"),
    ("SV", "Saudia"),
    ("WY", "Oman Air"),
    ("G9", "Air Arabia"),
    ("FZ", "Flydubai"),
    ("J9", "Jazeera"),
    ("XY", "flynas"),
    ("VJ", "VietJet"),
    ("AK", "AirAsia"),
    ("FD", "Thai AirAsia"),
    ("SL", "Thai Lion"),
];

const CORE_DESIGNATORS: &[&str] = &["6E", "AI", "IX", "QP", "SG", "UK", "I5", "G8", "9I", "S5"];

pub const SET_RULES: [&str; 3] = [
    "the same flight number with different times in one set",
    "a non-stop row slower than a stopped one on the same route",
    "a stated duration that contradicts the row's own times",
];

fn re_two_values() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d\s*/\s*\d").unwrap())
}

fn re_flight() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A([A-Z0-9]{2})\s?-?\s?(\d{2,4}[A-Z]?)\z").unwrap())
}

fn re_flight3() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A([A-Z]{3})\s?-?\s?(\d{2,4}[A-Z]?)\z").unwrap())
}

fn re_flight_on_any() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b(?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?\d{2,4}\b").unwrap())
}

fn re_clock_full() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A(\d{1,2})[:.](\d{2})\z").unwrap())
}

fn re_clock_any() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b\d{1,2}:\d{2}\b").unwrap())
}

fn re_money_any() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?:₹|\bRs\.?|\$)\s?\d|\b\d[\d,]{2,}\b").unwrap())
}

fn re_fare_from() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\+|\bonwards?\b|\bstarting\b").unwrap())
}

fn re_number() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d[\d,]*(?:\.\d{1,2})?").unwrap())
}

fn re_paise_num() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A\d+(\.\d{1,2})?\z").unwrap())
}

fn re_dur_hm() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A(\d{1,2})\s*h\s*(\d{1,2})?\s*m?\z").unwrap())
}

fn re_dur_colon() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A(\d{1,2}):(\d{2})\z").unwrap())
}

fn re_dur_min() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A(\d{1,4})\s*(?:min|mins|minutes)\z").unwrap())
}

fn re_not_his() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(removed|dropped|guard|pipeline|renderer|validation|validated|not verified against|task read|we could not|our check|the check|bounced|retry|retried|fallback|parse[d]?|parser)\b",
        )
        .unwrap()
    })
}

fn re_placeholder() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\bx{3,}\b|\bunknown\b|\btbd\b|\bn/?a\b").unwrap())
}

fn re_scope_line() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\b(filter(?:ed|s)?|showing|selected|only|airlines?|carriers?)\b").unwrap()
    })
}

fn re_money_claim() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:rs\.?|inr|₹)\s*([\d,]+(?:\.\d{1,2})?)").unwrap())
}

fn re_desig_bare() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"([A-Z]{2}|[A-Z][0-9]|[0-9][A-Z])\s?(\d{2,4})").unwrap())
}

fn re_words4() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[a-z]{4,}").unwrap())
}

fn re_parens() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\([^)]*\)").unwrap())
}

fn re_designator_prefix() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A\s*([A-Z0-9]{2})\s*\d").unwrap())
}

fn field_shape(field: &str) -> Option<&'static Regex> {
    static FLIGHT: OnceLock<Regex> = OnceLock::new();
    static CLOCK: OnceLock<Regex> = OnceLock::new();
    static FARE: OnceLock<Regex> = OnceLock::new();
    static STOPS: OnceLock<Regex> = OnceLock::new();
    static AIRCRAFT: OnceLock<Regex> = OnceLock::new();
    match field {
        "flight" => Some(FLIGHT.get_or_init(|| Regex::new(r"(?i)\b[A-Z0-9]{2}\s?-?\s?\d{2,4}\b").unwrap())),
        "dep" | "arr" => Some(CLOCK.get_or_init(|| Regex::new(r"\b\d{1,2}[:.]\d{2}\b").unwrap())),
        "fare" => Some(FARE.get_or_init(|| Regex::new(r"(?i)(?:₹|\$|\brs\.?\s?)\s?\d").unwrap())),
        "stops" => Some(
            STOPS.get_or_init(|| {
                Regex::new(r"(?i)\b(non[\s-]?stop|nonstop|\d+\s*stops?|direct\b|via\b)").unwrap()
            }),
        ),
        "aircraft" => Some(
            AIRCRAFT.get_or_init(|| {
                Regex::new(r"(?i)\b(airbus|boeing|embraer|atr\b|a3\d{2}|b7\d{2}|aircraft)").unwrap()
            }),
        ),
        _ => None,
    }
}

/// Reason a row was not accepted, naming which check, field, and layer failed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Problem {
    pub text: String,
    pub check: String,
    pub field: String,
    pub layer: String,
}

impl Problem {
    pub fn new(text: impl Into<String>, check: &str, field: &str, layer: &str) -> Self {
        Self {
            text: text.into(),
            check: check.to_string(),
            field: field.to_string(),
            layer: layer.to_string(),
        }
    }

    pub fn shape(text: impl Into<String>, field: &str) -> Self {
        Self::new(text, "shape", field, "")
    }
}

impl fmt::Display for Problem {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.text)
    }
}

/// The built-in designator map plus optional deployment extensions from
/// `<data_dir>/airline_codes.json` (`{"codes": {"XX": "Name"}}`).
pub fn load_codes(data_dir: Option<&Path>) -> BTreeMap<String, String> {
    let mut codes: BTreeMap<String, String> = AIRLINES
        .iter()
        .map(|&(k, v)| (k.to_string(), v.to_string()))
        .collect();
    let Some(dir) = data_dir else {
        return codes;
    };
    let Ok(raw) = fs::read_to_string(dir.join(EXTRA_FILE)) else {
        return codes;
    };
    let Ok(parsed) = serde_json::from_str::<Value>(&raw) else {
        return codes;
    };
    if let Some(map) = parsed.get("codes").and_then(Value::as_object) {
        for (k, v) in map {
            if let Some(name) = v.as_str() {
                codes.insert(k.trim().to_ascii_uppercase(), name.trim().to_string());
            }
        }
    }
    codes
}

fn val_to_string(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::Bool(b)) => b.to_string(),
        Some(other) => other.to_string(),
    }
}

fn is_blank(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => true,
        Some(Value::String(s)) => s.is_empty(),
        _ => false,
    }
}

pub fn norm_ws(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn comma_group(n: i64) -> String {
    let s = n.abs().to_string();
    let mut out = String::with_capacity(s.len() + s.len() / 3);
    for (i, ch) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    if n < 0 {
        format!("-{out}")
    } else {
        out
    }
}

pub fn clock_minutes(v: &str) -> Option<i64> {
    let cap = re_clock_full().captures(v.trim())?;
    let h: i64 = cap[1].parse().ok()?;
    let m: i64 = cap[2].parse().ok()?;
    if (0..24).contains(&h) && (0..60).contains(&m) {
        Some(h * 60 + m)
    } else {
        None
    }
}

fn clock_value(v: Option<&Value>) -> Option<i64> {
    match v {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => n.as_i64().filter(|&m| (0..1440).contains(&m)),
        Some(Value::String(s)) if !s.is_empty() => clock_minutes(s),
        _ => None,
    }
}

pub fn hm(mins: Option<i64>) -> String {
    match mins {
        None => "an unstated time".to_string(),
        Some(m) => format!("{}h {:02}m", m / 60, m.rem_euclid(60)),
    }
}

pub fn hhm(mins: i64) -> String {
    format!("{:02}:{:02}", mins / 60, mins.rem_euclid(60))
}

pub fn fare_from(v: &str) -> bool {
    re_fare_from().is_match(v)
}

/// Parse a fare string (in rupees) into exact integer paise.
pub fn paise(v: &str) -> Option<i64> {
    let cleaned = v
        .replace(',', "")
        .replace('₹', "")
        .replace("Rs", "")
        .replace("INR", "");
    let stripped = re_fare_from().replace_all(&cleaned, "");
    let t = stripped.trim();
    if t.is_empty() || !re_paise_num().is_match(t) {
        return None;
    }
    let (whole_s, frac_s) = t.split_once('.').unwrap_or((t, ""));
    let whole: i64 = whole_s.parse().ok()?;
    let frac_padded = format!("{frac_s}00");
    let frac: i64 = frac_padded[..2].parse().ok()?;
    whole.checked_mul(100)?.checked_add(frac)
}

pub fn fare_numbers(v: &str) -> Vec<i64> {
    re_number()
        .find_iter(v)
        .filter_map(|m| paise(m.as_str()).filter(|&p| p > 0))
        .collect()
}

pub fn duration_minutes(v: Option<&Value>) -> Option<i64> {
    match v {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => n.as_i64().filter(|&m| m > 0 && m < 24 * 60),
        Some(Value::String(s)) => duration_minutes_str(s),
        _ => None,
    }
}

pub fn duration_minutes_str(s: &str) -> Option<i64> {
    let t = s.trim().to_ascii_lowercase();
    if t.is_empty() {
        return None;
    }
    if let Some(cap) = re_dur_hm().captures(&t) {
        let h: i64 = cap[1].parse().ok()?;
        let m: i64 = cap
            .get(2)
            .and_then(|x| x.as_str().parse().ok())
            .unwrap_or(0);
        return Some(h * 60 + m);
    }
    if let Some(cap) = re_dur_colon().captures(&t) {
        let h: i64 = cap[1].parse().ok()?;
        let m: i64 = cap[2].parse().ok()?;
        return Some(h * 60 + m);
    }
    if let Some(cap) = re_dur_min().captures(&t) {
        return cap[1].parse().ok();
    }
    None
}

/// Format integer paise as `Rs 6,965` or `Rs 6,965.50`.
pub fn money(paise_val: i64) -> String {
    let whole = paise_val / 100;
    let rem = paise_val.rem_euclid(100);
    if rem == 0 {
        format!("Rs {}", comma_group(whole))
    } else {
        format!("Rs {}.{:02}", comma_group(whole), rem)
    }
}

pub fn designator(flight: &str) -> String {
    re_designator_prefix()
        .captures(&flight.to_ascii_uppercase())
        .map(|c| c[1].to_string())
        .unwrap_or_default()
}

/// Check whether `name` can be derived deterministically from the flight
/// designator on `page`. Returns `(basis, refusal_reason)`.
pub fn derive_airline(
    page: &str,
    flight: &str,
    name: &str,
    codes: Option<&BTreeMap<String, String>>,
) -> (String, String) {
    let code = designator(flight);
    if code.is_empty() {
        return (
            String::new(),
            "the row has no flight code for the name to come from".to_string(),
        );
    }
    let hay: String = page
        .to_ascii_uppercase()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect();
    if !hay.contains(&code) {
        return (
            String::new(),
            format!("the flight code {code} is not in the page this row cites, so the name has no input"),
        );
    }
    let want = match codes {
        Some(map) => map.get(&code).map(String::as_str),
        None => AIRLINES.iter().find(|&&(k, _)| k == code).map(|&(_, v)| v),
    };
    let Some(want) = want else {
        return (
            String::new(),
            format!("{code} is not a code this run holds a carrier for"),
        );
    };
    if norm_ws(want).to_ascii_lowercase() != norm_ws(name).to_ascii_lowercase() {
        return (
            String::new(),
            format!("the code {code} is {want}, and this row says {name}: the name does not follow from the code"),
        );
    }
    (format!("the code {code}"), String::new())
}

pub fn designator_in(line: &str, flight: &str) -> bool {
    let f: String = flight
        .to_ascii_uppercase()
        .chars()
        .filter(|c| !c.is_whitespace() && *c != '-')
        .collect();
    if f.is_empty() {
        return false;
    }
    let hay: String = line
        .to_ascii_uppercase()
        .chars()
        .filter(|c| !c.is_whitespace() && *c != '-')
        .collect();
    hay.contains(&f)
}

fn logical_line(lines: &[&str], i: usize, flight: &str) -> String {
    let mut out = vec![norm_ws(lines[i])];
    let mut j = i + 1;
    while j < lines.len() && j <= i + 3 {
        let nxt = norm_ws(lines[j]);
        if nxt.is_empty() || designator_in(&nxt, flight) || re_flight_on_any().is_match(&nxt) {
            break;
        }
        if !re_clock_any().is_match(&nxt) && !re_money_any().is_match(&nxt) {
            break;
        }
        out.push(nxt);
        j += 1;
    }
    out.join(" ")
}

fn page_block_for(page: &str, flight: &str) -> Vec<String> {
    let lines: Vec<&str> = page.lines().collect();
    let mut out = Vec::new();
    for (i, ln) in lines.iter().enumerate() {
        if !designator_in(ln, flight) {
            continue;
        }
        let mut block = vec![*ln];
        for nxt in lines.iter().skip(i + 1).take(39) {
            if re_flight_on_any().is_match(nxt) || designator_in(nxt, flight) {
                break;
            }
            block.push(*nxt);
        }
        out.push(
            block
                .into_iter()
                .filter(|x| !x.trim().is_empty())
                .collect::<Vec<_>>()
                .join(" "),
        );
    }
    out
}

fn page_lines_for(page: &str, flight: &str) -> Vec<String> {
    let lines: Vec<&str> = page.lines().collect();
    lines
        .iter()
        .enumerate()
        .filter(|(_, ln)| designator_in(ln, flight))
        .map(|(i, _)| logical_line(&lines, i, flight))
        .collect()
}

pub fn field_on_page(page: &str, field: &str) -> bool {
    field_shape(field).is_some_and(|rx| rx.is_match(page))
}

/// Whether `value` appears in `hay` in any form a page writes it.
pub fn on_page(hay: &str, field: &str, value: &str) -> bool {
    if value.is_empty() {
        return true;
    }
    match field {
        "dep" | "arr" => {
            let mins = value
                .parse::<i64>()
                .ok()
                .filter(|&m| (0..1440).contains(&m))
                .or_else(|| clock_minutes(value));
            let Some(mins) = mins else {
                return true;
            };
            let (h, m) = (mins / 60, mins.rem_euclid(60));
            let low = hay.to_ascii_lowercase();
            let twelve = match h % 12 {
                0 => 12,
                x => x,
            };
            let mut forms = vec![format!("{h:02}:{m:02}"), format!("{h}:{m:02}")];
            for (suffix, dotted) in [("am", "a.m."), ("pm", "p.m.")] {
                forms.push(format!("{twelve}:{m:02} {suffix}"));
                forms.push(format!("{twelve}:{m:02}{suffix}"));
                forms.push(format!("{twelve}:{m:02} {dotted}"));
                forms.push(format!("{twelve}:{m:02}{dotted}"));
            }
            forms.iter().any(|f| low.contains(f.as_str()))
        }
        "fare" => {
            let Some(p) = paise(value) else {
                return true;
            };
            let want: String = money(p).chars().filter(|c| c.is_ascii_digit()).collect();
            let digits: String = hay.chars().filter(|c| c.is_ascii_digit()).collect();
            !want.is_empty() && digits.contains(&want)
        }
        "flight" => {
            let want: String = value
                .to_ascii_uppercase()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric())
                .collect();
            let hay_alnum: String = hay
                .to_ascii_uppercase()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric())
                .collect();
            !want.is_empty() && hay_alnum.contains(&want)
        }
        "airline" | "aircraft" => {
            let no_paren = re_parens().replace_all(value, " ");
            let want: String = no_paren
                .to_ascii_lowercase()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric())
                .collect();
            let hay_alnum: String = hay
                .to_ascii_lowercase()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric())
                .collect();
            !want.is_empty() && hay_alnum.contains(&want)
        }
        _ => {
            let want = norm_ws(value).to_ascii_lowercase();
            !want.is_empty() && norm_ws(hay).to_ascii_lowercase().contains(&want)
        }
    }
}

/// One flight row, as validated data.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct Row {
    pub dep: Option<i64>,
    pub arr: Option<i64>,
    pub flight: String,
    pub airline: String,
    /// Fare in integer paise.
    pub fare: Option<i64>,
    /// Additional fares the page prints for this row, in paise, in page order.
    pub fare_also: Vec<i64>,
    pub fare_from: bool,
    pub stops: Option<i64>,
    pub fare_source: String,
    pub date: String,
    /// Fields derived rather than read verbatim, in insertion order.
    pub derived: Vec<String>,
    pub span: String,
    pub span_widened: String,
    pub unverified: bool,
    pub source_url: String,
    pub source_hash: String,
    pub stated_duration: Option<i64>,
    pub stripped: BTreeMap<String, String>,
    pub derived_basis: BTreeMap<String, String>,
}

impl Row {
    pub fn mark_derived(&mut self, name: &str) {
        if !self.derived.iter().any(|d| d == name) {
            self.derived.push(name.to_string());
        }
    }

    pub fn unattributed(&self) -> bool {
        self.derived.iter().any(|d| d == "fare")
    }

    pub fn duration(&self) -> Option<i64> {
        Some((self.arr? - self.dep?).rem_euclid(1440))
    }

    pub fn overnight(&self) -> bool {
        match (self.dep, self.arr) {
            (Some(d), Some(a)) => a < d,
            _ => false,
        }
    }

    /// Reconstruct a stored `Row` where money is already in paise (falling back
    /// to rupee parsing when a caller passes a formatted string).
    pub fn from_dict(d: &Value) -> Self {
        let mut r = Row {
            dep: clock_value(d.get("dep")),
            arr: clock_value(d.get("arr")),
            flight: val_to_string(d.get("flight"))
                .trim()
                .to_ascii_uppercase()
                .replace('-', " "),
            airline: val_to_string(d.get("airline")).trim().to_string(),
            fare: match d.get("fare") {
                None | Some(Value::Null) => None,
                Some(Value::String(s)) if s.is_empty() => None,
                Some(Value::Number(n)) => n.as_i64(),
                Some(Value::String(s)) => s.parse::<i64>().ok().or_else(|| paise(s)),
                _ => None,
            },
            fare_also: d
                .get("fare_also")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(|x| match x {
                            Value::Number(n) => n.as_i64().filter(|&p| p > 0),
                            Value::String(s) => paise(s).filter(|&p| p > 0),
                            _ => None,
                        })
                        .collect()
                })
                .unwrap_or_default(),
            fare_from: d.get("fare_from").and_then(Value::as_bool).unwrap_or(false),
            stops: match d.get("stops") {
                None | Some(Value::Null) => None,
                Some(Value::Number(n)) => n.as_i64(),
                Some(Value::String(s)) if !s.is_empty() => s.trim().parse::<i64>().ok(),
                _ => None,
            },
            fare_source: val_to_string(d.get("fare_source")).trim().to_string(),
            date: val_to_string(d.get("date")).trim().to_string(),
            derived: d
                .get("derived")
                .and_then(Value::as_array)
                .map(|arr| {
                    let mut out = Vec::new();
                    for x in arr {
                        let s = val_to_string(Some(x));
                        if !s.is_empty() && !out.contains(&s) {
                            out.push(s);
                        }
                    }
                    out
                })
                .unwrap_or_default(),
            span: val_to_string(d.get("span")).trim().to_string(),
            span_widened: val_to_string(d.get("span_widened")).trim().to_string(),
            unverified: false,
            source_url: val_to_string(d.get("source_url")).trim().to_string(),
            source_hash: val_to_string(d.get("source_hash")).trim().to_string(),
            stated_duration: duration_minutes(d.get("stated_duration")),
            stripped: d
                .get("stripped")
                .and_then(Value::as_object)
                .map(|m| {
                    m.iter()
                        .map(|(k, v)| (k.clone(), val_to_string(Some(v))))
                        .collect()
                })
                .unwrap_or_default(),
            derived_basis: d
                .get("derived_basis")
                .and_then(Value::as_object)
                .map(|m| {
                    m.iter()
                        .map(|(k, v)| (k.clone(), val_to_string(Some(v))))
                        .collect()
                })
                .unwrap_or_default(),
        };
        r.unverified = d
            .get("unverified")
            .and_then(Value::as_bool)
            .unwrap_or_else(|| r.span.is_empty());
        if d.get("unattributed").and_then(Value::as_bool).unwrap_or(false)
            || (r.fare.is_some() && r.fare_source.is_empty())
        {
            r.mark_derived("fare");
        }
        r
    }

    /// Serialise to the store format (times in minutes from midnight, money in paise).
    pub fn to_dict(&self) -> Value {
        let mut derived = self.derived.clone();
        derived.sort();
        json!({
            "dep": self.dep,
            "arr": self.arr,
            "flight": self.flight,
            "airline": self.airline,
            "fare": self.fare,
            "fare_also": self.fare_also,
            "fare_from": self.fare_from,
            "stops": self.stops,
            "span_widened": self.span_widened,
            "fare_source": self.fare_source,
            "date": self.date,
            "unattributed": self.unattributed(),
            "derived": derived,
            "span": self.span,
            "unverified": self.unverified,
            "source_url": self.source_url,
            "source_hash": self.source_hash,
            "stated_duration": self.stated_duration,
            "stripped": self.stripped,
            "derived_basis": self.derived_basis,
        })
    }
}

fn resolve_cited(src: &str, cited: &[String]) -> String {
    let s = src.trim();
    if s.is_empty() {
        return String::new();
    }
    let s_low = s.to_ascii_lowercase();
    for c in cited {
        let c_low = c.to_ascii_lowercase();
        if c_low.contains(&s_low) || s_low.contains(&c_low) {
            return s.to_string();
        }
    }
    let words: Vec<String> = re_words4()
        .find_iter(&s_low)
        .map(|m| m.as_str().to_string())
        .filter(|w| !matches!(w.as_str(), "the" | "and" | "from" | "with" | "page" | "site"))
        .collect();
    if words.is_empty() {
        return String::new();
    }
    for c in cited {
        let hay = c.to_ascii_lowercase();
        if words.iter().any(|w| hay.contains(w.as_str())) {
            return c.clone();
        }
    }
    String::new()
}

/// Accept or reject one proposed row dict against shape rules, airline codes,
/// cited sources, and (when provided) verbatim stored page text.
pub fn accept(
    raw: &Value,
    cited_sources: Option<&[String]>,
    codes: Option<&BTreeMap<String, String>>,
    span_text: Option<&str>,
) -> (Option<Row>, Vec<Problem>) {
    let Some(obj) = raw.as_object() else {
        return (None, vec![Problem::shape("not a row", "row")]);
    };
    let cited = cited_sources.unwrap_or(&[]);
    let mut problems = Vec::new();

    for key in ["dep", "arr", "fare", "flight", "airline"] {
        if !is_blank(obj.get(key)) {
            let s = val_to_string(obj.get(key));
            if re_two_values().is_match(&s) {
                problems.push(Problem::shape(
                    format!("the {key} cell holds two values ({s}): a cell holds one"),
                    key,
                ));
            }
        }
    }

    let dep = clock_value(obj.get("dep"));
    let arr = clock_value(obj.get("arr"));
    if !is_blank(obj.get("dep")) && dep.is_none() {
        problems.push(Problem::shape(
            format!("the departure {:?} is not one time", val_to_string(obj.get("dep"))),
            "dep",
        ));
    }
    if !is_blank(obj.get("arr")) && arr.is_none() {
        problems.push(Problem::shape(
            format!("the arrival {:?} is not one time", val_to_string(obj.get("arr"))),
            "arr",
        ));
    }
    if let (Some(d), Some(a)) = (dep, arr) {
        let span = (a - d).rem_euclid(1440);
        if span == 0 || span > 12 * 60 {
            problems.push(Problem::shape(
                format!("{} to {} is not a flight", hhm(d), hhm(a)),
                "arr",
            ));
        }
    }

    let mut flight = norm_ws(&val_to_string(obj.get("flight")).to_ascii_uppercase().replace('-', " "));
    let mut strip: BTreeMap<String, String> = obj
        .get("stripped")
        .and_then(Value::as_object)
        .map(|m| {
            m.iter()
                .map(|(k, v)| (k.clone(), val_to_string(Some(v))))
                .collect()
        })
        .unwrap_or_default();

    if !flight.is_empty() && !re_flight().is_match(&flight) && !re_flight3().is_match(&flight) {
        strip.insert("flight".to_string(), "not a flight number".to_string());
        flight.clear();
    }
    if !flight.is_empty() {
        let is_known = |code: &str| match codes {
            Some(map) => map.contains_key(code),
            None => AIRLINES.iter().any(|&(k, _)| k == code),
        };
        if let Some(cap) = re_flight().captures(&flight) {
            if !is_known(&cap[1]) {
                problems.push(Problem::shape(
                    format!("{flight} is not an airline code any schedule uses"),
                    "flight",
                ));
            }
        } else if re_flight3().is_match(&flight) {
            problems.push(Problem::shape(
                format!("{flight} is not an airline code any schedule uses"),
                "flight",
            ));
        }
    }

    let fare_raw = if is_blank(obj.get("fare")) {
        String::new()
    } else {
        val_to_string(obj.get("fare"))
    };
    let mut fare_i: Option<i64> = None;
    let mut fare_also: Vec<i64> = Vec::new();
    if !fare_raw.is_empty() {
        match paise(&fare_raw) {
            Some(p) if p <= 0 => {
                problems.push(Problem::shape("a fare of zero is not a fare", "fare"));
            }
            Some(p) => fare_i = Some(p),
            None => {
                let nums = fare_numbers(&fare_raw);
                if nums.len() == 2 {
                    fare_i = Some(nums[0]);
                    fare_also = nums[1..].to_vec();
                } else {
                    problems.push(Problem::shape(
                        format!("the fare {fare_raw:?} is not one number"),
                        "fare",
                    ));
                }
            }
        }
    }

    let airline_raw = val_to_string(obj.get("airline")).trim().to_string();
    if flight.is_empty() && airline_raw.is_empty() {
        problems.push(Problem::shape(
            "the row names neither a flight nor an airline, so it does not identify one",
            "row",
        ));
    }

    let quoted = val_to_string(obj.get("span")).trim().to_string();
    let mut span = quoted.clone();
    let page = span_text.map(norm_ws).unwrap_or_default();
    let url = val_to_string(obj.get("source_url")).trim().to_string();

    let mut page_failed: BTreeSet<&'static str> = BTreeSet::new();
    let mut air_derived = false;
    let mut air_basis = String::new();

    if !page.is_empty() {
        let mut checks: Vec<(&'static str, String)> = vec![
            ("flight", flight.clone()),
            ("dep", dep.map(|m| m.to_string()).unwrap_or_default()),
            ("arr", arr.map(|m| m.to_string()).unwrap_or_default()),
            ("fare", fare_raw.clone()),
        ];
        let mut air = airline_raw.clone();
        if !air.is_empty() && on_page(&page, "airline", &air) {
            air.clear();
        } else if !air.is_empty() && !flight.is_empty() {
            let (basis, why) = derive_airline(&page, &flight, &air, codes);
            if !basis.is_empty() {
                air_derived = true;
                air_basis = basis;
                air.clear();
            } else if !designator_in(&page, &flight) {
                let cite_note = if url.is_empty() {
                    String::new()
                } else {
                    format!(" ({url})")
                };
                problems.push(Problem::new(
                    format!("the airline {air} is not in the page this row cites{cite_note}, and {why}"),
                    "evidence",
                    "airline",
                    "page",
                ));
                air.clear();
            } else {
                strip.insert("airline".to_string(), CARRIED_NO_BASIS.to_string());
                air.clear();
            }
        }
        if !air.is_empty() {
            checks.push(("airline", air));
        }
        for (field, value) in checks {
            if value.is_empty() || on_page(&page, field, &value) {
                continue;
            }
            if field == "airline" && flight.is_empty() {
                page_failed.insert(field);
                let cite_note = if url.is_empty() {
                    String::new()
                } else {
                    format!(" ({url})")
                };
                problems.push(Problem::new(
                    format!(
                        "the airline {value} is not in the page this row cites{cite_note}, so that field was not read from the page it names"
                    ),
                    "evidence",
                    field,
                    "page",
                ));
                continue;
            }
            page_failed.insert(field);
            strip.insert(
                field.to_string(),
                if !field_on_page(&page, field) {
                    NOT_STATED.to_string()
                } else {
                    CARRIED_NO_BASIS.to_string()
                },
            );
        }
    }

    if !span.is_empty() {
        if let Some(raw_page) = span_text {
            let needle = norm_ws(&span);
            if page.is_empty() {
                problems.push(Problem::new(
                    "the page this row came from is not held, so its span cannot be checked",
                    "provenance",
                    "source",
                    "",
                ));
            } else if !page.contains(&needle) {
                let mut widened = String::new();
                if !flight.is_empty() {
                    let mut vals: Vec<(&str, String)> = vec![("flight", flight.clone())];
                    if let Some(d) = dep {
                        vals.push(("dep", d.to_string()));
                    }
                    if let Some(a) = arr {
                        vals.push(("arr", a.to_string()));
                    }
                    if let Some(fi) = fare_i {
                        vals.push(("fare", money(fi)));
                    }
                    let mut cands: Vec<String> = raw_page
                        .lines()
                        .filter(|ln| designator_in(ln, &flight))
                        .map(ToString::to_string)
                        .collect();
                    let phys_len = cands.len();
                    for ln in page_lines_for(&page, &flight) {
                        if !cands[..phys_len].contains(&ln) {
                            cands.push(ln);
                        }
                    }
                    for ln in page_block_for(raw_page, &flight) {
                        if !cands[..phys_len].contains(&ln) {
                            cands.push(ln);
                        }
                    }
                    for ln in cands {
                        let whole = norm_ws(&ln);
                        let others: BTreeSet<String> = re_flight_on_any()
                            .find_iter(&whole)
                            .map(|m| {
                                m.as_str()
                                    .to_ascii_uppercase()
                                    .chars()
                                    .filter(|c| !c.is_whitespace() && *c != '-')
                                    .collect()
                            })
                            .collect();
                        if others.len() > 1 {
                            continue;
                        }
                        if vals.iter().all(|(f, v)| v.is_empty() || on_page(&whole, f, v)) {
                            widened = whole;
                            break;
                        }
                    }
                }
                if !widened.is_empty() {
                    span = widened;
                } else {
                    let cite_note = if url.is_empty() {
                        String::new()
                    } else {
                        format!(" ({url})")
                    };
                    problems.push(Problem::new(
                        format!(
                            "the text this row quotes is not in the page it cites{cite_note}, and its values are not on the page's line for this flight either: the row was not read off the page it cites"
                        ),
                        "evidence",
                        "source",
                        "page",
                    ));
                }
            } else if !flight.is_empty() {
                let mut vals: Vec<(&str, String)> = vec![("flight", flight.clone())];
                if let Some(d) = dep {
                    vals.push(("dep", d.to_string()));
                }
                if let Some(a) = arr {
                    vals.push(("arr", a.to_string()));
                }
                if let Some(fi) = fare_i {
                    vals.push(("fare", money(fi)));
                }
                for ln in page_lines_for(raw_page, &flight) {
                    let whole = norm_ws(&ln);
                    if !(whole.starts_with(&needle) && whole.len() > needle.len()) {
                        continue;
                    }
                    if vals.iter().all(|(f, v)| v.is_empty() || on_page(&whole, f, v)) {
                        span = whole;
                        break;
                    }
                    problems.push(Problem::new(
                        format!(
                            "the quote stops before the end of the page's line for {flight}: quote the whole line, {whole:?}, so the row's evidence is the row the page prints"
                        ),
                        "evidence",
                        "span",
                        "",
                    ));
                    break;
                }
            }
        }

        let widen = |span: &mut String, field: &str, value: &str| -> bool {
            if page.is_empty() || flight.is_empty() || !on_page(&page, field, value) {
                return false;
            }
            for ln in page_lines_for(&page, &flight) {
                if on_page(&ln, field, value) {
                    *span = norm_ws(&ln);
                    return true;
                }
            }
            false
        };

        for (field, val_opt, shown) in [
            ("dep", dep.map(|m| m.to_string()), dep.map(hhm).unwrap_or_default()),
            ("arr", arr.map(|m| m.to_string()), arr.map(hhm).unwrap_or_default()),
            ("flight", Some(flight.clone()), flight.clone()),
        ] {
            let value = val_opt.unwrap_or_default();
            if value.is_empty() || page_failed.contains(field) {
                continue;
            }
            if !on_page(&span, field, &value) {
                widen(&mut span, field, &value);
            }
            if !on_page(&span, field, &value) {
                problems.push(Problem::new(
                    format!(
                        "the {field} {shown} is not in the span this row quoted, and not on the page it cites either: read the value off the page, or quote the page's whole line for this flight"
                    ),
                    "evidence",
                    field,
                    "",
                ));
            }
        }
        if let Some(fi) = fare_i {
            if !page_failed.contains("fare") {
                let money_s = money(fi);
                let want: String = money_s.chars().filter(|c| c.is_ascii_digit()).collect();
                let digits: String = span.chars().filter(|c| c.is_ascii_digit()).collect();
                if !want.is_empty() && !digits.contains(&want) {
                    widen(&mut span, "fare", &money_s);
                    let digits_after: String = span.chars().filter(|c| c.is_ascii_digit()).collect();
                    if !digits_after.contains(&want) {
                        problems.push(Problem::new(
                            format!(
                                "the fare {money_s} is not in the span this row quoted and not on the page it cites either: read the fare off the page, or quote the page's whole line for this flight"
                            ),
                            "evidence",
                            "fare",
                            "",
                        ));
                    }
                }
            }
        }
    }

    let has_flight = !flight.is_empty() && !strip.contains_key("flight");
    let has_air = !airline_raw.is_empty() && !strip.contains_key("airline");
    if (strip.contains_key("flight") || strip.contains_key("airline")) && !has_flight && !has_air {
        problems.push(Problem::shape(
            "the row names neither a flight nor an airline that the page it cites carries, so it does not identify one",
            "row",
        ));
    }

    let mut src = val_to_string(obj.get("fare_source")).trim().to_string();
    if !src.is_empty() && !cited.is_empty() {
        let resolved = resolve_cited(&src, cited);
        if resolved.is_empty() {
            problems.push(Problem::new(
                format!("the fare is attributed to {src}, which the document does not cite"),
                "provenance",
                "fare",
                "",
            ));
        } else {
            src = resolved;
        }
    }

    if !problems.is_empty() {
        return (None, problems);
    }

    let dval = val_to_string(obj.get("duration"));
    let stated_duration = if !dval.is_empty() && !page.is_empty() && on_page(&page, "duration", &dval)
    {
        duration_minutes_str(&dval)
    } else {
        None
    };

    let mut row = Row {
        dep,
        arr,
        flight: if strip.contains_key("flight") {
            String::new()
        } else {
            flight
        },
        airline: if strip.contains_key("airline") {
            String::new()
        } else {
            airline_raw
        },
        fare: fare_i,
        fare_also,
        fare_from: fare_from(&fare_raw),
        stops: match obj.get("stops") {
            None | Some(Value::Null) => None,
            Some(Value::Number(n)) => n.as_i64(),
            Some(Value::String(s)) if !s.is_empty() => s.trim().parse::<i64>().ok(),
            _ => None,
        },
        fare_source: src,
        date: val_to_string(obj.get("date")).trim().to_string(),
        derived: if air_derived {
            vec!["airline".to_string()]
        } else {
            Vec::new()
        },
        span_widened: if norm_ws(&span) != norm_ws(&quoted) {
            quoted
        } else {
            String::new()
        },
        unverified: span.is_empty(),
        span,
        source_url: url,
        source_hash: val_to_string(obj.get("source_hash")).trim().to_string(),
        stated_duration,
        stripped: strip,
        derived_basis: if !air_basis.is_empty() {
            let mut m = BTreeMap::new();
            m.insert("airline".to_string(), air_basis);
            m
        } else {
            BTreeMap::new()
        },
    };
    if row.fare.is_some() && row.fare_source.is_empty() {
        row.mark_derived("fare");
    }
    (Some(row), Vec::new())
}

pub fn accept_all(
    raws: &[Value],
    cited_sources: Option<&[String]>,
    codes: Option<&BTreeMap<String, String>>,
) -> (Vec<Row>, Vec<(Value, Vec<Problem>)>) {
    let mut rows = Vec::new();
    let mut rejected = Vec::new();
    for raw in raws {
        if !raw.is_object() {
            rejected.push((raw.clone(), vec![Problem::shape("not a row", "row")]));
            continue;
        }
        let (row, problems) = accept(raw, cited_sources, codes, None);
        match row {
            Some(r) => rows.push(r),
            None => rejected.push((raw.clone(), problems)),
        }
    }
    (rows, rejected)
}

/// Designators accepted from outside the domestic core set.
pub fn rare_designators(rows: &[Row]) -> Vec<String> {
    let mut out = Vec::new();
    for r in rows {
        if let Some(cap) = re_flight().captures(&r.flight) {
            if !CORE_DESIGNATORS.contains(&&cap[1]) && !out.contains(&r.flight) {
                out.push(r.flight.clone());
            }
        }
    }
    out
}

fn amounts_in(value: &str) -> BTreeSet<String> {
    re_number()
        .find_iter(value)
        .map(|m| m.as_str().replace(',', ""))
        .collect()
}

/// Values in `text` that `rows` (as stored JSON dicts or caller dicts) do not
/// hold, plus `"rows from <day>"` when `today` is given and all rows are older.
pub fn answer_check(text: &str, rows: &[Value], today: Option<&str>) -> Vec<String> {
    if text.is_empty() || rows.is_empty() {
        return Vec::new();
    }
    let mut known_flights = BTreeSet::new();
    let mut known_money = BTreeSet::new();
    let mut dates = BTreeSet::new();
    for r in rows {
        let Some(obj) = r.as_object() else { continue };
        let is_stored = obj.contains_key("airline")
            || obj.contains_key("fare_source")
            || obj.contains_key("unattributed");
        if is_stored {
            let row = Row::from_dict(r);
            if !row.flight.is_empty() {
                known_flights.insert(row.flight.replace(' ', "").to_ascii_uppercase());
            }
            if !row.date.is_empty() {
                dates.insert(row.date.clone());
            }
            for v in cell_values(&row).values() {
                known_money.extend(amounts_in(v));
            }
        } else {
            if let Some(f) = obj.get("flight").and_then(Value::as_str) {
                if !f.is_empty() {
                    known_flights.insert(f.replace(' ', "").to_ascii_uppercase());
                }
            }
            if let Some(d) = obj.get("date").and_then(Value::as_str) {
                if !d.is_empty() {
                    dates.insert(d.to_string());
                }
            }
            for v in obj.values() {
                known_money.extend(amounts_in(&val_to_string(Some(v))));
            }
        }
    }
    check_answer_tokens(text, &known_flights, &known_money, &dates, today)
}

pub fn answer_check_rows(text: &str, rows: &[Row], today: Option<&str>) -> Vec<String> {
    if text.is_empty() || rows.is_empty() {
        return Vec::new();
    }
    let mut known_flights = BTreeSet::new();
    let mut known_money = BTreeSet::new();
    let mut dates = BTreeSet::new();
    for row in rows {
        if !row.flight.is_empty() {
            known_flights.insert(row.flight.replace(' ', "").to_ascii_uppercase());
        }
        if !row.date.is_empty() {
            dates.insert(row.date.clone());
        }
        for v in cell_values(row).values() {
            known_money.extend(amounts_in(v));
        }
    }
    check_answer_tokens(text, &known_flights, &known_money, &dates, today)
}

fn check_answer_tokens(
    text: &str,
    known_flights: &BTreeSet<String>,
    known_money: &BTreeSet<String>,
    dates: &BTreeSet<String>,
    today: Option<&str>,
) -> Vec<String> {
    let mut out = Vec::new();
    for cap in re_desig_bare().captures_iter(text) {
        let full = cap.get(0).unwrap();
        let prev_ok = text[..full.start()]
            .chars()
            .next_back()
            .map_or(true, |c| !c.is_alphanumeric() && c != '_' && c != ',' && c != '.');
        let next_ok = text[full.end()..]
            .chars()
            .next()
            .map_or(true, |c| !c.is_ascii_digit() && c != ',' && c != '.');
        if !prev_ok || !next_ok {
            continue;
        }
        let code = format!("{}{}", &cap[1], &cap[2]).to_ascii_uppercase();
        if !known_flights.contains(&code) {
            out.push(full.as_str().to_string());
        }
    }
    for cap in re_money_claim().captures_iter(text) {
        let num = cap[1].replace(',', "");
        if !known_money.contains(&num) {
            out.push(cap.get(0).unwrap().as_str().to_string());
        }
    }
    if let Some(today_s) = today {
        if !dates.is_empty() && !dates.contains(today_s) {
            let day = dates.iter().next_back().cloned().unwrap_or_default();
            let said = dates.iter().any(|d| text.contains(d.as_str()))
                || dates
                    .iter()
                    .any(|d| d.len() >= 2 && text.contains(&d[d.len() - 2..]));
            if !said {
                out.push(format!("rows from {day}"));
            }
        }
    }
    out
}

pub fn in_window(rows: &[Row], lo: i64, hi: i64) -> Vec<Row> {
    rows.iter()
        .filter(|r| r.dep.is_some_and(|d| d >= lo && d <= hi))
        .cloned()
        .collect()
}

pub fn is_placeholder(value: &str) -> bool {
    re_placeholder().is_match(value)
}

/// Every printed cell value derived strictly from `row`'s own fields.
pub fn cell_values(row: &Row) -> BTreeMap<&'static str, String> {
    let dur = row.stated_duration.or_else(|| row.duration());
    let fare = match row.fare {
        None => NOT_STATED.to_string(),
        Some(p) => {
            let mut parts = vec![money(p)];
            for &extra in &row.fare_also {
                if extra > 0 {
                    parts.push(money(extra));
                }
            }
            let mut s = parts.join(", ");
            if row.fare_from {
                s.push_str(" onwards");
            }
            if row.unattributed() {
                s.push_str(" (not confirmed)");
            }
            s
        }
    };
    let mut arr = row
        .arr
        .map(hhm)
        .unwrap_or_else(|| NOT_STATED.to_string());
    if row.overnight() {
        arr.push_str(" +1");
    }
    let mut airline = if row.airline.is_empty() {
        NOT_STATED.to_string()
    } else {
        row.airline.clone()
    };
    if !row.airline.is_empty() && row.derived.iter().any(|d| d == "airline") {
        let code = row.flight.split_whitespace().next().unwrap_or("");
        if code.is_empty() {
            airline.push_str(" (from the code)");
        } else {
            airline.push_str(&format!(" (from the code {code})"));
        }
    }
    let mut map = BTreeMap::new();
    map.insert(
        "flight",
        if row.flight.is_empty() {
            NOT_STATED.to_string()
        } else {
            row.flight.clone()
        },
    );
    map.insert("airline", airline);
    map.insert(
        "dep",
        row.dep.map(hhm).unwrap_or_else(|| NOT_STATED.to_string()),
    );
    map.insert("arr", arr);
    map.insert(
        "duration",
        dur.map(|m| format!("{}h {:02}m", m / 60, m.rem_euclid(60)))
            .unwrap_or_else(|| NOT_STATED.to_string()),
    );
    map.insert("fare", fare);
    map
}

/// Whether free text may appear in a user-facing document (never internal process talk).
pub fn register_ok(text: &str) -> bool {
    !re_not_his().is_match(text)
}

pub fn strip_note(rows: &[Row]) -> String {
    if rows.is_empty() {
        return String::new();
    }
    let mut states: BTreeMap<String, String> = BTreeMap::new();
    let mut fields: Vec<String> = Vec::new();
    for r in rows {
        for (f, st) in &r.stripped {
            states.insert(f.clone(), st.clone());
            if !fields.contains(f) {
                fields.push(f.clone());
            }
        }
    }
    if fields.is_empty() {
        return String::new();
    }
    let names: Vec<&str> = fields
        .iter()
        .map(|f| match f.as_str() {
            "aircraft" => "aircraft type",
            "stops" => "number of stops",
            other => other,
        })
        .collect();
    let what = if names.len() == 1 {
        names[0].to_string()
    } else {
        format!(
            "{} and {}",
            names[..names.len() - 1].join(", "),
            names[names.len() - 1]
        )
    };
    let n = rows
        .iter()
        .filter(|r| fields.iter().any(|f| r.stripped.contains_key(f)))
        .count();
    let mut pages: Vec<&str> = Vec::new();
    for r in rows {
        if !r.source_url.is_empty() && !pages.contains(&r.source_url.as_str()) {
            pages.push(r.source_url.as_str());
        }
    }
    let plural = pages.len() > 1;
    let searched = if pages.is_empty() {
        "the page this table was built from".to_string()
    } else if plural {
        format!("the {} pages this table was built from", pages.len())
    } else {
        format!("the page {} this table was built from", pages[0])
    };
    let basis = states.get(&fields[0]).map(String::as_str).unwrap_or("");
    let said = if basis == "not a flight number" {
        format!(
            "{n} of the {} rows put a name where the {what} belongs, and a name is not a flight number, so it is left out",
            rows.len()
        )
    } else if basis == CARRIED_NO_BASIS {
        format!(
            "{n} of the {} rows carried a value for it that {searched} {} not state, so it is left out",
            rows.len(),
            if plural { "do" } else { "does" }
        )
    } else {
        format!("it is not stated in {searched}")
    };
    format!("The {what} is not shown: {said}.")
}

fn set_rule(n: usize, text: String) -> Problem {
    Problem::new(format!("[{}] {text}", SET_RULES[n]), "set", "row", "")
}

fn identity(r: &Row) -> String {
    if !r.flight.trim().is_empty() {
        return r.flight.trim().to_string();
    }
    if !r.airline.trim().is_empty() {
        if let Some(d) = r.dep {
            return format!("{} {}", r.airline.trim(), hhm(d));
        }
    }
    String::new()
}

/// Contradictions across an assembled row set.
pub fn check_set(rows: &[Row]) -> Vec<Problem> {
    let mut out = Vec::new();
    let mut by_flight: BTreeMap<String, Vec<&Row>> = BTreeMap::new();
    for r in rows {
        let fl = identity(r);
        if !fl.is_empty() {
            by_flight.entry(fl).or_default().push(r);
        }
    }
    for (fl, group) in by_flight {
        if group.len() < 2 {
            continue;
        }
        let deps: BTreeSet<i64> = group.iter().filter_map(|r| r.dep).collect();
        let arrs: BTreeSet<i64> = group.iter().filter_map(|r| r.arr).collect();
        if deps.len() > 1 || arrs.len() > 1 {
            let shown: Vec<String> = group
                .iter()
                .take(3)
                .map(|r| {
                    format!(
                        "{} to {}",
                        r.dep.map(hhm).unwrap_or_else(|| "--".to_string()),
                        r.arr.map(hhm).unwrap_or_else(|| "--".to_string())
                    )
                })
                .collect();
            out.push(set_rule(
                0,
                format!(
                    "{fl} is listed {} times with different times ({}); one flight number is one flight",
                    group.len(),
                    shown.join(", ")
                ),
            ));
        }
    }
    let nonstop: Vec<&Row> = rows
        .iter()
        .filter(|r| r.stops == Some(0) && r.duration().is_some())
        .collect();
    let stopped_best = rows
        .iter()
        .filter(|r| r.stops.is_some_and(|s| s > 0))
        .filter_map(Row::duration)
        .min();
    if let Some(best) = stopped_best {
        for r in nonstop {
            let dur = r.duration().unwrap();
            if dur > best {
                out.push(set_rule(
                    1,
                    format!(
                        "{} is labelled non-stop and takes {} where a row with stops takes {} on the same route",
                        if r.flight.is_empty() { "a row" } else { &r.flight },
                        hm(Some(dur)),
                        hm(Some(best))
                    ),
                ));
            }
        }
    }
    for r in rows {
        if let (Some(stated), Some(dur)) = (r.stated_duration, r.duration()) {
            if (stated - dur).abs() > 5 {
                out.push(set_rule(
                    2,
                    format!(
                        "{} says {stated} and its own times {} to {} are {}",
                        if r.flight.is_empty() { "a row" } else { &r.flight },
                        r.dep.map(hhm).unwrap_or_default(),
                        r.arr.map(hhm).unwrap_or_default(),
                        hm(Some(dur))
                    ),
                ));
            }
        }
    }
    out
}

pub fn checked_close(rows: &[Row], set_checked: bool) -> String {
    let mut derived: Vec<String> = Vec::new();
    let mut stripped: BTreeSet<String> = BTreeSet::new();
    for r in rows {
        for f in &r.derived {
            if !derived.contains(f) {
                derived.push(f.clone());
            }
        }
        for k in r.stripped.keys() {
            stripped.insert(k.clone());
        }
    }
    derived.sort();

    if FIELDS.iter().any(|f| stripped.contains(*f)) {
        let kept: Vec<&str> = FIELDS
            .iter()
            .copied()
            .filter(|f| !stripped.contains(*f))
            .collect();
        if kept.is_empty() {
            return String::new();
        }
        let named: Vec<&str> = kept
            .iter()
            .map(|f| match *f {
                "flight" => "flight number",
                "airline" => "airline",
                "dep" => "departure time",
                "arr" => "arrival time",
                "duration" => "duration",
                "fare" => "fare",
                other => other,
            })
            .collect();
        let what = if named.len() == 1 {
            named[0].to_string()
        } else {
            format!(
                "{} and {}",
                named[..named.len() - 1].join(", "),
                named[named.len() - 1]
            )
        };
        let verb = if named.len() == 1 { "is" } else { "are" };
        return format!("The {what} above {verb} checked against the pages cited.");
    }

    if derived.is_empty() {
        return if set_checked {
            "Everything above is checked against the pages it cites, and the rows agree with each other.".to_string()
        } else {
            "Everything above is checked against the pages it cites.".to_string()
        };
    }

    let held = "The flight number and the times above are checked against the pages cited.";
    if derived.as_slice() == ["fare"] {
        return format!("{held} The fare is not.");
    }
    if derived.as_slice() == ["airline"] {
        let n = rows
            .iter()
            .filter(|r| r.derived.iter().any(|d| d == "airline"))
            .count();
        let mut codes: Vec<&str> = Vec::new();
        for r in rows {
            if r.derived.iter().any(|d| d == "airline") {
                if let Some(c) = r.flight.split_whitespace().next() {
                    if !codes.contains(&c) {
                        codes.push(c);
                    }
                }
            }
        }
        let which = if n == 1 {
            "on this row".to_string()
        } else {
            format!("on {n} of these rows")
        };
        let code_tail = if codes.is_empty() {
            String::new()
        } else {
            let take: Vec<&str> = codes.into_iter().take(4).collect();
            format!(" {}", take.join(", "))
        };
        return format!(
            "{held} The airline name is not checked {which}: it is the name that goes with the flight code{code_tail} the page shows."
        );
    }
    let names: Vec<String> = derived
        .iter()
        .map(|f| match f.as_str() {
            "fare" => "the fare".to_string(),
            "airline" => "the airline name".to_string(),
            other => format!("the {other}"),
        })
        .collect();
    if names.len() == 1 {
        let mut chars = names[0].chars();
        let cap = match chars.next() {
            Some(c) => format!("{}{}", c.to_ascii_uppercase(), chars.as_str()),
            None => String::new(),
        };
        return format!("{held} {cap} is not.");
    }
    let head = names[..names.len() - 1].join(", ");
    let mut chars = head.chars();
    let cap_head = match chars.next() {
        Some(c) => format!("{}{}", c.to_ascii_uppercase(), chars.as_str()),
        None => String::new(),
    };
    format!("{held} {cap_head} and {} are not.", names[names.len() - 1])
}

/// Render a markdown pipe table strictly from the accepted rows and optional
/// reader-register notes.
pub fn render_body(rows: &[Row], notes: &[&str]) -> String {
    if rows.is_empty() {
        return "No rows to list.".to_string();
    }
    let mut table = Vec::with_capacity(rows.len());
    for r in rows {
        let mut vals = cell_values(r);
        for f in r.stripped.keys() {
            if let Some(slot) = vals.get_mut(f.as_str()) {
                *slot = NOT_STATED.to_string();
            }
        }
        for f in FIELDS {
            if let Some(slot) = vals.get_mut(f) {
                if is_placeholder(slot) {
                    *slot = NOT_STATED.to_string();
                }
            }
        }
        table.push(vals);
    }
    let cols: Vec<&'static str> = FIELDS
        .iter()
        .copied()
        .filter(|&f| {
            !(table.iter().all(|v| v.get(f).map(String::as_str) == Some(NOT_STATED))
                && rows.iter().any(|r| r.stripped.contains_key(f)))
        })
        .collect();
    if cols.is_empty() {
        return "No rows to list.".to_string();
    }
    fn head(f: &str) -> &str {
        match f {
            "flight" => "Flight",
            "airline" => "Airline",
            "dep" => "Departs",
            "arr" => "Arrives",
            "duration" => "Duration",
            "fare" => "Fare",
            other => other,
        }
    }
    let mut out = vec![
        format!(
            "| {} |",
            cols.iter().map(|c| head(c)).collect::<Vec<_>>().join(" | ")
        ),
        format!("| {} |", cols.iter().map(|_| "---").collect::<Vec<_>>().join(" | ")),
    ];
    for vals in &table {
        let cells: Vec<&str> = cols
            .iter()
            .map(|c| vals.get(c).map(String::as_str).unwrap_or(NOT_STATED))
            .collect();
        out.push(format!("| {} |", cells.join(" | ")));
    }
    for n in notes {
        let trimmed = n.trim();
        if trimmed.is_empty() || !register_ok(trimmed) {
            continue;
        }
        out.push(String::new());
        out.push(trimmed.to_string());
    }
    out.join("\n")
}

fn contains_word(hay: &str, needle: &str) -> bool {
    if needle.is_empty() {
        return false;
    }
    let is_word = |c: char| c.is_alphanumeric() || c == '_';
    let mut from = 0usize;
    while let Some(rel) = hay[from..].find(needle) {
        let start = from + rel;
        let end = start + needle.len();
        let before_ok = hay[..start].chars().next_back().map_or(true, |c| !is_word(c));
        let after_ok = hay[end..].chars().next().map_or(true, |c| !is_word(c));
        if before_ok && after_ok {
            return true;
        }
        from = start + hay[start..].chars().next().map_or(1, char::len_utf8);
    }
    false
}

/// Detect whether the cited page says it covers exactly one airline.
pub fn page_scope(page: &str) -> (String, String) {
    let lines: Vec<&str> = page
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect();
    if lines.is_empty() {
        return (String::new(), String::new());
    }
    let mut cands: Vec<&str> = lines
        .iter()
        .take(120)
        .copied()
        .filter(|ln| re_scope_line().is_match(ln))
        .collect();
    if let Some(&head) = lines.iter().take(12).find(|ln| ln.len() <= 90) {
        if !cands.contains(&head) {
            cands.insert(0, head);
        }
    }
    let mut airline_names: BTreeMap<String, &'static str> = BTreeMap::new();
    for &(_, nm) in AIRLINES {
        airline_names.entry(nm.to_ascii_lowercase()).or_insert(nm);
    }
    let mut seen: Vec<&'static str> = Vec::new();
    for ln in cands {
        let low = ln.to_ascii_lowercase();
        let mut names: Vec<&'static str> = airline_names
            .iter()
            .filter(|(k, _)| contains_word(&low, k))
            .map(|(_, &nm)| nm)
            .collect();
        let copy = names.clone();
        names.retain(|nm| {
            let nl = nm.to_ascii_lowercase();
            !copy.iter().any(|other| {
                *other != *nm && other.to_ascii_lowercase().contains(&nl)
            })
        });
        if names.len() > 1 {
            return (String::new(), String::new());
        }
        if names.len() == 1 && !seen.contains(&names[0]) {
            seen.push(names[0]);
        }
    }
    if seen.len() == 1 {
        (
            seen[0].to_string(),
            "the page names one airline and no other".to_string(),
        )
    } else {
        (String::new(), String::new())
    }
}

/// One-line covering sentence built strictly from `rows`.
pub fn cover(rows: &[Row], _title: &str, scope: &str) -> String {
    if rows.is_empty() {
        return "There are no rows I could check in this document.".to_string();
    }
    let n = rows.len();
    let sc = if scope.trim().is_empty() {
        String::new()
    } else {
        format!(" {}", scope.trim())
    };
    let deps: Vec<i64> = rows.iter().filter_map(|r| r.dep).collect();
    let fare_rows: Vec<&Row> = rows.iter().filter(|r| r.fare.is_some()).collect();
    let un = if !fare_rows.is_empty() && fare_rows.iter().all(|r| r.unattributed()) {
        ", not confirmed against a page"
    } else {
        ""
    };
    let lowest = || -> String {
        let best = fare_rows
            .iter()
            .min_by_key(|r| r.fare.unwrap_or(i64::MAX))
            .unwrap();
        let mark = if best.fare_from { " onwards" } else { "" };
        format!("{}{mark}", money(best.fare.unwrap()))
    };
    if n == 1 {
        let r = &rows[0];
        let when = r.dep.map(hhm).unwrap_or_default();
        let name = if !r.flight.trim().is_empty() {
            r.flight.trim()
        } else {
            r.airline.trim()
        };
        let head = if !name.is_empty() {
            if when.is_empty() {
                name.to_string()
            } else {
                format!("{name} at {when}")
            }
        } else if when.is_empty() {
            "One flight".to_string()
        } else {
            format!("One flight at {when}")
        };
        return if !fare_rows.is_empty() {
            format!("{head}, {}{un}.", lowest())
        } else {
            format!("{head}.")
        };
    }
    let head = format!("{n}{sc} flights");
    let span = match (deps.iter().min(), deps.iter().max()) {
        (Some(&lo), Some(&hi)) => format!(", {} to {}", hhm(lo), hhm(hi)),
        _ => String::new(),
    };
    if !fare_rows.is_empty() {
        format!("{head}{span}, from {}{un}.", lowest())
    } else {
        format!("{head}{span}.")
    }
}

/// Extract clock claims in a title as `(byte_start, byte_end, minutes)` in
/// 24-hour (`18:00`), 12-hour (`9am`), and word (`at nine`) forms.
pub fn clock_spans(title: &str) -> Vec<(usize, usize, i64)> {
    static COLON: OnceLock<Regex> = OnceLock::new();
    static AMPM: OnceLock<Regex> = OnceLock::new();
    static WORD_AT: OnceLock<Regex> = OnceLock::new();

    let colon = COLON.get_or_init(|| {
        Regex::new(r"(?i)\b(\d{1,2}):(\d{2})(?:\s*(am|pm|a\.m\.|p\.m\.))?\b").unwrap()
    });
    let ampm = AMPM.get_or_init(|| Regex::new(r"(?i)\b(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)\b").unwrap());
    let word_at = WORD_AT.get_or_init(|| {
        Regex::new(
            r"(?i)\bat\s+(twelve|eleven|ten|nine|eight|seven|six|five|four|three|two|one)(?:\s+(thirty|forty-five|fifteen))?(?:\s*(am|pm|a\.m\.|p\.m\.))?\b",
        )
        .unwrap()
    });

    let mut out: Vec<(usize, usize, i64)> = Vec::new();
    let overlaps = |s: usize, e: usize, existing: &[(usize, usize, i64)]| {
        existing.iter().any(|&(a, b, _)| s < b && a < e)
    };
    let apply_meridiem = |mut h: i64, mer: Option<&str>| -> Option<i64> {
        if let Some(m) = mer {
            let ml = m.to_ascii_lowercase().replace('.', "");
            if !(1..=12).contains(&h) {
                return None;
            }
            if ml == "am" {
                h %= 12;
            } else if ml == "pm" && h < 12 {
                h += 12;
            }
        }
        (0..24).contains(&h).then_some(h)
    };

    for cap in colon.captures_iter(title) {
        let m = cap.get(0).unwrap();
        let (Ok(h), Ok(mi)) = (cap[1].parse::<i64>(), cap[2].parse::<i64>()) else {
            continue;
        };
        if !(0..60).contains(&mi) {
            continue;
        }
        if let Some(h24) = apply_meridiem(h, cap.get(3).map(|x| x.as_str())) {
            out.push((m.start(), m.end(), h24 * 60 + mi));
        }
    }
    for cap in ampm.captures_iter(title) {
        let m = cap.get(0).unwrap();
        if overlaps(m.start(), m.end(), &out) {
            continue;
        }
        let Ok(h) = cap[1].parse::<i64>() else {
            continue;
        };
        if let Some(h24) = apply_meridiem(h, cap.get(2).map(|x| x.as_str())) {
            out.push((m.start(), m.end(), h24 * 60));
        }
    }
    for cap in word_at.captures_iter(title) {
        let m = cap.get(0).unwrap();
        if overlaps(m.start(), m.end(), &out) {
            continue;
        }
        let h = match cap[1].to_ascii_lowercase().as_str() {
            "one" => 1,
            "two" => 2,
            "three" => 3,
            "four" => 4,
            "five" => 5,
            "six" => 6,
            "seven" => 7,
            "eight" => 8,
            "nine" => 9,
            "ten" => 10,
            "eleven" => 11,
            "twelve" => 12,
            _ => continue,
        };
        let mi = match cap.get(2).map(|x| x.as_str().to_ascii_lowercase()) {
            Some(ref s) if s == "fifteen" => 15,
            Some(ref s) if s == "thirty" => 30,
            Some(ref s) if s == "forty-five" => 45,
            _ => 0,
        };
        if let Some(h24) = apply_meridiem(h, cap.get(3).map(|x| x.as_str())) {
            out.push((m.start(), m.end(), h24 * 60 + mi));
        }
    }
    out.sort_by_key(|&(s, _, _)| s);
    out
}

/// Rewrite a title whose time claim no row can answer within `window` minutes.
pub fn title_with_window(title: &str, rows: &[Row], window: i64) -> String {
    let timed: Vec<&Row> = rows.iter().filter(|r| r.dep.is_some()).collect();
    if timed.is_empty() || title.is_empty() {
        return title.to_string();
    }
    let first = timed.iter().filter_map(|r| r.dep).min().unwrap();
    let last = timed.iter().filter_map(|r| r.dep).max().unwrap();
    let span = format!("{} to {}", hhm(first), hhm(last));
    let claims = clock_spans(title);
    if claims.is_empty() {
        return title.to_string();
    }
    let asked: Vec<i64> = claims.iter().map(|&(_, _, t)| t).collect();
    let hit = asked.iter().any(|&t| {
        timed
            .iter()
            .any(|r| (((r.dep.unwrap() - t + 720).rem_euclid(1440)) - 720).abs() <= window)
    });
    if hit {
        return title.to_string();
    }
    let mut stripped = title.to_string();
    let mut rev = claims;
    rev.sort_by(|a, b| b.0.cmp(&a.0));
    for (s, e, _) in rev {
        if s <= e && e <= stripped.len() && stripped.is_char_boundary(s) && stripped.is_char_boundary(e)
        {
            stripped.replace_range(s..e, "");
        }
    }
    static SPACES: OnceLock<Regex> = OnceLock::new();
    static TRAIL_WORD: OnceLock<Regex> = OnceLock::new();
    let spaces = SPACES.get_or_init(|| Regex::new(r"\s{2,}").unwrap());
    let trail = TRAIL_WORD.get_or_init(|| {
        Regex::new(r"(?i)[\s\-,\u{2013}]+(?:ist\s+)?(?:departures?|arrivals?|flights?)\s*$").unwrap()
    });
    let stripped = spaces.replace_all(&stripped, " ");
    let stripped = trail.replace(&stripped, "");
    let stripped = stripped
        .trim_matches(|c: char| matches!(c, ' ' | '-' | ',' | '\u{2013}'))
        .to_string();
    let say = asked
        .iter()
        .take(2)
        .map(|&t| hhm(t))
        .collect::<Vec<_>>()
        .join(", ");
    let tail = if timed.len() == 1 {
        format!("nothing at {say}; the one flight is at {}", hhm(first))
    } else {
        format!("nothing at {say}; the options run {span}")
    };
    if stripped.is_empty() {
        let mut chars = tail.chars();
        match chars.next() {
            Some(c) => format!("{}{}", c.to_ascii_uppercase(), chars.as_str()),
            None => tail,
        }
    } else {
        format!("{stripped} - {tail}")
    }
}
