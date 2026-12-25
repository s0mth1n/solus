//! What a page watch reads, what it ignores, and what it says.
//!
//! Ported from `backend/stick/pagewatch.py`. Pure functions, no I/O, so every
//! rule here is testable on a string. The watch loop itself (fetching,
//! failures, quiet hours, alert wording) stays in the agent crate.
//!
//! Three things a single hash of the page text could not do:
//!
//! - **noise**: a clock, "5 minutes ago", "1,234 people are viewing this" and
//!   a copyright year change on their own are not news. They are masked out of
//!   the fingerprint, so a page whose only change is its own clock stays quiet.
//! - **a part**: `focus` keeps only the lines around a phrase, `ignore` drops
//!   lines that hold a phrase.
//! - **a rule**: "drops below 2000", "temperature above 35", '"Sold out"
//!   disappears' are read once from plain words and judged on the page with no
//!   model call.

use regex::Regex;
use std::sync::OnceLock;

/// Stored characters of ignore phrases.
pub const IGNORE_MAX: usize = 600;
/// Stored characters of the focus phrase.
pub const FOCUS_MAX: usize = 120;
/// Stored characters of the last text.
pub const TEXT_MAX: usize = 20000;

const DATE: &str = r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}|\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?,?\s+\d{4}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}|today|yesterday)";
const TIME: &str =
    r"(?:\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?(?:\s*(?-i:[A-Z]{2,4})\b)?)";
const AGO: &str = r"(?:just now|a (?:few )?(?:seconds?|minutes?|moments?) ago|an? (?:hour|day|week) ago|\d+\s*(?:s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|w|weeks?)\s+ago)";

fn noise() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        let pat = [
            format!(
                r"(?i)\b(?:last\s+)?(?:updated|refreshed|generated|fetched|retrieved|checked|modified|as of|current time|server time|page loaded|published|posted)\b\s*(?:on|at)?\s*:?\s*(?:{DATE}(?:\s*(?:at|,)?\s*{TIME})?|{TIME}|{AGO})"
            ),
            format!("(?i){AGO}"),
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?".to_string(),
            r"\b\d{1,2}:\d{2}:\d{2}(?:\.\d+)?(?:\s*[ap]\.?m\.?)?".to_string(),
            r"(?i)\b\d[\d,.]*\s*[km]?\+?\s+(?:people|users|visitors|viewers|shoppers|others|customers)?\s*(?:are\s+|is\s+)?(?:viewing|watching|online|looking at this|bought (?:this )?(?:in the )?(?:past|last) \w+|visitors?|views?|page ?views|hits|reads|plays)\b".to_string(),
            r"(?i)\b(?:views?|visitors?|page ?views|hits|viewers|reads)\s*[:=]\s*\d[\d,.]*\s*[km]?".to_string(),
            r"(?i)(?:\u{a9}|\(c\)|copyright)\s*\d{4}(?:\s*[-\u{2013}]\s*\d{4})?".to_string(),
        ];
        Regex::new(&pat.join("|")).unwrap()
    })
}

fn block_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)</?(?:p|div|li|ul|ol|tr|table|thead|tbody|h[1-6]|br|hr|section|article|header|footer|nav|aside|main|dt|dd|dl|blockquote|pre|form|option|title|figcaption)\b[^>]*>",
        )
        .unwrap()
    })
}

/// The text with every self-changing span replaced by one marker.
pub fn mask(text: &str) -> String {
    noise().replace_all(text, "\u{2026}").into_owned()
}

/// Visible text of a page, one line per block.
pub fn lines(body: &str) -> Vec<String> {
    static RAW: OnceLock<Regex> = OnceLock::new();
    static TAGS: OnceLock<Regex> = OnceLock::new();
    let raw = RAW.get_or_init(|| {
        Regex::new(r"(?s)<(?:script|style)[^>]*>.*?</(?:script|style)>").unwrap()
    });
    let tags = TAGS.get_or_init(|| Regex::new(r"<[^>]+>").unwrap());
    let text = raw.replace_all(body, " ").into_owned();
    let text = block_re().replace_all(&text, "\n").into_owned();
    let text = tags.replace_all(&text, " ").into_owned();
    text.split('\n')
        .map(|x| x.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|x| !x.is_empty())
        .collect()
}

/// 'Sponsored; Ad' or ["Sponsored", "Ad"] -> ["sponsored", "ad"], bounded so
/// a long list cannot grow the row.
pub fn phrases<I, S>(raw: I, cap: usize) -> Vec<String>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let joined = raw
        .into_iter()
        .map(|s| s.as_ref().to_string())
        .collect::<Vec<_>>()
        .join(";");
    phrases_str(&joined, cap)
}

