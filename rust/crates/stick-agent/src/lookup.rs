//! Lookup routing, origin checking, dynamic honesty markers, and unearned-count
//! gates mirroring `backend/stick/lookup.py` (VISION V38, V43, V44, V46).

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Origin {
    HisWord,
    Page,
    OurStore,
    Unknown,
}

/// Map stored fact `(source, trust)` columns to an origin (VISION V46).
/// `dream` and `peer` are NOT evidence for any class -> `Origin::Unknown`.
pub fn origin_of(source: Option<&str>, trust: Option<&str>) -> Origin {
    let src = source.unwrap_or("").trim().to_ascii_lowercase();
    let tr = trust.unwrap_or("").trim().to_ascii_lowercase();
    if src == "dream" || tr == "peer" {
        return Origin::Unknown;
    }
    if tr == "owner" || matches!(src.as_str(), "chat" | "app" | "whatsapp_import") {
        return Origin::HisWord;
    }
    if tr == "web" || src == "tool" {
        return Origin::Page;
    }
    Origin::Unknown
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LookupClass {
    L, // live outside
    R, // his own record
    S, // stable
    O, // our own state
    U, // unretrievable
    Q, // no proposition yet
}

impl LookupClass {
    pub fn fills(self) -> &'static [Origin] {
        match self {
            LookupClass::L => &[Origin::Page, Origin::OurStore],
            LookupClass::R => &[Origin::HisWord, Origin::OurStore],
            LookupClass::O => &[Origin::OurStore],
            LookupClass::S | LookupClass::U | LookupClass::Q => &[],
        }
    }

    pub fn not_checked(self) -> bool {
        matches!(self, LookupClass::L | LookupClass::U)
    }

    pub fn need(self) -> &'static str {
        match self {
            LookupClass::L => "a live page that carries it",
            LookupClass::R => "the message where he said it",
            LookupClass::S => "nothing - there is nothing to look up",
            LookupClass::O => "a record of it in our own store",
            LookupClass::U => "a source that publishes it",
            LookupClass::Q => "which thing he means",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Band {
    Intraday,
    Daily,
    Weekly,
    Quarterly,
    Yearly,
    Event,
}

impl Band {
    pub fn tolerance_hours(self) -> f64 {
        match self {
            Band::Intraday => 6.0,
            Band::Daily => 24.0,
            Band::Weekly => 168.0,
            Band::Quarterly => 2016.0,
            Band::Yearly => 8760.0,
            Band::Event => 0.0,
        }
    }
}

#[derive(Debug, Clone)]
pub struct Proposition {
    pub text: String,
    pub cls: LookupClass,
    pub band: Option<Band>,
    pub stored_value: Option<String>,
    pub stored_age_days: Option<f64>,
    pub stored_origin: Origin,
    pub action_in_ask: bool,
    pub attempted: bool,
    pub attempt_outcome: Option<String>,
}

impl Default for Proposition {
    fn default() -> Self {
        Self {
            text: String::new(),
            cls: LookupClass::S,
            band: None,
            stored_value: None,
            stored_age_days: None,
            stored_origin: Origin::Unknown,
            action_in_ask: false,
            attempted: false,
            attempt_outcome: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Decision {
    pub action: &'static str,
    pub fetch: bool,
    pub state: Option<&'static str>,
    pub why: String,
}

pub const QUOTED_CLAUSE: &str = "quoted from a search result, not read off the page";

pub fn in_band(band: Option<Band>, age_days: Option<f64>) -> bool {
    let (Some(b), Some(age)) = (band, age_days) else {
        return false;
    };
    if age <= 0.0 || b.tolerance_hours() <= 0.0 {
        return false;
    }
    age * 24.0 <= b.tolerance_hours()
}

pub fn decide(p: &Proposition) -> Decision {
    match p.cls {
        LookupClass::Q => {
            return Decision {
                action: "ask",
                fetch: false,
                state: None,
                why: "the referent is unresolved".to_string(),
            };
        }
        LookupClass::S => {
            return Decision {
                action: "answer-plain",
                fetch: false,
                state: Some("plain"),
                why: "nothing maintains it".to_string(),
            };
        }
        _ => {}
    }

    let fills = p.cls.fills();
    let has_val = p.stored_value.as_deref().map(|s| !s.is_empty()).unwrap_or(false);
    let usable = has_val && (fills.is_empty() || fills.contains(&p.stored_origin));

    if has_val && !usable && p.cls != LookupClass::L {
        let why = match (p.stored_origin, p.cls) {
            (Origin::Unknown, _) => format!(
                "{:?}: the stored copy does not say where it came from, so it cannot answer this",
                p.cls
            ),
            (Origin::Page, LookupClass::R) => {
                "R: a page's word is not what he told us, so it is not his record".to_string()
            }
            (Origin::HisWord, LookupClass::O) => {
                "O: his words are his record, not something this app did, so they cannot answer for our own state".to_string()
            }
            (o, k) => format!("{k:?}: a copy from {o:?} cannot answer for {k:?}"),
        };
        return Decision {
            action: "declare-unknown",
            fetch: false,
            state: Some("unknown"),
            why,
        };
    }

    match p.cls {
        LookupClass::R => {
            if has_val {
                Decision {
                    action: "answer-dated",
                    fetch: false,
                    state: Some("dated"),
                    why: "his own record, with when it was learned".to_string(),
                }
            } else {
                Decision {
                    action: "declare-unknown",
                    fetch: false,
                    state: Some("unknown"),
                    why: "our record holds nothing for it".to_string(),
                }
            }
        }
        LookupClass::O => {
            if has_val {
                Decision {
                    action: "read-own-state",
                    fetch: false,
                    state: Some("dated"),
                    why: "our own store holds it".to_string(),
                }
            } else {
                Decision {
                    action: "declare-unknown",
                    fetch: false,
                    state: Some("unknown"),
                    why: "our own store holds no record of it".to_string(),
                }
            }
        }
        LookupClass::U => {
            if p.attempted {
                Decision {
                    action: "declare-unknown",
                    fetch: false,
                    state: Some("unknown"),
                    why: format!(
                        "attempted once: {}",
                        p.attempt_outcome.as_deref().unwrap_or("empty")
                    ),
                }
            } else {
                Decision {
                    action: "attempt-once",
                    fetch: true,
                    state: None,
                    why: "one look, to establish absence".to_string(),
                }
            }
        }
        LookupClass::L => {
            if p.attempted {
                if p.attempt_outcome.as_deref() == Some("content") {
                    return Decision {
                        action: "fetch",
                        fetch: false,
                        state: Some("verified"),
                        why: "fetched this turn".to_string(),
                    };
                }
                return Decision {
                    action: "declare-unknown",
                    fetch: false,
                    state: Some("unknown"),
                    why: "the attempt returned nothing usable".to_string(),
                };
            }
            if p.action_in_ask {
                return Decision {
                    action: "fetch",
                    fetch: true,
                    state: None,
                    why: "the ask spends or commits, whatever the band".to_string(),
                };
            }
            if !usable {
                let why = if has_val && p.stored_origin == Origin::HisWord {
                    "L: his words are his record, not a live value, so go and look".to_string()
                } else if has_val {
                    "L: the stored copy cannot answer this, so go and look".to_string()
                } else {
                    "nothing stored for it".to_string()
                };
                return Decision {
                    action: "fetch",
                    fetch: true,
                    state: None,
                    why,
                };
            }
            match p.band {
                None => Decision {
                    action: "fetch",
                    fetch: true,
                    state: None,
                    why: "no band known: retrieve anyway".to_string(),
                },
                Some(b) if in_band(Some(b), p.stored_age_days) => Decision {
                    action: "answer-dated",
                    fetch: false,
                    state: Some("dated"),
                    why: format!("inside the {b:?} band"),
                },
                Some(b) => Decision {
                    action: "fetch",
                    fetch: true,
                    state: None,
                    why: format!("outside the {b:?} band"),
                },
            }
        }
        LookupClass::S | LookupClass::Q => unreachable!(),
    }
}

/// Compose a marker sentence strictly from this turn's record (VISION V43).
/// Returns `None` when the subject or required evidence field is missing so a
/// constant boilerplate sentence can never be emitted.
pub fn compose_state(
    state: &str,
    subject: &str,
    value: Option<&str>,
    learned: Option<&str>,
    source: Option<&str>,
    tried: &str,
    need: Option<&str>,
) -> Option<String> {
    let mut subj = subject
        .trim_matches(|c: char| matches!(c, ' ' | '.' | ',' | ':' | ';' | '-'))
        .to_string();
    if subj.is_empty() {
        return None;
    }
    let mut chars = subj.chars();
    if let Some(first) = chars.next() {
        if first.is_ascii_lowercase() {
            subj = format!("{}{}", first.to_ascii_uppercase(), chars.as_str());
        }
    }
    match state {
        "verified" => {
            let (v, s) = (value?, source?);
            if v.is_empty() || s.is_empty() {
                return None;
            }
            Some(format!("{subj}: {v} ({s})."))
        }
        "misattributed" => {
            let s = source?;
            if s.is_empty() {
                return None;
            }
            if let Some(v) = value.filter(|x| !x.is_empty()) {
                Some(format!(
                    "{subj}: {v} - {s} is not a source I read, so this figure is not checked against a page"
                ))
            } else {
                Some(format!(
                    "{s} is not a source I read, so nothing here is credited to it and no figure here is checked against a page"
                ))
            }
        }
        "dated" => {
            let (v, l) = (value?, learned?);
            if v.is_empty() || l.is_empty() {
                return None;
            }
            Some(format!("{subj}: {v} ({l})."))
        }
        "quoted" => {
            let v = value?;
            if v.is_empty() {
                return None;
            }
            Some(format!("{subj}: {v} - {QUOTED_CLAUSE}"))
        }
        "absence-unchecked" => {
            let n = need.unwrap_or("a page from it, read this turn");
            Some(format!(
                "{subj}: not checked this turn - no page from it was read, so I will not say what it lacks; that needs {n}."
            ))
        }
        "unknown" => {
            let n = need.unwrap_or(LookupClass::L.need());
            Some(format!(
                "{subj}: I have not checked it{tried}, so I will not put a number to it; that needs {n}."
            ))
        }
        _ => None,
    }
}

pub fn split_sentences_with_seps(text: &str) -> Vec<(String, String)> {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return Vec::new();
    }
    let mut out = Vec::new();
    let chars: Vec<(usize, char)> = trimmed.char_indices().collect();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < chars.len() {
        let (byte_i, ch) = chars[i];
        if matches!(ch, '.' | '!' | '?')
            && i + 1 < chars.len()
            && chars[i + 1].1.is_whitespace()
        {
            let sent_end = byte_i + ch.len_utf8();
            let mut j = i + 1;
            while j < chars.len() && chars[j].1.is_whitespace() {
                j += 1;
            }
            let sep_end = chars.get(j).map(|&(b, _)| b).unwrap_or(trimmed.len());
            out.push((
                trimmed[start..sent_end].to_string(),
                trimmed[sent_end..sep_end].to_string(),
            ));
            start = sep_end;
            i = j;
            continue;
        }
        i += 1;
    }
    if start < trimmed.len() {
        out.push((trimmed[start..].to_string(), String::new()));
    }
    out
}

fn has_money_shape(s: &str) -> bool {
    let chars: Vec<char> = s.chars().collect();
    for i in 0..chars.len() {
        if matches!(chars[i], '₹' | '$' | '€' | '£') {
            if chars
                .get(i + 1)
                .map(|c| c.is_ascii_digit() || *c == ' ')
                .unwrap_or(false)
                && chars
                    .iter()
                    .skip(i + 1)
                    .take(2)
                    .any(|c| c.is_ascii_digit())
            {
                return true;
            }
        }
    }
    let low = s.to_ascii_lowercase();
    let toks: Vec<&str> = low
        .split(|c: char| !c.is_alphanumeric() && c != '.')
        .filter(|t| !t.is_empty())
        .collect();
    for w in toks.windows(2) {
        let a = w[0].trim_end_matches('.');
        let b = w[1];
        if a == "rs" && b.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false) {
            return true;
        }
        if w[0].chars().any(|c| c.is_ascii_digit())
            && matches!(b, "rupees" | "dollars" | "euros" | "pounds")
        {
            return true;
        }
    }
    false
}

fn has_live_cue(s: &str) -> bool {
    const LIVE: &[&str] = &[
        "price", "prices", "pricing", "rate", "rates", "cost", "costs", "fare", "fares", "charge",
        "charges", "fee", "fees", "market", "pump", "ticket", "quota", "limit", "limits", "tier",
        "plan", "subscription", "gold", "silver", "diesel", "petrol", "crude", "bitcoin", "sensex",
        "nifty", "usd", "inr", "eur", "version", "release", "build", "stock", "available",
        "availability", "slot", "slots", "roster", "schedule",
    ];
    let low = s.to_ascii_lowercase();
    low.split(|c: char| !c.is_alphanumeric())
        .any(|w| LIVE.contains(&w))
}

fn has_limit_shape(s: &str) -> bool {
    let low = s.to_ascii_lowercase();
    [
        "quota",
        "rate limit",
        "rate-limit",
        "requests per minute",
        "requests per day",
        "requests per month",
        "resets daily",
        "resets monthly",
        "resets weekly",
        "resets hourly",
        "tokens per minute",
        "tokens per second",
        "tokens per day",
        "per minute",
        "per day",
        "per month",
        "unlimited",
        "no daily cap",
        "no monthly cap",
        "free tier",
        "free plan",
        "paid plan",
    ]
    .iter()
    .any(|p| low.contains(p))
}

fn has_availability_shape(s: &str) -> bool {
    let low = s.to_ascii_lowercase();
    [
        "in stock",
        "out of stock",
        "sold out",
        "no slots",
        "slots left",
        "slots open",
        "slots available",
        "tickets left",
        "tickets available",
    ]
    .iter()
    .any(|p| low.contains(p))
}

fn is_attributed(s: &str) -> bool {
    let low = s.to_ascii_lowercase();
    if [
        "you told", "you said", "you mentioned", "you paid", "you spent", "you quoted",
        "you noted", "you wrote", "i said", "i told you", "i wrote", "your note", "per your",
        "last week", "last month", "last year", "in january", "in february", "in march",
        "in april", "in may", "in june", "in july", "in august", "in september", "in october",
        "in november", "in december", "since january", "from january",
    ]
    .iter()
    .any(|p| low.contains(p))
    {
        return true;
    }
    // ISO date YYYY-MM-DD
    let b = low.as_bytes();
    for i in 0..b.len().saturating_sub(9) {
        if b[i..i + 4].iter().all(|c| c.is_ascii_digit())
            && b[i + 4] == b'-'
            && b[i + 5..i + 7].iter().all(|c| c.is_ascii_digit())
            && b[i + 7] == b'-'
            && b[i + 8..i + 10].iter().all(|c| c.is_ascii_digit())
        {
            return true;
        }
    }
    false
}

fn is_hedge_only(s: &str) -> bool {
    let low = s.to_ascii_lowercase();
    let has_hedge = [
        "not checked",
        "unchecked",
        "unverified",
        "unable to verify",
        "could not verify",
        "couldn't verify",
        "cannot verify",
        "no way to check",
        "quoted from a search result",
    ]
    .iter()
    .any(|p| low.contains(p));
    has_hedge && !s.chars().any(|c| c.is_ascii_digit()) && s.split_whitespace().count() <= 24
}

fn drop_hedge(s: &str) -> String {
    let mut out = s.to_string();
    for pat in [
        " - treat that as unverified",
        " - treat them as unverified",
        " - treat it as unverified",
        ", treat that as unverified",
        ", not checked yet",
        ", not checked",
        " (not checked)",
        " (unverified)",
        " (unchecked)",
        " - quoted from a search result, not read off the page",
        ", quoted from a search result, not read off the page",
        " - unverified",
        " as unverified",
        "unverified",
        "not checked",
    ] {
        let low = out.to_ascii_lowercase();
        if let Some(pos) = low.find(pat) {
            out.replace_range(pos..pos + pat.len(), "");
        }
    }
    let cleaned = out.split_whitespace().collect::<Vec<_>>().join(" ");
    if cleaned.is_empty() {
        s.to_string()
    } else {
        cleaned
    }
}

fn extract_subject(sentence: &str) -> String {
    const STOP: &[&str] = &[
        "the", "a", "an", "is", "are", "was", "were", "has", "have", "had", "on", "in", "at",
        "of", "for", "to", "from", "with", "that", "this", "it", "now", "currently", "today",
        "rs", "inr", "usd", "per", "about", "around", "roughly", "costs",
    ];
    // What the figure is about is said before it.
    let lead = sentence
        .split(|c: char| c.is_ascii_digit() || "₹$€£".contains(c))
        .next()
        .unwrap_or("");
    let named = lead
        .split_whitespace()
        .any(|w| !STOP.contains(&w.trim_matches(|c: char| !c.is_alphanumeric()).to_ascii_lowercase().as_str()));
    let words: Vec<&str> = if named { lead } else { sentence }
        .split_whitespace()
        .map(|w| w.trim_matches(|c: char| !c.is_alphanumeric() && c != '-'))
        .filter(|w| {
            !w.is_empty()
                && w.chars().any(|c| c.is_ascii_alphabetic())
                && !STOP.contains(&w.to_ascii_lowercase().as_str())
        })
        .take(3)
        .collect();
    words.join(" ")
}

fn first_value_span(s: &str) -> Option<String> {
    crate::figures::figures(s).into_iter().next().map(|f| f.text)
}

fn digits_set(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for ch in text.chars() {
        if ch.is_ascii_digit() {
            cur.push(ch);
        } else if !cur.is_empty() {
            let trimmed = cur.trim_start_matches('0');
            out.push(if trimmed.is_empty() {
                "0".to_string()
            } else {
                trimmed.to_string()
            });
            cur.clear();
        }
    }
    if !cur.is_empty() {
        let trimmed = cur.trim_start_matches('0');
        out.push(if trimmed.is_empty() {
            "0".to_string()
        } else {
            trimmed.to_string()
        });
    }
    out
}

pub fn from_user(sentence: &str, user_text: &str) -> bool {
    if user_text.trim().is_empty() {
        return false;
    }
    let mine = crate::figures::figures(sentence);
    if mine.is_empty() {
        return false;
    }
    let his = crate::figures::figures(user_text);
    crate::figures::missing(&mine, &his).is_empty()
}

#[cfg(test)]
mod from_user_tests {
    use super::from_user;

    #[test]
    fn compares_user_figures_by_value() {
        assert!(from_user("total is 1299", "my budget is 1,299"));
        assert!(!from_user("budget is 15 million", "budget is 1.5 million"));
    }
}

/// True when the ask names a subject a stored answer cannot own.
pub fn live_ask(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    has_live_cue(&low)
        || ["weather", "score", "status", "in stock", "out of stock", "running now", "running today", "open now"]
            .iter()
            .any(|w| low.contains(w))
}

/// Whether a reply states a figure that only a fetch could back.
pub fn states_live_value(reply: &str) -> bool {
    split_sentences_with_seps(reply)
        .iter()
        .any(|(sentence, _)| matches_claim_shape(sentence))
}

fn matches_claim_shape(s: &str) -> bool {
    if has_money_shape(s) && has_live_cue(s) {
        return true;
    }
    if has_limit_shape(s) || has_availability_shape(s) {
        return true;
    }
    false
}

/// Layer 2 reply verification against what the turn actually fetched/searched.
/// - Fresh fetch (`fetched_ok = true`) beats any stored copy and drops stale
///   `"not checked"` / `"unverified"` markers (VISION V44).
/// - Search-only (`searched = true`, `fetched_ok = false`) marks live figures
///   with `"quoted from a search result, not read off the page"`.
/// - Neither fetched nor searched replaces unattributed live claims using a
///   dynamic subject-based marker composed from this turn's record (VISION V43).
pub fn back_claims(
    reply: &str,
    fetched_ok: bool,
    searched: bool,
    user_text: &str,
) -> String {
    if reply.trim().is_empty() {
        return reply.to_string();
    }
    let mut out = String::new();
    for (s, sep) in split_sentences_with_seps(reply) {
        if fetched_ok && is_hedge_only(&s) {
            continue;
        }
        let is_claim = matches_claim_shape(&s);
        if !is_claim {
            out.push_str(&s);
            out.push_str(&sep);
            continue;
        }
        if fetched_ok {
            out.push_str(&drop_hedge(&s));
            out.push_str(&sep);
            continue;
        }
        if is_attributed(&s) || from_user(&s, user_text) {
            out.push_str(&s);
            out.push_str(&sep);
            continue;
        }
        let subj = extract_subject(&s);
        if subj.is_empty() {
            out.push_str(&s);
            out.push_str(&sep);
            continue;
        }
        if searched {
            if let Some(val) = first_value_span(&s) {
                if let Some(line) = compose_state("quoted", &subj, Some(&val), None, None, "", None)
                {
                    out.push_str(&line);
                    out.push_str(&sep);
                    continue;
                }
            }
            out.push_str(s.trim_end_matches(['.', '!', '?']));
            out.push_str(", ");
            out.push_str(QUOTED_CLAUSE);
            out.push('.');
            out.push_str(&sep);
        } else {
            let tried = "";
            if let Some(line) = compose_state("unknown", &subj, None, None, None, tried, None) {
                out.push_str(&line);
                out.push_str(&sep);
            } else {
                out.push_str(&s);
                out.push_str(&sep);
            }
        }
    }
    out.trim().to_string()
}

/// True when `sentence` points back at a run/listing/search result.
/// Used to gate `unearned_counts` so ordinary sentences like
/// `"Saved 3 rows to summary.md."` are NOT falsely rewritten!
pub fn points_at_run(sentence: &str) -> bool {
    let low = sentence.to_ascii_lowercase();
    [
        "found ",
        "returned ",
        "checked ",
        "listed ",
        "fetched ",
        "searched ",
        "scraped ",
        "matched ",
        "this run",
        "the run",
        "the search",
        "the check",
        "passed ",
        "failed ",
    ]
    .iter()
    .any(|p| low.contains(p))
}

pub fn cites_refusals(sentence: &str) -> bool {
    let low = sentence.to_ascii_lowercase();
    [
        "blocked",
        "refused",
        "403",
        "404",
        "failed",
        "unreadable",
        "could not reach",
        "skipped",
    ]
    .iter()
    .any(|p| low.contains(p))
}
