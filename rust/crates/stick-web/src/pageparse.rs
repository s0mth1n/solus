//! A page parsed by the tool, never written by the model.
//!
//! Ported from `_ref/tables/pageparse.py`. Every value on the page (departure,
//! arrival, fare, duration, stops, airline, flight designator) is cut straight
//! from the stored page text with UTF-8 byte offsets and checked by two
//! independent mechanisms (`locate` and `re_extract`) plus duration arithmetic.
//!
//! `page_text` delegates to [`crate::webread::page_text`], which already ports
//! the same block-preserving HTML-to-text rule.

use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::OnceLock;
use url::Url;

pub const VERSION: &str = "p1";
const ROW_CAP: usize = 400;

fn re_flight() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?-?\s?\d{2,4})\b").unwrap())
}

fn re_clock() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b(\d{1,2})[:.](\d{2})\b").unwrap())
}

pub(crate) fn re_money() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?:₹|\bRs\.?|\bINR|\$)\s?(\d[\d,]*(?:\.\d{1,2})?)").unwrap())
}

fn re_duration() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\b(\d{1,2}(?:\.\d+)?)\s*h(?:\s*(\d{1,2})\s*m?)?\b|\b(\d{2,3})\s*min")
            .unwrap()
    })
}

fn re_stops() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\b(non[\s-]?stop|direct|1\s*stop|one\s*stop|2\s*stops|via\s+\w+)\b").unwrap()
    })
}

fn re_airline() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(IndiGo|Air\s?India\s?Express|Air\s?India|SpiceJet|Vistara|Akasa(?: Air)?|AirAsia(?: India)?|Go\s?First)\b",
        )
        .unwrap()
    })
}

fn re_join() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A\s*[,\u{2013}\u{2014}/]\s*\z").unwrap())
}

fn re_gap_ok() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\A\s*(?:\d{1,2}\s*h[^\n]*layover[^\n]*\s*)?\z").unwrap())
}

fn re_discount() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\b(off|coupon|promo|code|cashback|emi|upi)\b").unwrap())
}

fn re_claim() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\b(\d{1,3})\s+(?:flights?|results?|options?)(?:\s+(?:found|available|listed|shown))?")
            .unwrap()
    })
}

/// One printed value, with the UTF-8 byte offsets it was cut from.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Cell {
    pub field: String,
    pub text: String,
    pub start: usize,
    pub end: usize,
}

/// One row of the page, as the page prints it.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct ParsedRow {
    pub line_start: usize,
    pub line_end: usize,
    pub cells: BTreeMap<String, Cell>,
    pub prices: Vec<Cell>,
    /// The row's second price when the page prints a pair.
    pub pair: Vec<Cell>,
}

impl ParsedRow {
    pub fn flight(&self) -> &str {
        self.cells
            .get("flight")
            .map(|c| c.text.as_str())
            .unwrap_or("")
    }
}

/// Result of parsing a page's stored text.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParseResult {
    pub rows: Vec<ParsedRow>,
    /// `(line_no, reason)` for rows or pages that could not be read.
    pub unread: Vec<(usize, String)>,
    /// `(line_no, flight)` for flight designators without row times.
    pub loose: Vec<(usize, String)>,
    /// `(line_no, flight, reason)` for designators with times on both sides.
    pub ambiguous: Vec<(usize, String, String)>,
    /// The page's own claimed count, kept separate from `rows.len()`.
    pub claimed: Option<i64>,
    pub claimed_text: String,
    /// `(flight, dep, arr)` keys printed more than once on the page.
    pub repeats: Vec<(String, String, String)>,
    pub version: String,
}

impl Default for ParseResult {
    fn default() -> Self {
        Self {
            rows: Vec::new(),
            unread: Vec::new(),
            loose: Vec::new(),
            ambiguous: Vec::new(),
            claimed: None,
            claimed_text: String::new(),
            repeats: Vec::new(),
            version: VERSION.to_string(),
        }
    }
}