/// The same, for the stored `ignore_text` string.
pub fn phrases_str(raw: &str, cap: usize) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut used = 0usize;
    for part in raw.split([';', '\n']) {
        let p: String = part.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(80).collect();
        let p = p.to_lowercase();
        if !p.is_empty() && !out.contains(&p) && used + p.chars().count() + 1 <= cap {
            used += p.chars().count() + 1;
            out.push(p);
        }
    }
    out
}

/// The lines a watch compares: the focused part, minus ignored lines.
pub fn view(body: &str, ignore: &[String], focus: &str) -> Vec<String> {
    let mut got = lines(body);
    let f = focus.trim().to_lowercase();
    if !f.is_empty() {
        let mut keep = std::collections::HashSet::new();
        for (i, ln) in got.iter().enumerate() {
            if ln.to_lowercase().contains(&f) {
                keep.insert(i);
                keep.insert(i + 1);
            }
        }
        got = got
            .into_iter()
            .enumerate()
            .filter(|(i, _)| keep.contains(i))
            .map(|(_, l)| l)
            .collect();
    }
    let ign: Vec<&String> = ignore.iter().filter(|p| !p.is_empty()).collect();
    if !ign.is_empty() {
        got.retain(|ln| {
            let low = ln.to_lowercase();
            !ign.iter().any(|p| low.contains(p.as_str()))
        });
    }
    got
}

/// What the hash is taken over: the masked text, whitespace collapsed.
pub fn fingerprint(text: &str) -> String {
    mask(&text.split_whitespace().collect::<Vec<_>>().join(" "))
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

/// Split after a full stop, question mark or exclamation mark, and on line
/// breaks. The Python source uses a lookbehind; the Rust regex crate has no
/// look-around, so the same rule is a scan.
fn units(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\n' {
            out.push(std::mem::take(&mut cur));
            continue;
        }
        cur.push(c);
        if matches!(c, '.' | '!' | '?') {
            let mut saw_space = false;
            while let Some(n) = chars.peek() {
                if n.is_whitespace() && *n != '\n' {
                    saw_space = true;
                    chars.next();
                } else {
                    break;
                }
            }
            if saw_space {
                out.push(std::mem::take(&mut cur));
            }
        }
    }
    out.push(cur);
    out.into_iter()
        .map(|x| x.trim().to_string())
        .filter(|x| !x.is_empty())
        .collect()
}

fn quote(x: &str) -> String {
    let x = x.split_whitespace().collect::<Vec<_>>().join(" ");
    let short: String = if x.chars().count() > 90 {
        format!("{}...", x.chars().take(90).collect::<String>())
    } else {
        x
    };
    format!("\"{short}\"")
}

/// What changed, compared on masked lines and quoted from the real ones.
pub fn diff(old: &str, new: &str, limit: usize) -> String {
    let a = units(old);
    let b = units(new);
    let ka: std::collections::HashSet<String> = a.iter().map(|x| mask(x)).collect();
    let kb: std::collections::HashSet<String> = b.iter().map(|x| mask(x)).collect();
    let mut added: Vec<String> = b.iter().filter(|x| !ka.contains(&mask(x))).cloned().collect();
    let mut gone: Vec<String> = a.iter().filter(|x| !kb.contains(&mask(x))).cloned().collect();
    if added.is_empty() && gone.is_empty() {
        return if fingerprint(old) == fingerprint(new) {
            String::new()
        } else {
            "the text was rewritten".into()
        };
    }
    static SKEL: OnceLock<Regex> = OnceLock::new();
    let skel = SKEL.get_or_init(|| Regex::new(r"\d[\d,.]*").unwrap());
    let mut bits: Vec<String> = Vec::new();
    let mut shown = 0usize;
    let total = added.len() + gone.len();
    if !added.is_empty()
        && !gone.is_empty()
        && skel.replace_all(&mask(&added[0]), "#") == skel.replace_all(&mask(&gone[0]), "#")
    {
        bits.push(format!("{} is now {}", quote(&gone[0]), quote(&added[0])));
        added.remove(0);
        gone.remove(0);
        shown = 2;
    }
    for (verb, side) in [("now says ", &added), ("no longer says ", &gone)] {
        if !side.is_empty() && bits.len() < limit {
            bits.push(format!("{verb}{}", quote(&side[0])));
            shown += 1;
        }
    }
    let rest = total as isize - shown as isize;
    let mut said = bits.join("; ");
    if rest > 0 {
        said += &format!(
            " (and {rest} more line{})",
            if rest > 1 { "s" } else { "" }
        );
    }
    said
}

