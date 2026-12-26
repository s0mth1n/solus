//! Exact value-and-unit figure parser and comparator mirroring
//! `backend/stick/figures.py` (no floating-point rounding drift, no `regex` crate).

use std::collections::HashSet;

/// Fixed-point decimal `(scaled_value, scale)` representing `scaled_value / 10^scale`.
#[derive(Debug, Clone, Copy)]
pub struct Dec {
    pub num: i128,
    pub scale: u32,
}

impl Dec {
    pub fn from_int(v: i128) -> Self {
        Self { num: v, scale: 0 }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        let mut t = String::with_capacity(raw.len());
        for ch in raw.trim().chars() {
            if !matches!(ch, '\u{00A0}' | '\u{202F}' | '\'' | '_') {
                t.push(ch);
            }
        }
        let (neg, body) = if let Some(rest) = t.strip_prefix('-') {
            (true, rest)
        } else if let Some(rest) = t.strip_prefix('+') {
            (false, rest)
        } else {
            (false, t.as_str())
        };
        if body.is_empty() {
            return None;
        }
        let norm = if body.contains(',') && body.contains('.') {
            let lc = body.rfind(',').unwrap();
            let ld = body.rfind('.').unwrap();
            if lc > ld {
                body.replace('.', "").replace(',', ".")
            } else {
                body.replace(',', "")
            }
        } else if body.contains(',') || body.contains('.') {
            let sep = if body.contains(',') { ',' } else { '.' };
            let parts: Vec<&str> = body.split(sep).collect();
            let head = parts[0];
            if parts.len() > 2 {
                parts.join("")
            } else if sep == ',' && parts[1].len() == 3 && (1..=3).contains(&head.len()) && head != "0" {
                parts.join("")
            } else if sep == '.' && parts[1] == "000" && (1..=3).contains(&head.len()) {
                parts.join("")
            } else {
                format!("{}.{}", head, parts[1])
            }
        } else {
            body.to_string()
        };
        let (int_p, frac_p) = match norm.split_once('.') {
            Some((a, b)) => (a, b),
            None => (norm.as_str(), ""),
        };
        if (int_p.is_empty() && frac_p.is_empty())
            || !int_p.chars().all(|c| c.is_ascii_digit())
            || !frac_p.chars().all(|c| c.is_ascii_digit())
        {
            return None;
        }
        let digits = format!("{int_p}{frac_p}");
        let mut num = digits.parse::<i128>().ok()?;
        if neg {
            num = -num;
        }
        Some(Self {
            num,
            scale: frac_p.len() as u32,
        })
    }

    pub fn mul_int(self, m: i128) -> Self {
        let mut num = self.num.saturating_mul(m);
        let mut scale = self.scale;
        while scale > 0 && num % 10 == 0 {
            num /= 10;
            scale -= 1;
        }
        Self { num, scale }
    }

    pub fn normalized(mut self) -> Self {
        if self.num == 0 {
            return Self { num: 0, scale: 0 };
        }
        while self.scale > 0 && self.num % 10 == 0 {
            self.num /= 10;
            self.scale -= 1;
        }
        self
    }

    pub fn abs_diff_f64(self, other: Self) -> f64 {
        let a = (self.num as f64) / 10_f64.powi(self.scale as i32);
        let b = (other.num as f64) / 10_f64.powi(other.scale as i32);
        (a - b).abs()
    }
}

impl PartialEq for Dec {
    fn eq(&self, other: &Self) -> bool {
        let a = self.normalized();
        let b = other.normalized();
        a.num == b.num && a.scale == b.scale
    }
}

