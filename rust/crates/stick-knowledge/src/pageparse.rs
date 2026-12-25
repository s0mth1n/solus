//! Flight result pages: read rows with offsets, say what could not be read,
//! never guess. Ported from `backend/stick/pageparse.py` (the owner's
//! flight-search use case; the full Python fallback heuristics are skipped).

use regex::Regex;
use std::collections::HashMap;

pub const VERSION: &str = "rust-1";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Cell {
    pub field: String,
    pub text: String,
    pub start: usize,
    pub end: usize,
}

#[derive(Debug, Clone, Default)]
pub struct ParsedRow {
    pub line_start: usize,
    pub line_end: usize,
    pub cells: HashMap<String, Cell>,
    pub prices: Vec<String>,
    pub pair: Vec<String>,
}

impl ParsedRow {
    pub fn flight(&self) -> String {
        self.cells.get("flight").map(|c| c.text.clone()).unwrap_or_default()
    }
}

#[derive(Debug, Clone, Default)]
pub struct ParseResult {
    pub rows: Vec<ParsedRow>,
    pub unread: Vec<(usize, String)>,
    pub loose: Vec<(usize, String)>,
    pub ambiguous: Vec<(usize, String, String)>,
    pub claimed: Option<usize>,
    pub claimed_text: String,
    pub repeats: Vec<String>,
    pub version: String,
}

fn block() -> &'static Regex {
    static R: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?is)</?(?:p|div|li|ul|ol|tr|table|thead|tbody|h[1-6]|section|article|header|footer|nav|br|hr|dd|dt|dl|option|label|form|figure|figcaption|blockquote|pre|main|aside|time)\b[^>]*>").unwrap()
    })
}

fn unescape(s: &str) -> String {
    s.replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&nbsp;", " ")
}

/// The page's text in the shape a browser gives: one line per block, no
/// tags, scripts, comments or head.
pub fn page_text(html: &str) -> String {
    let mut body = html.to_string();
    let comment = Regex::new(r"(?is)<!--.*?-->").unwrap();
    body = comment.replace_all(&body, " ").into_owned();
    for tag in ["script", "style", "noscript", "head"] {
        let drop = Regex::new(&format!(r"(?is)<{tag}\b[^>]*>.*?</{tag}\s*>")).unwrap();
        body = drop.replace_all(&body, " ").into_owned();
    }
    let headonly = Regex::new(r"(?is)<head\b[^>]*/?>").unwrap();
    body = headonly.replace_all(&body, " ").into_owned();
    body = Regex::new(r"(?is)</?(?:td|th)\b[^>]*>").unwrap().replace_all(&body, " ").into_owned();
    body = block().replace_all(&body, "\n").into_owned();
    let anytag = Regex::new(r"(?s)<[^>]+>").unwrap();
    body = anytag.replace_all(&body, "").into_owned();
    body = unescape(&body);
    body.split('\n')
        .map(|ln| ln.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|ln| !ln.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

fn duration_re() -> &'static Regex {
    static R: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)\b(?:(\d+(?:\.\d+)?)\s*h(?:ours?|rs?)?\s*(?:(\d+)\s*m(?:in(?:utes?)?)?)?|(\d+)\s*m(?:in(?:utes?)?)?)\b").unwrap())
}

fn clock_re() -> &'static Regex {
    static R: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b([01]?\d|2[0-3]):([0-5]\d)\b").unwrap())
}

fn designator_re() -> &'static Regex {
    static R: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b([A-Z0-9]{2})\s?(\d{2,4})\b").unwrap())
}

fn price_re() -> &'static Regex {
    static R: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?:₹|Rs\.?\s*|INR\s*|\$|€|£)\s?\d[\d,]*(?:\.\d{1,2})?").unwrap())
}

fn claim_re() -> &'static Regex {
    static R: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)\b(\d+)\s+(?:flights?|results?)\b").unwrap())
}

pub fn stated_minutes(text: &str) -> Option<i64> {
    let m = duration_re().find(text)?;
    let c = duration_re().captures(&text[m.start()..])?;
    if let Some(h) = c.get(1) {
        let hours: f64 = h.as_str().parse().ok()?;
        let mins: i64 = c.get(2).and_then(|x| x.as_str().parse().ok()).unwrap_or(0);
        return Some((hours * 60.0).round() as i64 + mins);
    }
    c.get(3).and_then(|x| x.as_str().parse().ok())
}