// ---- conditions from his words ----

const CUR: &str = r"(?:₹|\brs\.?|\binr\b|\$|\busd\b|€|\beur\b|£|\bgbp\b)";
const NUM: &str = r"\d[\d,]*(?:\.\d+)?";

fn cur_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!("(?i)^{CUR}")).unwrap())
}

const MEASURES: &[&str] = &[
    "price", "cost", "rent", "fee", "fare", "temperature", "temp", "rating", "score", "rank",
    "speed", "rate", "salary", "bid", "total", "humidity", "aqi", "count", "stock", "level",
    "value", "mrp", "deposit", "emi", "premium", "odd", "yield", "weight",
];

const GONE: &str = r"(?:disappears?|goes away|is gone|is removed|gets removed|vanishes|is no longer (?:there|shown|listed|on the page))";
const COME: &str = r"(?:appears?|shows up|is (?:there|shown|listed|back|up)|comes back|is added|gets added)";
const SAYS: &str = r"(?:says?|shows?|contains?|mentions?|lists?|reads?)";

fn phrase(raw: &str) -> String {
    static LEAD: OnceLock<Regex> = OnceLock::new();
    static PREFIX: OnceLock<Regex> = OnceLock::new();
    let lead = LEAD.get_or_init(|| Regex::new(r"(?i)^(?:.*?\b(?:when|if|once)\s+)").unwrap());
    let prefix = PREFIX.get_or_init(|| {
        Regex::new(r"(?i)^(?:the\s+)?(?:text|words?|phrase|page\s+\w+)\s+").unwrap()
    });
    let raw = raw.trim();
    let raw = lead.replace(raw, "");
    let raw = prefix.replace(&raw, "");
    raw.trim_matches(|c: char| {
        c == ' ' || matches!(c, '"' | '\'' | '\u{201c}' | '\u{201d}' | '\u{2018}' | '\u{2019}' | '.' | ',')
    })
    .to_string()
}

/// His condition as a rule this module can judge, or None.
#[derive(Debug, Clone, PartialEq)]
pub enum Rule {
    Text { want: bool, text: String },
    Num { op: &'static str, limit: f64, subject: String },
}

impl Rule {
    pub fn kind(&self) -> &'static str {
        match self {
            Rule::Text { .. } => "text",
            Rule::Num { .. } => "num",
        }
    }
}

fn find_bounded(hay: &str, needle: &str) -> Option<usize> {
    if needle.is_empty() {
        return None;
    }
    let hb = hay.as_bytes();
    let nb = needle.as_bytes();
    let mut from = 0usize;
    while let Some(rel) = hay[from..].find(needle) {
        let start = from + rel;
        let end = start + nb.len();
        let before_ok = start == 0 || !hb[start - 1].is_ascii_alphabetic();
        let after_ok = end >= hb.len() || !hb[end].is_ascii_alphabetic();
        if before_ok && after_ok {
            return Some(start);
        }
        from = start + 1;
        if from >= hay.len() || !hay.is_char_boundary(from) {
            break;
        }
    }
    None
}

const OPS: &[(&str, &[&str])] = &[
    (
        "<=",
        &[
            "at most", "no more than", "or less", "or lower", "drop to", "drops to", "fall to",
            "falls to", "go to", "goes to", "come down to", "comes down to", "<=",
        ],
    ),
    (
        ">=",
        &[
            "at least", "no less than", "or more", "or higher", "reach", "reaches", "hit",
            "hits", "rise to", "rises to", "go to", "goes to", "climb to", "climbs to", ">=",
        ],
    ),
    (
        "<",
        &[
            "drops below", "drop below", "falls below", "fall below", "goes below",
            "go below", "dips below", "dip below", "comes down below", "come down below",
            "below", "under", "less than", "lower than", "cheaper than", "<",
        ],
    ),
    (
        ">",
        &[
            "rises above", "rise above", "goes above", "go above", "climbs above",
            "climb above", "jumps above", "jump above", "rises over", "rise over",
            "goes over", "go over", "climbs over", "climb over", "jumps over",
            "jump over", "rises past", "rise past", "goes past", "go past", "climbs past",
            "climb past", "jumps past", "jump past", "above", "over", "more than",
            "higher than", "greater than", "exceeds", "exceed", ">",
        ],
    ),
];