impl Eq for Dec {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Figure {
    pub text: String,
    pub kind: &'static str, // "num" | "cur" | "pct" | "date"
    pub value: Option<Dec>,
    pub codes: Vec<&'static str>,
    pub dates: Vec<(Option<i32>, Option<u32>, Option<u32>)>,
    pub span: (usize, usize),
    pub unit: &'static str,
}

const SYM_PREFIX: &[(&str, &str)] = &[
    ("us$", "usd"),
    ("a$", "aud"),
    ("c$", "cad"),
    ("s$", "sgd"),
    ("hk$", "hkd"),
    ("nz$", "nzd"),
    ("r$", "brl"),
];

const CUR_CODES: &[&str] = &[
    "usd", "eur", "gbp", "inr", "jpy", "cny", "rub", "krw", "try", "brl", "aud", "cad", "sgd",
    "hkd", "nzd", "chf", "sek", "nok", "dkk", "zar", "aed", "sar", "mxn", "php", "idr", "myr",
    "thb", "vnd", "pln", "czk", "ils", "egp", "ngn", "kes", "bdt", "pkr", "lkr", "npr", "uah",
];

const MAGS: &[(&str, i128)] = &[
    ("trillion", 1_000_000_000_000),
    ("thousand", 1_000),
    ("million", 1_000_000),
    ("billion", 1_000_000_000),
    ("hundred", 100),
    ("crores", 10_000_000),
    ("crore", 10_000_000),
    ("lakhs", 100_000),
    ("lakh", 100_000),
    ("mn", 1_000_000),
    ("bn", 1_000_000_000),
    ("k", 1_000),
    ("m", 1_000_000),
    ("b", 1_000_000_000),
];

const COUNT_UNITS: &[(&str, &str)] = &[
    ("days", "day"),
    ("day", "day"),
    ("weeks", "week"),
    ("week", "week"),
    ("months", "month"),
    ("month", "month"),
    ("years", "year"),
    ("year", "year"),
    ("hours", "hour"),
    ("hour", "hour"),
    ("minutes", "minute"),
    ("minute", "minute"),
    ("nights", "night"),
    ("night", "night"),
    ("people", "person"),
    ("person", "person"),
    ("items", "item"),
    ("item", "item"),
    ("times", "time"),
    ("time", "time"),
    ("pages", "page"),
    ("page", "page"),
    ("users", "user"),
    ("user", "user"),
    ("employees", "employee"),
    ("employee", "employee"),
    ("staff", "staff"),
    ("guests", "guest"),
    ("guest", "guest"),
    ("seats", "seat"),
    ("seat", "seat"),
    ("copies", "copy"),
    ("copy", "copy"),
    ("units", "unit"),
    ("unit", "unit"),
    ("visits", "visit"),
    ("visit", "visit"),
    ("parcels", "parcel"),
    ("parcel", "parcel"),
    ("files", "file"),
    ("file", "file"),
    ("passages", "passage"),
    ("passage", "passage"),
];

const TIME_UNITS: &[&str] = &[
    "second", "minute", "hour", "day", "week", "fortnight", "month", "year",
];

pub const UNIT_WORDS: &[&str] = &[
    "percent", "per", "cent", "pct", "percnt", "dollar", "dollars", "rupee", "rupees", "euro",
    "euros", "pound", "pounds", "yen", "yuan", "won", "ruble", "rubles", "rouble", "roubles",
    "franc", "francs", "dirham", "dirhams", "riyal", "riyals", "peso", "pesos", "ringgit", "baht",
    "dong", "zloty", "shekel", "shekels", "hundred", "thousand", "k", "mn", "million", "m", "bn",
    "billion", "b", "trillion", "lakh", "lakhs", "crore", "crores", "usd", "eur", "gbp", "inr",
    "jpy", "cny", "rub", "krw", "try", "brl", "aud", "cad", "sgd", "hkd", "nzd", "chf", "sek",
    "nok", "dkk", "zar", "aed", "sar", "mxn", "php", "idr", "myr", "thb", "vnd", "pln", "czk",
    "ils", "egp", "ngn", "kes", "bdt", "pkr", "lkr", "npr", "uah", "rs",
];

const NUM_WORDS: &[(&str, i128)] = &[
    ("one", 1),
    ("two", 2),
    ("three", 3),
    ("four", 4),
    ("five", 5),
    ("six", 6),
    ("seven", 7),
    ("eight", 8),
    ("nine", 9),
    ("ten", 10),
    ("eleven", 11),
    ("twelve", 12),
    ("thirteen", 13),
    ("fourteen", 14),
    ("fifteen", 15),
    ("sixteen", 16),
    ("seventeen", 17),
    ("eighteen", 18),
    ("nineteen", 19),
    ("twenty", 20),
    ("thirty", 30),
    ("forty", 40),
    ("fourty", 40),
    ("fifty", 50),
    ("sixty", 60),
    ("seventy", 70),
    ("eighty", 80),
    ("ninety", 90),
];

fn sym_codes(ch: char) -> Option<Vec<&'static str>> {
    match ch {
        '$' => Some(vec!["usd", "cad", "aud", "nzd", "sgd", "hkd", "mxn"]),
        '€' => Some(vec!["eur"]),
        '£' => Some(vec!["gbp"]),
        '₹' => Some(vec!["inr"]),
        '¥' => Some(vec!["jpy", "cny"]),
        '₩' => Some(vec!["krw"]),
        '₽' => Some(vec!["rub"]),
        '₺' => Some(vec!["try"]),
        '₴' => Some(vec!["uah"]),
        '฿' => Some(vec!["thb"]),
        _ => None,
    }
}