fn minutes(h: &str, m: &str) -> Option<i64> {
    let h: i64 = h.parse().ok()?;
    let m: i64 = m.parse().ok()?;
    if !(0..=23).contains(&h) || !(0..=59).contains(&m) {
        return None;
    }
    Some(h * 60 + m)
}

fn claim(text: &str) -> (Option<usize>, String) {
    match claim_re().captures(text) {
        Some(c) => (
            c[1].parse().ok(),
            c[0].trim().to_string(),
        ),
        None => (None, String::new()),
    }
}

/// Every flight row the page prints, with the offsets each value came from.
pub fn parse_page(text: &str) -> ParseResult {
    let mut res = ParseResult {
        version: VERSION.to_string(),
        ..Default::default()
    };
    if text.trim().is_empty() {
        res.unread.push((0, "the page carried no text".to_string()));
        return res;
    }
    let (claimed, claimed_text) = claim(text);
    res.claimed = claimed;
    res.claimed_text = claimed_text;
    let mut seen_flights: std::collections::HashMap<String, usize> = HashMap::new();
    let mut offset = 0usize;
    for (lineno, line) in text.split('\n').enumerate() {
        let line_start = offset;
        let line_end = offset + line.len();
        offset = line_end + 1;
        let desigs: Vec<&str> = designator_re()
            .find_iter(line)
            .filter(|m| {
                // a designator has a letter in the airline code
                m.as_str().chars().any(|c| c.is_ascii_alphabetic())
            })
            .map(|m| m.as_str())
            .collect();
        let clocks: Vec<(usize, usize, String, String)> = clock_re()
            .captures_iter(line)
            .map(|c| {
                let m = c.get(0).unwrap();
                (m.start(), m.end(), c[1].to_string(), c[2].to_string())
            })
            .collect();
        let prices: Vec<String> = price_re()
            .find_iter(line)
            .map(|m| m.as_str().to_string())
            .collect();
        if desigs.is_empty() {
            continue;
        }
        if clocks.len() < 2 {
            res.loose.push((lineno + 1, desigs[0].to_string()));
            continue;
        }
        let mut row = ParsedRow {
            line_start,
            line_end,
            ..Default::default()
        };
        let flight = desigs[0].to_string();
        let fp = line.find(&flight).unwrap_or(0);
        row.cells.insert(
            "flight".into(),
            Cell {
                field: "flight".into(),
                text: flight.clone(),
                start: line_start + fp,
                end: line_start + fp + flight.len(),
            },
        );
        for (i, name) in ["departure", "arrival"].iter().enumerate() {
            let (s, e, _, _) = &clocks[i];
            row.cells.insert(
                name.to_string(),
                Cell {
                    field: name.to_string(),
                    text: line[*s..*e].to_string(),
                    start: line_start + s,
                    end: line_start + e,
                },
            );
        }
        if let Some(dm) = duration_re().find(line) {
            row.cells.insert(
                "duration".into(),
                Cell {
                    field: "duration".into(),
                    text: line[dm.start()..dm.end()].to_string(),
                    start: line_start + dm.start(),
                    end: line_start + dm.end(),
                },
            );
        }
        if let Some(p) = prices.first() {
            let ps = line.find(p).unwrap_or(0);
            row.prices.push(p.clone());
            row.cells.insert(
                "price".into(),
                Cell {
                    field: "price".into(),
                    text: p.clone(),
                    start: line_start + ps,
                    end: line_start + ps + p.len(),
                },
            );
        }
        row.pair = prices.into_iter().skip(1).collect();
        // same flight printed twice
        if let Some(prev) = seen_flights.get(&flight) {
            res.repeats.push(format!("{flight} appears on lines {} and {}", prev + 1, lineno + 1));
        } else {
            seen_flights.insert(flight.clone(), lineno);
        }
        // time arithmetic check
        if let (Some(dep), Some(arr)) = (row.cells.get("departure"), row.cells.get("arrival")) {
            let dh: Vec<&str> = dep.text.split(':').collect();
            let ah: Vec<&str> = arr.text.split(':').collect();
            if dh.len() == 2 && ah.len() == 2 {
                if let (Some(a), Some(b)) = (minutes(dh[0], dh[1]), minutes(ah[0], ah[1])) {
                    let span = if b >= a { b - a } else { b + 1440 - a };
                    if let Some(cell) = row.cells.get("duration") {
                        if let Some(stated) = stated_minutes(&cell.text) {
                            if (stated - span).abs() > 0 {
                                res.unread.push((
                                    lineno + 1,
                                    format!(
                                        "duration: the row's own times are {span} minutes and it states {stated}, so its times or its duration are in the wrong columns"
                                    ),
                                ));
                            }
                        }
                    }
                }
            }
        }
        res.rows.push(row);
    }
    res
}