/// The page's text in the shape a browser gives for it (`innerText`-like),
/// reusing `crate::webread::page_text`.
pub fn page_text(html: &str) -> String {
    crate::webread::page_text(html)
}

/// Normalise a URL for identity matching: lowercase scheme/host, strip `www.`,
/// fragment, default ports (80/443), and trailing non-root slash.
pub fn norm_url(url: &str) -> String {
    let raw = url.trim();
    if raw.is_empty() {
        return String::new();
    }
    let Ok(u) = Url::parse(raw) else {
        return raw.to_string();
    };
    let scheme = u.scheme().to_ascii_lowercase();
    let Some(host_raw) = u.host_str() else {
        return raw.to_string();
    };
    let mut host = host_raw.to_ascii_lowercase();
    if let Some(stripped) = host.strip_prefix("www.") {
        host = stripped.to_string();
    }
    if let Some(port) = u.port() {
        if !((scheme == "http" && port == 80) || (scheme == "https" && port == 443)) {
            host = format!("{host}:{port}");
        }
    }
    let path_raw = u.path();
    let path = if path_raw == "/" {
        ""
    } else {
        path_raw.trim_end_matches('/')
    };
    match u.query() {
        Some(q) if !q.is_empty() => format!("{scheme}://{host}{path}?{q}"),
        _ => format!("{scheme}://{host}{path}"),
    }
}

fn floor_char_boundary(s: &str, mut idx: usize) -> usize {
    if idx >= s.len() {
        return s.len();
    }
    while idx > 0 && !s.is_char_boundary(idx) {
        idx -= 1;
    }
    idx
}

fn ceil_char_boundary(s: &str, mut idx: usize) -> usize {
    if idx >= s.len() {
        return s.len();
    }
    while idx < s.len() && !s.is_char_boundary(idx) {
        idx += 1;
    }
    idx
}

fn trimmed_cell(body: &str, base: usize, m_start: usize, m_end: usize, name: &str) -> Cell {
    let raw = &body[base + m_start..base + m_end];
    let lead = raw.len() - raw.trim_start().len();
    let trail = raw.len() - raw.trim_end().len();
    let start = base + m_start + lead;
    let end = base + m_end - trail;
    Cell {
        field: name.to_string(),
        text: body[start..end].to_string(),
        start,
        end,
    }
}

pub(crate) fn stated_minutes(text: &str) -> Option<i64> {
    let cap = re_duration().captures(text)?;
    if let Some(h_m) = cap.get(1) {
        let hours: f64 = h_m.as_str().parse().ok()?;
        let mins: i64 = cap
            .get(2)
            .and_then(|m| m.as_str().parse().ok())
            .unwrap_or(0);
        return Some((hours * 60.0).round() as i64 + mins);
    }
    if let Some(m_m) = cap.get(3) {
        return m_m.as_str().parse().ok();
    }
    None
}

fn clock_to_minutes(hh: &str, mm: &str) -> Option<i64> {
    let h: i64 = hh.parse().ok()?;
    let m: i64 = mm.parse().ok()?;
    if (0..=23).contains(&h) && (0..=59).contains(&m) {
        Some(h * 60 + m)
    } else {
        None
    }
}

pub fn body_gap(text: &str, a: usize, b: usize) -> &str {
    if a <= b && b <= text.len() && text.is_char_boundary(a) && text.is_char_boundary(b) {
        &text[a..b]
    } else {
        ""
    }
}

fn runs(text: &str) -> Vec<(usize, usize, String)> {
    let marks: Vec<(usize, usize, String)> = re_flight()
        .captures_iter(text)
        .filter_map(|cap| {
            let full = cap.get(1)?;
            Some((full.start(), full.end(), full.as_str().trim().to_string()))
        })
        .collect();
    let mut out: Vec<(usize, usize, String)> = Vec::new();
    for (start, end, flight) in marks {
        if let Some(last) = out.last_mut() {
            let gap = body_gap(text, last.1, start);
            if re_join().is_match(gap) {
                last.1 = end;
                last.2.push_str(gap);
                last.2.push_str(&flight);
                continue;
            }
        }
        out.push((start, end, flight));
    }
    out
}