fn cur_word_codes(word: &str) -> Option<Vec<&'static str>> {
    match word {
        "dollar" | "dollars" => Some(vec!["usd", "cad", "aud", "nzd", "sgd", "hkd", "mxn"]),
        "rupee" | "rupees" => Some(vec!["inr"]),
        "euro" | "euros" => Some(vec!["eur"]),
        "pound" | "pounds" => Some(vec!["gbp"]),
        "yen" => Some(vec!["jpy"]),
        "yuan" => Some(vec!["cny"]),
        "won" => Some(vec!["krw"]),
        "ruble" | "rubles" | "rouble" | "roubles" => Some(vec!["rub"]),
        "franc" | "francs" => Some(vec!["chf"]),
        "dirham" | "dirhams" => Some(vec!["aed"]),
        "riyal" | "riyals" => Some(vec!["sar"]),
        "peso" | "pesos" => Some(vec!["mxn"]),
        "ringgit" => Some(vec!["myr"]),
        "baht" => Some(vec!["thb"]),
        "dong" => Some(vec!["vnd"]),
        "zloty" => Some(vec!["pln"]),
        "shekel" | "shekels" => Some(vec!["ils"]),
        _ => None,
    }
}

fn month_no(tok: &str) -> Option<u32> {
    match tok.trim_end_matches('.').to_ascii_lowercase().as_str() {
        "jan" | "january" => Some(1),
        "feb" | "february" => Some(2),
        "mar" | "march" => Some(3),
        "apr" | "april" => Some(4),
        "may" => Some(5),
        "jun" | "june" => Some(6),
        "jul" | "july" => Some(7),
        "aug" | "august" => Some(8),
        "sep" | "sept" | "september" => Some(9),
        "oct" | "october" => Some(10),
        "nov" | "november" => Some(11),
        "dec" | "december" => Some(12),
        _ => None,
    }
}

fn overlaps(span: (usize, usize), spans: &[(usize, usize)]) -> bool {
    spans.iter().any(|&(c, d)| span.0 < d && c < span.1)
}

fn codes_before(s: &str, byte_at: usize) -> (Option<Vec<&'static str>>, usize) {
    let win_start = {
        let mut p = byte_at.saturating_sub(16);
        while p > 0 && !s.is_char_boundary(p) {
            p -= 1;
        }
        p
    };
    let slice = &s[win_start..byte_at];
    let trimmed = slice.trim_end();
    if trimmed.is_empty() {
        return (None, byte_at);
    }
    let trim_end_byte = win_start + trimmed.len();
    let low = trimmed.to_ascii_lowercase();
    for &(pfx, code) in SYM_PREFIX {
        if low.ends_with(pfx) {
            return (Some(vec![code]), trim_end_byte - pfx.len());
        }
    }
    if let Some(last_ch) = trimmed.chars().last() {
        if let Some(cs) = sym_codes(last_ch) {
            return (Some(cs), trim_end_byte - last_ch.len_utf8());
        }
    }
    // Check last whitespace-delimited token: standalone "Rs"/"Rs." or 3-letter code.
    let tok_start = trimmed
        .rfind(|c: char| !c.is_alphanumeric() && c != '.')
        .map(|i| i + 1)
        .unwrap_or(0);
    let last_tok = &trimmed[tok_start..];
    let lt = last_tok.trim_end_matches('.').to_ascii_lowercase();
    // "Rs" must stand alone (not tail of "dollars" or "hours").
    if lt == "rs" {
        return (Some(vec!["inr"]), win_start + tok_start);
    }
    if let Some(&c) = CUR_CODES.iter().find(|&&c| c == lt) {
        return (Some(vec![c]), win_start + tok_start);
    }
    (None, byte_at)
}

fn next_word_at(s: &str, at: usize) -> Option<(String, usize, usize)> {
    let bytes = s.as_bytes();
    let mut i = at;
    while i < bytes.len() && (s[i..].starts_with(' ') || s[i..].starts_with('\t') || s[i..].starts_with('-')) {
        i += 1;
    }
    if i >= s.len() {
        return None;
    }
    let rest = &s[i..];
    if rest.starts_with('%') {
        return Some(("%".to_string(), i, i + 1));
    }
    let start = i;
    let mut end = i;
    for ch in rest.chars() {
        if ch.is_alphanumeric() {
            end += ch.len_utf8();
        } else {
            break;
        }
    }
    if end == start {
        return None;
    }
    Some((s[start..end].to_ascii_lowercase(), start, end))
}