/// Where a cell was printed, as a short pointer the worker can quote.
pub fn locate(text: &str, cell: &Cell, row: &ParsedRow) -> String {
    let lineno = text[..cell.start.min(text.len())].matches('\n').count() + 1;
    let line_end = text[cell.start.min(text.len())..]
        .find('\n')
        .map(|i| cell.start + i)
        .unwrap_or(text.len());
    let line_start = text[..cell.start.min(text.len())]
        .rfind('\n')
        .map(|i| i + 1)
        .unwrap_or(0);
    let line = &text[line_start..line_end.min(text.len())];
    if cell.start < row.line_start || cell.end > row.line_end || !line.contains(&cell.text) {
        return format!(
            "line {lineno}: the {} {:?} is outside the row or does not carry this text",
            cell.field, cell.text
        );
    }
    format!("line {lineno}: {:?} in {:?}", cell.text, line)
}

/// Find `name` again in the row's own text; empty when it is not there.
pub fn re_extract(text: &str, row: &ParsedRow, name: &str) -> String {
    let row_text = text.get(row.line_start..row.line_end.min(text.len())).unwrap_or("");
    let re = designator_re();
    match name {
        "flight" => re
            .find_iter(row_text)
            .map(|m| m.as_str().to_string())
            .find(|s| s.chars().any(|c| c.is_ascii_alphabetic()))
            .unwrap_or_default(),
        "departure" | "arrival" => clock_re()
            .find_iter(row_text)
            .nth(if name == "departure" { 0 } else { 1 })
            .map(|m| m.as_str().to_string())
            .unwrap_or_default(),
        "price" => price_re()
            .find(row_text)
            .map(|m| m.as_str().to_string())
            .unwrap_or_default(),
        _ => row.cells.get(name).map(|c| c.text.clone()).unwrap_or_default(),
    }
}

/// Problems a row has against the page text; empty means the row is clean.
pub fn check_row(row: &ParsedRow, text: &str) -> Vec<String> {
    let mut problems = Vec::new();
    let body = text.get(row.line_start..row.line_end.min(text.len())).unwrap_or("");
    for (name, cell) in &row.cells {
        if cell.start < row.line_start || cell.end > row.line_end {
            problems.push(format!("{} is outside the row", cell.text));
        }
        if !body.contains(&cell.text) {
            problems.push(format!(
                "the page's row line does not carry this text: {} {}",
                name, cell.text
            ));
        }
        if body.matches(&cell.text).count() > 1 {
            problems.push(format!(
                "the page prints this text more than once for one flight: {}",
                cell.text
            ));
        }
    }
    if row.prices.len() > 1 && row.pair.len() + 1 == row.prices.len() {
        problems.push(format!(
            "prices and the page does not say which is charged: {}",
            row.prices.join(", ")
        ));
    }
    if let (Some(dep), Some(arr)) = (row.cells.get("departure"), row.cells.get("arrival")) {
        let parse = |t: &str| -> Option<i64> {
            let (h, m) = t.split_once(':')?;
            minutes(h, m)
        };
        if let (Some(a), Some(b)) = (parse(&dep.text), parse(&arr.text)) {
            let span = if b >= a { b - a } else { b + 1440 - a };
            if let Some(cell) = row.cells.get("duration") {
                if let Some(stated) = stated_minutes(&cell.text) {
                    if stated != span {
                        problems.push(format!(
                            "duration: times disagree with stated {stated} minutes (times give {span}), so its times or duration are in the wrong columns"
                        ));
                    }
                }
            }
        }
    }
    problems
}