fn is_sent_end_at(text: &str, idx: usize) -> bool {
    let b = text.as_bytes()[idx];
    if !matches!(b, b'.' | b';' | b'?' | b'!') {
        return false;
    }
    text[idx + 1..]
        .chars()
        .next()
        .map_or(true, char::is_whitespace)
}

fn clause_start(text: &str, pos: usize, floor: usize) -> usize {
    let mut start = floor;
    let limit = pos.min(text.len());
    for (idx, b) in text.as_bytes()[..limit].iter().enumerate() {
        if matches!(b, b'.' | b';' | b'?' | b'!') && is_sent_end_at(text, idx) {
            start = start.max(idx + 1);
        }
    }
    ceil_char_boundary(text, start)
}

fn clause_end(text: &str, pos: usize, ceiling: usize) -> usize {
    let limit = ceiling.min(text.len());
    let from = pos.min(limit);
    for idx in from..limit {
        if is_sent_end_at(text, idx) {
            return limit.min(idx + 1);
        }
    }
    limit
}

fn air_rows(text: &str) -> Vec<(usize, usize, String, String)> {
    let marks: Vec<(usize, usize, String)> = re_airline()
        .find_iter(text)
        .map(|m| (m.start(), m.end(), m.as_str().trim().to_string()))
        .collect();
    let mut out = Vec::new();
    for (i, (start, end, name)) in marks.iter().enumerate() {
        let nxt = marks.get(i + 1).map(|m| m.0).unwrap_or(text.len());
        let cap_end = floor_char_boundary(text, end.saturating_add(ROW_CAP).min(nxt));
        let mut seg = &text[*end..cap_end];
        let clocks: Vec<_> = re_clock().find_iter(seg).collect();
        if clocks.len() < 2 {
            continue;
        }
        if !re_gap_ok().is_match(&seg[..clocks[0].start()]) {
            continue;
        }
        let between = &seg[clocks[0].end()..clocks[1].start()];
        if !(re_duration().is_match(between) || re_stops().is_match(between)) {
            continue;
        }
        let tail = &seg[clocks[1].end()..];
        let mut stop_at = tail.len();
        let mut pos = 0usize;
        for line in tail.split_inclusive('\n') {
            if re_discount().is_match(line) {
                stop_at = pos;
                break;
            }
            pos += line.len();
        }
        seg = &seg[..clocks[1].end() + stop_at];
        if !re_money().is_match(seg) {
            continue;
        }
        out.push((*start, *end, name.clone(), seg.to_string()));
    }
    out
}

fn claim_of(text: &str) -> (Option<i64>, String) {
    let Some(cap) = re_claim().captures(text) else {
        return (None, String::new());
    };
    let n = cap.get(1).and_then(|m| m.as_str().parse::<i64>().ok());
    let words = cap
        .get(0)
        .map(|m| m.as_str().trim().to_string())
        .unwrap_or_default();
    (n, words)
}

fn lineno(text: &str, pos: usize) -> usize {
    let clamped = floor_char_boundary(text, pos.min(text.len()));
    text[..clamped].bytes().filter(|&b| b == b'\n').count() + 1
}