fn unit_after(s: &str, end: usize) -> (Option<(&'static str, Vec<&'static str>, i128)>, usize) {
    let Some((w, ws, we)) = next_word_at(s, end) else {
        return (None, end);
    };
    if w == "%" || w == "percent" || w == "pct" || w == "percnt" {
        return (Some(("pct", Vec::new(), 1)), we);
    }
    if w == "per" {
        if let Some((w2, _, w2e)) = next_word_at(s, we) {
            if w2 == "cent" {
                return (Some(("pct", Vec::new(), 1)), w2e);
            }
        }
    }
    if let Some(&code) = CUR_CODES.iter().find(|&&c| c == w) {
        return (Some(("cur", vec![code], 1)), we);
    }
    if w == "rs" {
        return (Some(("cur", vec!["inr"], 1)), we);
    }
    if let Some(cs) = cur_word_codes(&w) {
        let mut stop = we;
        if cs.as_slice() == ["gbp"] {
            if let Some((w2, _, w2e)) = next_word_at(s, we) {
                if w2 == "sterling" {
                    stop = w2e;
                }
            }
        }
        return (Some(("cur", cs, 1)), stop);
    }
    // Check pin word like "us dollars"
    if let Some((w2, _, w2e)) = next_word_at(s, we) {
        if let Some(cs) = cur_word_codes(&w2) {
            let pinned = match w.as_str() {
                "us" | "american" => Some(vec!["usd"]),
                "canadian" => Some(vec!["cad"]),
                "australian" => Some(vec!["aud"]),
                "singapore" => Some(vec!["sgd"]),
                "indian" => Some(vec!["inr"]),
                "british" => Some(vec!["gbp"]),
                _ => None,
            };
            return (Some(("cur", pinned.unwrap_or(cs), 1)), w2e);
        }
    }
    if let Some(&(_, mult)) = MAGS.iter().find(|&&(m, _)| m == w) {
        // Bare "m" / "b" only count when attached without space (e.g. "1.5m").
        if matches!(w.as_str(), "m" | "b") && ws > end {
            return (None, end);
        }
        return (Some(("mag", Vec::new(), mult)), we);
    }
    (None, end)
}

fn count_unit_after(s: &str, at: usize) -> (Option<&'static str>, usize) {
    let Some((w, _, we)) = next_word_at(s, at) else {
        return (None, at);
    };
    if let Some(&(_, canon)) = COUNT_UNITS.iter().find(|&&(k, _)| k == w) {
        (Some(canon), we)
    } else {
        (None, at)
    }
}

fn parse_day_ordinal(tok: &str) -> Option<u32> {
    let d = tok
        .trim_end_matches("st")
        .trim_end_matches("nd")
        .trim_end_matches("rd")
        .trim_end_matches("th");
    if !d.is_empty() && d.chars().all(|c| c.is_ascii_digit()) {
        d.parse::<u32>().ok().filter(|&n| (1..=31).contains(&n))
    } else {
        None
    }
}