fn reader_reason(problems: &[String]) -> String {
    let pairs = [
        ("prices and the page does not say which is charged", "each flight prints more than one price and the page does not say which is charged"),
        ("prints this text more than once", "the same value is printed more than once for one flight"),
        ("wrong columns", "the times and the duration printed for a flight disagree"),
        ("does not carry this text", "a value could not be found again on the page"),
        ("outside the row", "a value was read from outside the flight it belongs to"),
    ];
    let mut counts: std::collections::HashMap<&str, usize> = std::collections::HashMap::new();
    for p in problems {
        for (key, words) in pairs {
            if p.contains(key) {
                *counts.entry(words).or_default() += 1;
                break;
            }
        }
    }
    counts
        .into_iter()
        .max_by_key(|(_, n)| *n)
        .map(|(w, _)| w.to_string())
        .unwrap_or_default()
}

/// What to tell the reader when the page could not be read.
pub fn reader_sentence(res: &ParseResult, printed: Option<usize>, problems: &[String]) -> String {
    if res.rows.is_empty() && !res.ambiguous.is_empty() {
        let n = res.ambiguous.len();
        return format!(
            "This page prints {n} flight{} with times around them, and which times belong to which flight cannot be told from the page, so the document does not show them.",
            if n == 1 { "" } else { "s" }
        );
    }
    if !res.rows.is_empty() && printed == Some(0) {
        let n = res.rows.len();
        let why = reader_reason(problems);
        return format!(
            "This page lists {n} flight{}, and none of them could be read off it with certainty, so the document does not show them{}",
            if n == 1 { "" } else { "s" },
            if why.is_empty() { ".".to_string() } else { format!(" ({why}).") }
        );
    }
    if res.unread.is_empty() {
        return String::new();
    }
    let mut fields = Vec::new();
    for (_, why) in &res.unread {
        for (key, words) in [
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
        format!("{} and {}", fields[..fields.len() - 1].join(", "), fields[fields.len() - 1])
    } else if let Some(f) = fields.first() {
        f.to_string()
    } else {
        "the flight rows".to_string()
    };
    format!("This page's layout could not be read for {named}, so the document does not show them.")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pageparse_reads_rows_keeps_offsets_and_flags_bad_pages() {
        let html = "<html><head><title>Flights</title><script>x()</script></head><body><h1>3 flights found</h1><table><tr><td>6E 204</td><td>06:10</td><td>07:25</td><td>1h 15m</td><td>Rs 4,200</td></tr><tr><td>AI 501</td><td>09:00</td><td>10:30</td><td>1h 00m</td><td>Rs 6,000</td></tr></table></body></html>";
        let text = page_text(html);
        assert!(!text.contains("script") && !text.contains('x'));
        assert!(text.contains("3 flights found"));
        assert!(text.lines().any(|l| l.starts_with("6E 204")));
        let res = parse_page(&text);
        assert_eq!(res.claimed, Some(3));
        assert_eq!(res.claimed_text, "3 flights");
        assert_eq!(res.rows.len(), 2);
        let r = &res.rows[0];
        assert_eq!(r.flight(), "6E 204");
        for c in r.cells.values() {
            assert_eq!(&text[c.start..c.end], c.text);
            assert!(locate(&text, c, r).starts_with("line "));
            assert_eq!(re_extract(&text, r, &c.field), c.text);
        }
        // second row's duration disagrees with its clocks -> unread
        assert!(res.unread.iter().any(|(_, w)| w.contains("duration")));
        assert!(!check_row(r, &text).iter().any(|p| p.contains("duration")));
        assert!(check_row(&res.rows[1], &text).iter().any(|p| p.contains("duration")));
        // loose designator is counted loose, not unread
        let loose = parse_page("Header 6E 999\n6E 204 06:10 07:25 1h 15m Rs 4200");
        assert_eq!(loose.loose.len(), 1);
        assert_eq!(loose.rows.len(), 1);
        // repeated flight flagged
        let rep = parse_page("6E 204 06:10 07:25 1h 15m\n6E 204 18:10 19:25 1h 15m");
        assert_eq!(rep.repeats.len(), 1);
        // empty page unread
        let empty = parse_page("   ");
        assert!(!empty.unread.is_empty());
        // zero printed with rows says why
        let probs = check_row(&res.rows[1], &text);
        let sent = reader_sentence(&res, Some(0), &probs);
        assert!(sent.contains("none of them could be read"));
        assert!(sent.contains("times and the duration"));
    }
}