/// Every place an operator's words appear, in the order a regex would try
/// them: earliest first, and at one position the longer phrase first (the
/// Python alternation reads "drops below" before "below").
///
/// EVERY PLACE, NOT THE FIRST ONE: "price under review, price below 100" has
/// "under" with no number after it, and Python's pattern moves on to "below"
/// in the same pass. Stopping at the first word found made that rule
/// unreadable.
fn find_op_candidates(low: &str, op: &str) -> Vec<(usize, usize)> {
    let Some(words) = OPS.iter().find(|(o, _)| *o == op).map(|(_, w)| *w) else {
        return Vec::new();
    };
    let mut found: Vec<(usize, usize)> = Vec::new();
    for w in words {
        if w.len() <= 2 && w.chars().all(|c| matches!(c, '<' | '>' | '=')) {
            let mut from = 0usize;
            while let Some(rel) = low[from..].find(w) {
                let s = from + rel;
                found.push((s, s + w.len()));
                from = s + 1;
                if from >= low.len() || !low.is_char_boundary(from) {
                    break;
                }
            }
        } else {
            let mut from = 0usize;
            while let Some(s) = find_bounded(&low[from..], w) {
                let start = from + s;
                found.push((start, start + w.len()));
                from = start + 1;
                if from >= low.len() || !low.is_char_boundary(from) {
                    break;
                }
            }
        }
    }
    found.sort_by(|a, b| a.0.cmp(&b.0).then(b.1.cmp(&a.1)));
    found.dedup();
    found
}

fn parse_limit(after: &str) -> Option<f64> {
    let mut rest = after.trim_start();
    if let Some(m) = cur_re().find(rest) {
        rest = rest[m.end()..].trim_start();
    }
    static NUM_RE: OnceLock<Regex> = OnceLock::new();
    let num_re = NUM_RE.get_or_init(|| Regex::new(&format!(r"^({NUM})")).unwrap());
    let cap = num_re.captures(rest)?;
    let raw = cap[1].replace(',', "");
    let mut limit: f64 = raw.parse().ok()?;
    let tail = &rest[cap.get(0).unwrap().end()..];
    static K_RE: OnceLock<Regex> = OnceLock::new();
    let k_re = K_RE.get_or_init(|| Regex::new(r"^\s*k\b").unwrap());
    if k_re.is_match(tail) {
        limit *= 1000.0;
    }
    Some(limit)
}

/// His condition as a rule this module can judge, or None.
pub fn rule(cond: &str) -> Option<Rule> {
    let c = cond.split_whitespace().collect::<Vec<_>>().join(" ");
    if c.is_empty() {
        return None;
    }
    static NO_LONGER: OnceLock<Regex> = OnceLock::new();
    static DOESNT: OnceLock<Regex> = OnceLock::new();
    static GONE_RE: OnceLock<Regex> = OnceLock::new();
    static COME_RE: OnceLock<Regex> = OnceLock::new();
    static PAGE_SAYS: OnceLock<Regex> = OnceLock::new();
    let no_longer = NO_LONGER.get_or_init(|| {
        Regex::new(&format!(r"(?i)\bno longer {SAYS}\s+(.+)$")).unwrap()
    });
    let doesnt = DOESNT.get_or_init(|| {
        Regex::new(&format!(
            r"(?i)\b(?:does not|doesn'?t|stops?) (?:{SAYS}|saying|showing)\s+(.+)$"
        ))
        .unwrap()
    });
    let gone_re =
        GONE_RE.get_or_init(|| Regex::new(&format!(r"(?i)^(.+?)\s+{GONE}\s*[.!]?$")).unwrap());
    let come_re =
        COME_RE.get_or_init(|| Regex::new(&format!(r"(?i)^(.+?)\s+{COME}\s*[.!]?$")).unwrap());
    let page_says = PAGE_SAYS.get_or_init(|| {
        Regex::new(&format!(r"(?i)\b(?:page|site|it)\s+{SAYS}\s+(.+)$")).unwrap()
    });
    if let Some(m) = no_longer.captures(&c).or_else(|| doesnt.captures(&c)) {
        let p = phrase(&m[1]);
        if !p.is_empty() {
            return Some(Rule::Text {
                want: false,
                text: p,
            });
        }
    }
    if let Some(m) = gone_re.captures(&c) {
        let p = phrase(&m[1]);
        if !p.is_empty() {
            return Some(Rule::Text {
                want: false,
                text: p,
            });
        }
    }
    if let Some(m) = come_re.captures(&c) {
        let p = phrase(&m[1]);
        if !p.is_empty() && !Regex::new(NUM).unwrap().is_match(&m[1]) {
            return Some(Rule::Text { want: true, text: p });
        }
    }
    if let Some(m) = page_says.captures(&c) {
        let p = phrase(&m[1]);
        if !p.is_empty() {
            return Some(Rule::Text { want: true, text: p });
        }
    }
    let low = c.to_lowercase();
    static WORD: OnceLock<Regex> = OnceLock::new();
    let word_re = WORD.get_or_init(|| Regex::new(r"[a-z]+").unwrap());
    for (op, _) in OPS {
        // The first operator word that is followed by a number wins, as the
        // Python pattern does; a word with no number after it is skipped, not
        // the end of the search.
        for (start, end) in find_op_candidates(&low, op) {
            let Some(limit) = parse_limit(&c[end..]) else {
                continue;
            };
            let before = &low[..start];
            let words: Vec<&str> = word_re.find_iter(before).map(|m| m.as_str()).collect();
            let subject = words
                .iter()
                .rev()
                .find(|w| MEASURES.contains(&w.trim_end_matches('s')))
                .map(|w| w.to_string())
                .unwrap_or_default();
            return Some(Rule::Num {
                op,
                limit,
                subject,
            });
        }
    }
    None
}