fn parse_dates(s: &str, spans: &mut Vec<(usize, usize)>, out: &mut Vec<Figure>) {
    // 1. ISO YYYY-MM-DD
    let bytes = s.as_bytes();
    let mut i = 0;
    while i + 10 <= bytes.len() {
        let prev_digit = i > 0 && bytes[i - 1].is_ascii_digit();
        let next_digit = i + 10 < bytes.len() && bytes[i + 10].is_ascii_digit();
        if !prev_digit
            && !next_digit
            && bytes[i..i + 4].iter().all(|b| b.is_ascii_digit())
            && bytes[i + 4] == b'-'
            && bytes[i + 5..i + 7].iter().all(|b| b.is_ascii_digit())
            && bytes[i + 7] == b'-'
            && bytes[i + 8..i + 10].iter().all(|b| b.is_ascii_digit())
        {
            if let (Ok(y), Ok(m), Ok(d)) = (
                s[i..i + 4].parse::<i32>(),
                s[i + 5..i + 7].parse::<u32>(),
                s[i + 8..i + 10].parse::<u32>(),
            ) {
                if (1..=12).contains(&m) && (1..=31).contains(&d) && !overlaps((i, i + 10), spans) {
                    spans.push((i, i + 10));
                    out.push(Figure {
                        text: s[i..i + 10].to_string(),
                        kind: "date",
                        value: None,
                        codes: Vec::new(),
                        dates: vec![(Some(y), Some(m), Some(d))],
                        span: (i, i + 10),
                        unit: "",
                    });
                    i += 10;
                    continue;
                }
            }
        }
        i += 1;
    }

    // 2. Word-token dates: "19 Dec 2026", "December 19, 2026", "Dec 2026".
    let mut toks: Vec<(usize, usize, String)> = Vec::new();
    let mut p = 0;
    while p < s.len() {
        let ch = s[p..].chars().next().unwrap();
        if ch.is_alphanumeric() {
            let st = p;
            let mut en = p;
            while en < s.len() {
                let c = s[en..].chars().next().unwrap();
                if c.is_alphanumeric() {
                    en += c.len_utf8();
                } else {
                    break;
                }
            }
            toks.push((st, en, s[st..en].to_ascii_lowercase()));
            p = en;
        } else {
            p += ch.len_utf8();
        }
    }
    for idx in 0..toks.len() {
        let (st, en, ref w) = toks[idx];
        let Some(mo) = month_no(w) else {
            continue;
        };
        // dmy: "<d> <month> [year]"
        if idx > 0 {
            let (pst, _, ref pw) = toks[idx - 1];
            if let Some(d) = parse_day_ordinal(pw) {
                let mut end = en;
                let mut yr = None;
                if let Some(&(yst, yen, ref yw)) = toks.get(idx + 1) {
                    if yw.len() == 4 && yw.chars().all(|c| c.is_ascii_digit()) {
                        let gap = &s[en..yst];
                        if gap.trim().trim_matches(',').is_empty() {
                            yr = yw.parse::<i32>().ok();
                            end = yen;
                        }
                    }
                }
                if !overlaps((pst, end), spans) {
                    spans.push((pst, end));
                    out.push(Figure {
                        text: s[pst..end].trim().to_string(),
                        kind: "date",
                        value: None,
                        codes: Vec::new(),
                        dates: vec![(yr, Some(mo), Some(d))],
                        span: (pst, end),
                        unit: "",
                    });
                    continue;
                }
            }
        }
        // mdy: "<month> <d>[, <year>]"
        if let Some(&(_, den, ref dw)) = toks.get(idx + 1) {
            if let Some(d) = parse_day_ordinal(dw) {
                let mut end = den;
                let mut yr = None;
                if let Some(&(yst, yen, ref yw)) = toks.get(idx + 2) {
                    if yw.len() == 4 && yw.chars().all(|c| c.is_ascii_digit()) {
                        let gap = &s[den..yst];
                        if gap.trim().trim_matches(',').is_empty() {
                            yr = yw.parse::<i32>().ok();
                            end = yen;
                        }
                    }
                }
                if !overlaps((st, end), spans) {
                    spans.push((st, end));
                    out.push(Figure {
                        text: s[st..end].trim().to_string(),
                        kind: "date",
                        value: None,
                        codes: Vec::new(),
                        dates: vec![(yr, Some(mo), Some(d))],
                        span: (st, end),
                        unit: "",
                    });
                    continue;
                }
            } else if dw.len() == 4 && dw.chars().all(|c| c.is_ascii_digit()) {
                if let Ok(yr) = dw.parse::<i32>() {
                    if (1900..=2100).contains(&yr) && !overlaps((st, den), spans) {
                        spans.push((st, den));
                        out.push(Figure {
                            text: s[st..den].trim().to_string(),
                            kind: "date",
                            value: None,
                            codes: Vec::new(),
                            dates: vec![(Some(yr), Some(mo), None)],
                            span: (st, den),
                            unit: "",
                        });
                    }
                }
            }
        }
    }

    // 3. Slash dates: d/m/yyyy or yearless d/m (skipping fractions, 24/7, and ratings).
    static SLASH_FULL: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static SLASH_DM: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static FRACTION_AFTER: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static SCORE_BEFORE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let full_re = SLASH_FULL
        .get_or_init(|| regex::Regex::new(r"(\d{1,2})/(\d{1,2})/(\d{2,4})").unwrap());
    let dm_re = SLASH_DM.get_or_init(|| regex::Regex::new(r"(\d{1,2})/(\d{1,2})").unwrap());
    let frac_re = FRACTION_AFTER.get_or_init(|| {
        regex::Regex::new(
            r"(?i)^\s*(?:cups?|tsp|tbsp|teaspoons?|tablespoons?|oz|ounces?|lb|lbs|pounds?|grams?|g|kg|ml|litres?|liters?|miles?|km|metres?|meters?|inches?|ft|feet|hours?|minutes?|seconds?|percent)\b",
        )
        .unwrap()
    });
    let score_re = SCORE_BEFORE
        .get_or_init(|| regex::Regex::new(r"(?i)\b(?:rated|rating|score[sd]?|stars?)\b[^\d\n]{0,8}$").unwrap());
    for cap in full_re.captures_iter(s) {
        let m = cap.get(0).unwrap();
        let (st, en) = (m.start(), m.end());
        if (st > 0 && (bytes[st - 1].is_ascii_digit() || bytes[st - 1] == b'/'))
            || (en < bytes.len() && bytes[en].is_ascii_digit())
            || overlaps((st, en), spans)
        {
            continue;
        }
        let Ok(a) = cap[1].parse::<u32>() else { continue };
        let Ok(b) = cap[2].parse::<u32>() else { continue };
        let Ok(mut y) = cap[3].parse::<i32>() else { continue };
        if y < 100 {
            y += 2000;
        }
        let mut dates = Vec::new();
        if (1..=31).contains(&a) && (1..=12).contains(&b) {
            dates.push((Some(y), Some(b), Some(a)));
        }
        if (1..=31).contains(&b) && (1..=12).contains(&a) && !dates.contains(&(Some(y), Some(a), Some(b))) {
            dates.push((Some(y), Some(a), Some(b)));
        }
        if !dates.is_empty() {
            spans.push((st, en));
            out.push(Figure {
                text: m.as_str().to_string(),
                kind: "date",
                value: None,
                codes: Vec::new(),
                dates,
                span: (st, en),
                unit: "",
            });
        }
    }
    for cap in dm_re.captures_iter(s) {
        let m = cap.get(0).unwrap();
        let (st, en) = (m.start(), m.end());
        if (st > 0 && (bytes[st - 1].is_ascii_digit() || matches!(bytes[st - 1], b'/' | b'.')))
            || (en < bytes.len() && (bytes[en].is_ascii_digit() || bytes[en] == b'/'))
            || overlaps((st, en), spans)
            || m.as_str() == "24/7"
        {
            continue;
        }
        let tail_end = s[en..].char_indices().nth(20).map(|(i, _)| en + i).unwrap_or(s.len());
        if frac_re.is_match(&s[en..tail_end]) {
            continue;
        }
        let mut head_start = st.saturating_sub(16);
        while head_start > 0 && !s.is_char_boundary(head_start) {
            head_start -= 1;
        }
        if score_re.is_match(&s[head_start..st]) {
            continue;
        }
        let Ok(a) = cap[1].parse::<u32>() else { continue };
        let Ok(b) = cap[2].parse::<u32>() else { continue };
        let mut dates = Vec::new();
        if (1..=31).contains(&a) && (1..=12).contains(&b) {
            dates.push((None, Some(b), Some(a)));
        }
        if (1..=31).contains(&b) && (1..=12).contains(&a) && !dates.contains(&(None, Some(a), Some(b))) {
            dates.push((None, Some(a), Some(b)));
        }
        if !dates.is_empty() {
            spans.push((st, en));
            out.push(Figure {
                text: m.as_str().to_string(),
                kind: "date",
                value: None,
                codes: Vec::new(),
                dates,
                span: (st, en),
                unit: "",
            });
        }
    }
}