/// Parse every flight row the page prints, keeping exact byte offsets for
/// every cell and recording unreadable, loose, ambiguous, and repeated rows.
pub fn parse_page(text: &str) -> ParseResult {
    let mut res = ParseResult::default();
    if text.trim().is_empty() {
        res.unread.push((0, "the page carried no text".to_string()));
        return res;
    }
    let (claimed, claimed_text) = claim_of(text);
    res.claimed = claimed;
    res.claimed_text = claimed_text;

    let run_list = runs(text);
    if run_list.is_empty() {
        for (start, aend, name, seg) in air_rows(text) {
            let clocks: Vec<_> = re_clock().find_iter(&seg).collect();
            let (dep, arr) = (clocks[0], clocks[1]);
            let between = &seg[dep.end()..arr.start()];
            let mut row = ParsedRow {
                line_start: start,
                line_end: aend + seg.len(),
                ..Default::default()
            };
            row.cells.insert(
                "airline".to_string(),
                Cell {
                    field: "airline".to_string(),
                    text: name,
                    start,
                    end: aend,
                },
            );
            row.cells.insert(
                "dep".to_string(),
                Cell {
                    field: "dep".to_string(),
                    text: dep.as_str().to_string(),
                    start: aend + dep.start(),
                    end: aend + dep.end(),
                },
            );
            row.cells.insert(
                "arr".to_string(),
                Cell {
                    field: "arr".to_string(),
                    text: arr.as_str().to_string(),
                    start: aend + arr.start(),
                    end: aend + arr.end(),
                },
            );
            if let Some(dur) = re_duration().find(between) {
                row.cells.insert(
                    "duration".to_string(),
                    trimmed_cell(text, aend + dep.end(), dur.start(), dur.end(), "duration"),
                );
            }
            if let Some(st) = re_stops().find(between) {
                row.cells.insert(
                    "stops".to_string(),
                    trimmed_cell(text, aend + dep.end(), st.start(), st.end(), "stops"),
                );
            }
            let money: Vec<Cell> = re_money()
                .captures_iter(&seg)
                .filter_map(|cap| {
                    let g = cap.get(1)?;
                    let raw = g.as_str();
                    let lead = raw.len() - raw.trim_start().len();
                    let trail = raw.len() - raw.trim_end().len();
                    let s = aend + g.start() + lead;
                    let e = aend + g.end() - trail;
                    Some(Cell {
                        field: "fare".to_string(),
                        text: text[s..e].to_string(),
                        start: s,
                        end: e,
                    })
                })
                .collect();
            if !money.is_empty() {
                row.cells.insert("fare".to_string(), money[0].clone());
                if money.len() == 2 {
                    row.pair.push(money[1].clone());
                }
                row.prices = money;
            }
            res.rows.push(row);
        }
    }

    let mut taken: BTreeSet<usize> = BTreeSet::new();
    for (i, (start, dend, flight)) in run_list.iter().enumerate() {
        let prev_end = if i > 0 { run_list[i - 1].1 } else { 0 };
        let nxt = run_list.get(i + 1).map(|r| r.0).unwrap_or(text.len());
        let cstart = clause_start(text, *start, prev_end);
        let cend = clause_end(text, *dend, nxt);

        let right: Vec<_> = re_clock()
            .captures_iter(&text[*dend..cend])
            .filter(|c| !taken.contains(&(dend + c.get(0).unwrap().start())))
            .map(|c| {
                let m = c.get(0).unwrap();
                (
                    dend + m.start(),
                    dend + m.end(),
                    m.as_str().to_string(),
                    c[1].to_string(),
                    c[2].to_string(),
                )
            })
            .collect();
        let left: Vec<_> = re_clock()
            .captures_iter(&text[cstart..*start])
            .filter(|c| !taken.contains(&(cstart + c.get(0).unwrap().start())))
            .map(|c| {
                let m = c.get(0).unwrap();
                (
                    cstart + m.start(),
                    cstart + m.end(),
                    m.as_str().to_string(),
                    c[1].to_string(),
                    c[2].to_string(),
                )
            })
            .collect();

        let (dep, arr) = if right.len() >= 2 && left.len() < 2 {
            (&right[0], &right[1])
        } else if left.len() >= 2 && right.len() < 2 {
            (&left[left.len() - 2], &left[left.len() - 1])
        } else if left.len() >= 2 && right.len() >= 2 {
            res.ambiguous.push((
                lineno(text, *start),
                flight.clone(),
                "a pair of times printed on each side of this flight, so which pair belongs to it cannot be said".to_string(),
            ));
            continue;
        } else if !left.is_empty() && !right.is_empty() {
            res.ambiguous.push((
                lineno(text, *start),
                flight.clone(),
                "one time printed on each side of this flight and a pair on neither, so its own times cannot be read".to_string(),
            ));
            continue;
        } else {
            res.loose.push((lineno(text, *start), flight.clone()));
            continue;
        };

        if clock_to_minutes(&dep.3, &dep.4).is_none() || clock_to_minutes(&arr.3, &arr.4).is_none() {
            res.unread
                .push((lineno(text, *start), "a time that is not a clock".to_string()));
            continue;
        }
        taken.insert(dep.0);
        taken.insert(arr.0);

        let line_start = (*start).min(dep.0);
        let raw_end = cend.min(dend.saturating_add(ROW_CAP).max(arr.1));
        let line_end = floor_char_boundary(text, raw_end).max(arr.1);
        let seg = &text[line_start..line_end];

        let mut row = ParsedRow {
            line_start,
            line_end,
            ..Default::default()
        };
        row.cells.insert(
            "flight".to_string(),
            Cell {
                field: "flight".to_string(),
                text: flight.clone(),
                start: *start,
                end: *start + flight.len(),
            },
        );
        row.cells.insert(
            "dep".to_string(),
            Cell {
                field: "dep".to_string(),
                text: dep.2.clone(),
                start: dep.0,
                end: dep.1,
            },
        );
        row.cells.insert(
            "arr".to_string(),
            Cell {
                field: "arr".to_string(),
                text: arr.2.clone(),
                start: arr.0,
                end: arr.1,
            },
        );

        let money: Vec<Cell> = re_money()
            .captures_iter(seg)
            .filter_map(|cap| {
                let g = cap.get(1)?;
                let raw = g.as_str();
                let lead = raw.len() - raw.trim_start().len();
                let trail = raw.len() - raw.trim_end().len();
                let s = line_start + g.start() + lead;
                let e = line_start + g.end() - trail;
                Some(Cell {
                    field: "fare".to_string(),
                    text: text[s..e].to_string(),
                    start: s,
                    end: e,
                })
            })
            .collect();
        if !money.is_empty() {
            row.cells.insert("fare".to_string(), money[0].clone());
            if money.len() == 2 {
                row.pair.push(money[1].clone());
            }
            row.prices = money;
        }
        if let Some(dur) = re_duration().find(seg) {
            row.cells.insert(
                "duration".to_string(),
                trimmed_cell(text, line_start, dur.start(), dur.end(), "duration"),
            );
        }
        if let Some(st) = re_stops().find(seg) {
            row.cells.insert(
                "stops".to_string(),
                trimmed_cell(text, line_start, st.start(), st.end(), "stops"),
            );
        }
        if let Some(air) = re_airline().find(seg) {
            row.cells.insert(
                "airline".to_string(),
                trimmed_cell(text, line_start, air.start(), air.end(), "airline"),
            );
        }
        res.rows.push(row);
    }

    let mut kept = Vec::new();
    let mut seen: BTreeSet<(String, String, String)> = BTreeSet::new();
    for row in res.rows {
        let key = (
            row.flight().to_string(),
            row.cells
                .get("dep")
                .map(|c| c.text.clone())
                .unwrap_or_default(),
            row.cells
                .get("arr")
                .map(|c| c.text.clone())
                .unwrap_or_default(),
        );
        if !seen.insert(key.clone()) {
            res.repeats.push(key);
            continue;
        }
        kept.push(row);
    }
    res.rows = kept;

    if res.rows.is_empty() && res.unread.is_empty() {
        let msg = if !res.ambiguous.is_empty() {
            "the times printed around each flight on this page, and which ones belong to it cannot be said"
        } else {
            "no row carried a flight number and a time together"
        };
        res.unread.push((0, msg.to_string()));
    }
    res
}