/// The rule in plain words.
pub fn describe(r: &Rule) -> String {
    match r {
        Rule::Text { want, text } => format!(
            "\"{text}\" {}",
            if *want { "appears" } else { "disappears" }
        ),
        Rule::Num {
            op,
            limit,
            subject,
        } => {
            let lim = if *limit == limit.trunc() {
                format!("{}", *limit as i64)
            } else {
                format!("{limit}")
            };
            format!("{} {op} {lim}", if subject.is_empty() { "the price" } else { subject })
        }
    }
}

fn numbers(text: &str, subject: &str) -> Vec<String> {
    if !subject.is_empty() {
        let stem = regex::escape(subject.trim_end_matches('s'));
        let re = Regex::new(&format!(r"(?i)\b{stem}s?\b")).unwrap();
        let num_re = Regex::new(NUM).unwrap();
        let mut out = Vec::new();
        for m in re.find_iter(text) {
            let tail: String = text[m.end()..].chars().take(40).collect();
            if let Some(n) = num_re.find(&tail) {
                out.push(n.as_str().to_string());
            }
        }
        return out;
    }
    let pat = format!(
        r"(?i){CUR}\s*({NUM})|({NUM})\s*(?:rupees|rs\b|inr\b|usd\b|dollars|eur\b|euros|pounds)"
    );
    let re = Regex::new(&pat).unwrap();
    re.captures_iter(text)
        .map(|c| {
            c.get(1)
                .or_else(|| c.get(2))
                .map(|m| m.as_str().to_string())
                .unwrap_or_default()
        })
        .filter(|s| !s.is_empty())
        .collect()
}

/// The judged result on the page.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Judged {
    pub met: bool,
    pub value: String,
    pub evidence: String,
}

/// {"met", "value", "evidence"} judged on the page, or None when the page
/// does not settle it by rule (no number, or more than one).
pub fn judge(r: &Rule, text: &str) -> Option<Judged> {
    match r {
        Rule::Text { want, text: needle } => {
            let joined = text.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase();
            let here = joined.contains(&needle.to_lowercase());
            Some(Judged {
                met: here == *want,
                value: if here { "present" } else { "absent" }.into(),
                evidence: String::new(),
            })
        }
        Rule::Num { op, limit, subject } => {
            let found = numbers(&mask(text), subject);
            let mut vals: Vec<(f64, String)> = Vec::new();
            for raw in found {
                if let Ok(v) = raw.replace(',', "").parse::<f64>() {
                    if !vals.iter().any(|(x, _)| (*x - v).abs() < f64::EPSILON) {
                        vals.push((v, raw));
                    }
                }
            }
            if vals.len() != 1 {
                return None;
            }
            let (num, raw) = &vals[0];
            let met = match *op {
                "<" => *num < *limit,
                "<=" => *num <= *limit,
                ">" => *num > *limit,
                ">=" => *num >= *limit,
                _ => false,
            };
            Some(Judged {
                met,
                value: raw.clone(),
                evidence: String::new(),
            })
        }
    }
}