fn glued_cur_prefix(s: &str, start: usize) -> bool {
    const UPPER_CODES: &[&str] = &[
        "USD", "EUR", "GBP", "INR", "JPY", "CNY", "AUD", "CAD", "SGD", "HKD", "NZD", "CHF", "AED",
        "SAR", "MYR", "PKR", "BDT", "LKR", "NPR",
    ];
    let raw = s[..start].trim_end_matches('.');
    for code in UPPER_CODES {
        if raw.ends_with(code) {
            let pfx_start = raw.len() - code.len();
            if raw[..pfx_start].chars().next_back().map_or(true, |c| !c.is_alphabetic()) {
                return true;
            }
        }
    }
    let rb = raw.as_bytes();
    if rb.len() >= 2 && rb[rb.len() - 2..].eq_ignore_ascii_case(b"rs") {
        let pfx_start = rb.len() - 2;
        if raw[..pfx_start].chars().next_back().map_or(true, |c| !c.is_alphabetic()) {
            return true;
        }
    }
    false
}

fn parse_numeric_tokens(s: &str, spans: &mut Vec<(usize, usize)>, out: &mut Vec<Figure>) {
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        let starts_num = b.is_ascii_digit();
        if !starts_num {
            i += 1;
            continue;
        }
        // Reject when immediately attached to a letter/word char before (e.g. "v2"),
        // except glued currency codes like "Rs500", "USD100", "GBP50".
        if i > 0 && bytes[i - 1].is_ascii_alphanumeric() && !glued_cur_prefix(s, i) {
            i += 1;
            continue;
        }
        let start = i;
        let mut end = i;
        while end < bytes.len() {
            let c = bytes[end];
            if c.is_ascii_digit() {
                end += 1;
            } else if matches!(c, b',' | b'.')
                && end + 1 < bytes.len()
                && bytes[end + 1].is_ascii_digit()
            {
                end += 1;
            } else {
                break;
            }
        }
        i = end;
        if overlaps((start, end), spans) {
            continue;
        }
        let raw = &s[start..end];
        let Some(val) = Dec::parse(raw) else {
            continue;
        };
        let (codes_opt, pre) = codes_before(s, start);
        let (after_opt, stop_after) = unit_after(s, end);
        let mut kind = "num";
        let mut codes: Vec<&'static str> = Vec::new();
        let mut mult: i128 = 1;
        let mut stop = end;
        if let Some((ak, ac, am)) = after_opt {
            if ak == "pct" {
                kind = "pct";
                stop = stop_after;
            } else if ak == "cur" {
                kind = "cur";
                codes = ac;
                stop = stop_after;
                if let (Some(("mag", _, mm)), mstop) = unit_after(s, stop) {
                    mult = mm;
                    stop = mstop;
                }
            } else if ak == "mag" {
                mult = am;
                stop = stop_after;
            }
        }
        if kind == "num" {
            if let Some(cs) = codes_opt {
                kind = "cur";
                codes = cs;
            }
        }
        let mut unit = "";
        if kind == "num" {
            let (cu, cu_end) = count_unit_after(s, stop);
            if let Some(u) = cu {
                unit = u;
                stop = cu_end;
            }
        }
        let head = if pre < start { &s[pre..start] } else { "" };
        let tail = &s[end..stop];
        let text = format!("{head}{raw}{tail}")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        spans.push((start, end));
        out.push(Figure {
            text: if text.is_empty() { raw.to_string() } else { text },
            kind,
            value: Some(val.mul_int(mult)),
            codes,
            dates: Vec::new(),
            span: (start, end),
            unit,
        });
    }
}