const POSITIONAL: [&str; 3] = ["dep", "arr", "fare"];

/// Empty string when `cell` is re-found in raw `text` at its own offsets
/// inside `row`'s slice; otherwise the plain reason why not.
pub fn locate(text: &str, cell: &Cell, row: &ParsedRow) -> String {
    if !(cell.start < cell.end
        && cell.end <= text.len()
        && text.is_char_boundary(cell.start)
        && text.is_char_boundary(cell.end))
    {
        return "the cell's offsets are outside the page".to_string();
    }
    if &text[cell.start..cell.end] != cell.text.as_str() {
        return "the page does not carry this text at the offsets it was cut from".to_string();
    }
    if !(row.line_start <= cell.start
        && cell.end <= row.line_end
        && row.line_end <= text.len()
        && text.is_char_boundary(row.line_start)
        && text.is_char_boundary(row.line_end))
    {
        return "the cell was cut from outside the row's own line".to_string();
    }
    let segment = &text[row.line_start..row.line_end];
    if POSITIONAL.contains(&cell.field.as_str()) && segment.matches(&cell.text).count() != 1 {
        return "the row's line prints this text more than once, so which one it is cannot be said"
            .to_string();
    }
    String::new()
}

fn norm_hm(v: &str) -> String {
    static HM: OnceLock<Regex> = OnceLock::new();
    let re = HM.get_or_init(|| Regex::new(r"\A(\d{1,2})[:.](\d{2})").unwrap());
    let Some(cap) = re.captures(v.trim()) else {
        return String::new();
    };
    let Ok(h) = cap[1].parse::<u32>() else {
        return String::new();
    };
    format!("{h:02}:{}", &cap[2])
}