fn parse_spelled(s: &str, spans: &mut Vec<(usize, usize)>, out: &mut Vec<Figure>) {
    let mut toks: Vec<(usize, usize, String)> = Vec::new();
    let mut p = 0;
    while p < s.len() {
        let ch = s[p..].chars().next().unwrap();
        if ch.is_alphabetic() {
            let st = p;
            let mut en = p;
            while en < s.len() {
                let c = s[en..].chars().next().unwrap();
                if c.is_alphabetic() {
                    en += c.len_utf8();
                } else {
                    break;
                }
            }
            toks.push((st, en, s[st..en].to_ascii_lowercase()));
            p = en;
        } else {
            p += ch.len_utf8();
        }
    }
    let mut idx = 0;
    while idx < toks.len() {
        let (st, _, ref w) = toks[idx];
        let is_num_w = NUM_WORDS.iter().any(|&(k, _)| k == w);
        if !is_num_w {
            idx += 1;
            continue;
        }
        let mut total = 0i128;
        let mut current = 0i128;
        let mut j = idx;
        let mut end = toks[idx].1;
        while j < toks.len() {
            let (jst, jen, ref jw) = toks[j];
            if j > idx {
                let gap = &s[toks[j - 1].1..jst];
                if !gap.chars().all(|c| c.is_whitespace() || c == '-') {
                    break;
                }
            }
            if let Some(&(_, v)) = NUM_WORDS.iter().find(|&&(k, _)| k == jw) {
                current += v;
                end = jen;
                j += 1;
            } else if jw == "hundred" {
                current = current.max(1) * 100;
                end = jen;
                j += 1;
            } else if jw == "thousand" {
                total += current.max(1) * 1_000;
                current = 0;
                end = jen;
                j += 1;
            } else if jw == "million" {
                total += current.max(1) * 1_000_000;
                current = 0;
                end = jen;
                j += 1;
            } else if jw == "and" && j + 1 < toks.len() {
                let nx = &toks[j + 1].2;
                if NUM_WORDS.iter().any(|&(k, _)| k == nx) {
                    j += 1;
                } else {
                    break;
                }
            } else {
                break;
            }
        }
        idx = j.max(idx + 1);
        if overlaps((st, end), spans) {
            continue;
        }
        let val = total + current;
        let (after_opt, astop) = unit_after(s, end);
        let (cu, cu_end) = count_unit_after(s, end);
        let (kind, codes, unit, stop) = match after_opt {
            Some(("pct", _, _)) => ("pct", Vec::new(), "", astop),
            Some(("cur", cs, _)) => ("cur", cs, "", astop),
            _ => match cu {
                Some(u) => ("num", Vec::new(), u, cu_end),
                None => continue, // spelled number with no unit is not a figure
            },
        };
        spans.push((st, end));
        out.push(Figure {
            text: s[st..stop].split_whitespace().collect::<Vec<_>>().join(" "),
            kind,
            value: Some(Dec::from_int(val)),
            codes,
            dates: Vec::new(),
            span: (st, end),
            unit,
        });
    }
}