/// Read the same field off `row`'s slice by a second independent rule.
/// Returns empty string on agreement, or the discrepancy sentence otherwise.
pub fn re_extract(text: &str, row: &ParsedRow, name: &str) -> String {
    let Some(cell) = row.cells.get(name) else {
        return String::new();
    };
    let line = if row.line_start <= row.line_end
        && row.line_end <= text.len()
        && text.is_char_boundary(row.line_start)
        && text.is_char_boundary(row.line_end)
    {
        &text[row.line_start..row.line_end]
    } else {
        ""
    };
    match name {
        "dep" | "arr" => {
            let want = norm_hm(&cell.text);
            let clocks: Vec<String> = re_clock()
                .captures_iter(line)
                .map(|c| norm_hm(&format!("{}:{}", &c[1], &c[2])))
                .collect();
            let order: Vec<&str> = ["dep", "arr"]
                .into_iter()
                .filter(|n| row.cells.contains_key(*n))
                .collect();
            let Some(idx) = order.iter().position(|n| *n == name) else {
                return format!("{name}: the row's line carries fewer clocks than cells");
            };
            if idx >= clocks.len() {
                return format!("{name}: the row's line carries fewer clocks than cells");
            }
            if clocks[idx] != want {
                return format!(
                    "{name} reads {} on the row's line where the extractor took {}",
                    clocks[idx], cell.text
                );
            }
            String::new()
        }
        "flight" => {
            let bare = |s: &str| -> String {
                s.to_ascii_uppercase()
                    .chars()
                    .filter(|c| c.is_ascii_alphanumeric())
                    .collect()
            };
            let want = bare(&cell.text);
            if !want.is_empty() && !bare(line).contains(&want) {
                return format!(
                    "flight: the row's line does not carry {} when its spacing is normalised",
                    cell.text
                );
            }
            String::new()
        }
        "fare" => {
            let got: Vec<String> = re_money()
                .captures_iter(line)
                .filter_map(|c| c.get(1).map(|m| m.as_str().trim().to_string()))
                .collect();
            if !got.iter().any(|g| g == &cell.text) {
                let preview: Vec<&str> = got.iter().take(2).map(String::as_str).collect();
                return format!(
                    "fare reads [{}] on the row's line where the extractor took {}",
                    preview.join(", "),
                    cell.text
                );
            }
            String::new()
        }
        _ => String::new(),
    }
}

/// Everything wrong with `row`, from the raw page text and its own
/// arithmetic. An empty vector means the row can be printed.
pub fn check_row(row: &ParsedRow, text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for (name, cell) in &row.cells {
        let why = locate(text, cell, row);
        if !why.is_empty() {
            out.push(format!("{name}: {why}"));
            continue;
        }
        let why = re_extract(text, row, name);
        if !why.is_empty() {
            out.push(why);
        }
    }
    if row.prices.len() > 2 {
        out.push(format!(
            "fare: the row prints {} prices and the page does not say which is charged",
            row.prices.len()
        ));
    }
    if let (Some(dep), Some(arr)) = (row.cells.get("dep"), row.cells.get("arr")) {
        let d_norm = dep.text.replace('.', ":");
        let a_norm = arr.text.replace('.', ":");
        if let (Some((dh, dm)), Some((ah, am))) = (d_norm.split_once(':'), a_norm.split_once(':')) {
            if let (Some(d), Some(a)) = (clock_to_minutes(dh, dm), clock_to_minutes(ah, am)) {
                let span = (a - d).rem_euclid(1440);
                if let Some(dur) = row.cells.get("duration") {
                    if let Some(stated) = stated_minutes(&dur.text) {
                        if (stated - span).abs().min((stated - span - 1440).abs()) > 5 {
                            out.push(format!(
                                "duration: the row's own times are {span} minutes and it states {stated}, so its times or its duration are in the wrong columns"
                            ));
                        }
                    }
                }
            }
        }
    }
    out
}

const READER_WORDS: &[(&str, &str)] = &[
    (
        "prices and the page does not say which is charged",
        "each flight prints more than one price and the page does not say which is charged",
    ),
    (
        "prints this text more than once",
        "the same value is printed more than once for one flight",
    ),
    (
        "wrong columns",
        "the times and the duration printed for a flight disagree",
    ),
    (
        "does not carry this text",
        "a value could not be found again on the page",
    ),
    (
        "outside the row",
        "a value was read from outside the flight it belongs to",
    ),
];

fn reader_reason(problems: &[String]) -> &'static str {
    let mut counts: Vec<(&'static str, usize)> = Vec::new();
    for p in problems {
        for &(key, words) in READER_WORDS {
            if p.contains(key) {
                if let Some(entry) = counts.iter_mut().find(|(w, _)| *w == words) {
                    entry.1 += 1;
                } else {
                    counts.push((words, 1));
                }
                break;
            }
        }
    }
    counts
        .into_iter()
        .reduce(|best, cur| if cur.1 > best.1 { cur } else { best })
        .map(|(w, _)| w)
        .unwrap_or("")
}

/// What to tell the reader when a page could not be read, in their words.
pub fn reader_sentence(res: &ParseResult, printed: Option<usize>, problems: &[String]) -> String {
    if res.rows.is_empty() && !res.ambiguous.is_empty() {
        let n = res.ambiguous.len();
        let s = if n == 1 { "" } else { "s" };
        return format!(
            "This page prints {n} flight{s} with times around them, and which times belong to which flight cannot be told from the page, so the document does not show them."
        );
    }
    if !res.rows.is_empty() && printed == Some(0) {
        let n = res.rows.len();
        let s = if n == 1 { "" } else { "s" };
        let why = reader_reason(problems);
        return if why.is_empty() {
            format!(
                "This page lists {n} flight{s}, and none of them could be read off it with certainty, so the document does not show them."
            )
        } else {
            format!(
                "This page lists {n} flight{s}, and none of them could be read off it with certainty, so the document does not show them ({why})."
            )
        };
    }
    if res.unread.is_empty() {
        return String::new();
    }
    let mut fields: Vec<&'static str> = Vec::new();
    for (_n, why) in &res.unread {
        for &(key, words) in &[
            ("departure", "departure times"),
            ("arrival", "arrival times"),
            ("flight number", "flight numbers"),
            ("no row", "any flight rows"),
        ] {
            if why.contains(key) && !fields.contains(&words) {
                fields.push(words);
            }
        }
    }
    let named = if fields.len() > 1 {
        let last = fields.pop().unwrap();
        format!("{} and {last}", fields.join(", "))
    } else if fields.len() == 1 {
        fields[0].to_string()
    } else {
        "the flight rows".to_string()
    };
    format!("This page's layout could not be read for {named}, so the document does not show them.")
}