/// Extract every figure (dates, currencies, percentages, magnitudes, counts,
/// and spelled numbers beside units) in written order.
pub fn figures(text: &str) -> Vec<Figure> {
    let mut out = Vec::new();
    let mut spans = Vec::new();
    parse_dates(text, &mut spans, &mut out);
    parse_numeric_tokens(text, &mut spans, &mut out);
    parse_spelled(text, &mut spans, &mut out);
    out.sort_by_key(|f| f.span.0);
    // Range unit sharing: "$1,299-1,499" or "1,299 to 1,499 dollars".
    for i in 1..out.len() {
        let gap = &text[out[i - 1].span.1..out[i].span.0];
        let g = gap.trim();
        let is_range = matches!(g, "-" | "–" | "—" | "to" | "and" | "through" | "~");
        if !is_range {
            continue;
        }
        if out[i].kind == "num" && out[i - 1].kind == "cur" {
            out[i].kind = "cur";
            out[i].codes = out[i - 1].codes.clone();
        } else if out[i - 1].kind == "num" && out[i].kind == "cur" {
            out[i - 1].kind = "cur";
            out[i - 1].codes = out[i].codes.clone();
        }
    }
    out
}

fn date_pair(
    claim: (Option<i32>, Option<u32>, Option<u32>),
    src: (Option<i32>, Option<u32>, Option<u32>),
) -> bool {
    let (cy, cm, cd) = claim;
    let (sy, sm, sd) = src;
    if cm.is_none() || sm.is_none() || cm != sm {
        return false;
    }
    if cd.is_some() && sd.is_some() && cd != sd {
        return false;
    }
    if cd.is_some() && sd.is_none() {
        return false;
    }
    if cy.is_some() && sy.is_some() && cy != sy {
        return false;
    }
    true
}

pub fn same(claim: &Figure, src: &Figure) -> bool {
    if claim.kind == "date" || src.kind == "date" {
        return claim.kind == "date"
            && src.kind == "date"
            && claim
                .dates
                .iter()
                .any(|&c| src.dates.iter().any(|&s| date_pair(c, s)));
    }
    let (Some(cv), Some(sv)) = (claim.value, src.value) else {
        return false;
    };
    if cv != sv {
        return false;
    }
    if !claim.unit.is_empty() && !src.unit.is_empty() && claim.unit != src.unit {
        return false;
    }
    if claim.kind == "num" || src.kind == "num" {
        return true;
    }
    if claim.kind != src.kind {
        return false;
    }
    if claim.kind == "pct" {
        return true;
    }
    if !claim.codes.is_empty() && !src.codes.is_empty() {
        return claim.codes.iter().any(|c| src.codes.contains(c));
    }
    true
}

pub fn missing<'a>(claim_figs: &'a [Figure], src_figs: &[Figure]) -> Vec<&'a Figure> {
    claim_figs
        .iter()
        .filter(|c| !src_figs.iter().any(|s| same(c, s)))
        .collect()
}

pub fn nearest<'a>(fig: &Figure, src_figs: &'a [Figure]) -> Option<&'a Figure> {
    let pool: Vec<&Figure> = src_figs
        .iter()
        .filter(|g| {
            g.kind == fig.kind
                && (g.unit == fig.unit
                    || (TIME_UNITS.contains(&fig.unit) && TIME_UNITS.contains(&g.unit)))
        })
        .collect();
    if pool.is_empty() {
        return None;
    }
    if fig.kind == "date" || fig.value.is_none() {
        return Some(pool[0]);
    }
    let fv = fig.value.unwrap();
    pool.into_iter().min_by(|a, b| {
        let da = a.value.map(|v| v.abs_diff_f64(fv)).unwrap_or(f64::MAX);
        let db = b.value.map(|v| v.abs_diff_f64(fv)).unwrap_or(f64::MAX);
        da.partial_cmp(&db).unwrap_or(std::cmp::Ordering::Equal)
    })
}

pub fn unit_word_set() -> HashSet<&'static str> {
    UNIT_WORDS.iter().copied().collect()
}

#[cfg(test)]
mod honesty_tests {
    use super::*;

    #[test]
    fn parses_yearless_dates_glued_currencies_and_sterling() {
        let d_claim = figures("on 03/03");
        let d_src = figures("on 3 March");
        assert!(!d_claim.is_empty() && missing(&d_claim, &d_src).is_empty());
        assert!(figures("1/2 cup of sugar").iter().all(|f| f.kind != "date"));
        assert!(figures("open 24/7").iter().all(|f| f.kind != "date"));
        assert!(figures("rated 9/10").iter().all(|f| f.kind != "date"));

        let g1 = figures("Rs500");
        let g2 = figures("500Rs");
        let g3 = figures("Rs 500");
        assert_eq!(g1.len(), 1);
        assert_eq!(g1[0].kind, "cur");
        assert!(missing(&g1, &g3).is_empty());
        assert!(missing(&g2, &g3).is_empty());
        assert!(missing(&figures("USD100"), &figures("$100")).is_empty());
        assert!(figures("mp3").is_empty());
        assert!(figures("50 pounds sterling")[0].text.to_ascii_lowercase().contains("sterling"));
    }
}
