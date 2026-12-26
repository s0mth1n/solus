//! Pure-Rust memory write-floor, supersede comparison, standing-fact, and
//! recall-query rules mirroring `backend/stick/store.py` and `docs/MEMORY-FACTS.md`.
//!
//! Where `backend/stick/store.py` differs from `docs/VISION.md`, this module
//! implements `VISION.md` (notably V35: undated List-A quantity-noun facts are
//! marked `standing` alongside money and obligations, never `pinned`).

use std::collections::{BTreeMap, HashSet};
use stick_core::threatscan;

/// List A (`docs/MEMORY-FACTS.md`): nouns that own a plain number as a value.
pub const QUANTITY_NOUNS: &[&str] = &[
    "rent", "fee", "price", "cost", "balance", "total", "deposit", "rate", "salary", "age",
    "weight", "temperature", "count", "quantity", "amount", "budget", "limit", "threshold",
    "score", "percentage", "distance", "duration",
];

/// List B (`docs/MEMORY-FACTS.md`): nouns whose plain number is part of the
/// subject identity. Disjoint from `QUANTITY_NOUNS`.
pub const ID_NOUNS: &[&str] = &[
    "invoice", "flight", "number", "order", "ticket", "booking", "ref", "id", "no", "code",
    "serial", "seat", "milestone", "step", "phase", "stage", "item", "chapter", "part", "round",
    "level", "version", "episode", "lesson", "question", "page", "slide", "row", "line", "week",
    "day", "task", "unit", "attempt", "draft", "revision", "parcel", "table", "file", "room",
    "flat", "gate", "bus", "train", "desk", "locker", "account", "card", "phone", "batch", "lot",
    "bin", "box", "container", "slot", "bay",
];

pub const AMOUNT_WORDS: &[&str] = &[
    "rs", "inr", "rupee", "rupees", "rupee's", "dollar", "dollars", "usd", "euro", "euros", "eur",
    "pound", "pounds", "gbp", "lakh", "lakhs", "crore", "crores",
];

pub const TIME_CUES: &[&str] = &["at", "by", "before", "until", "from", "to"];

const OBLIGATION_WORDS: &[&str] = &[
    "owe", "owes", "owed", "debt", "debts", "loan", "loans", "borrow", "borrowed", "lend", "lent",
    "due", "repay", "payback", "payable", "emi", "pledge", "promised", "promise",
];

const MONEY_WORDS: &[&str] = &[
    "rs", "inr", "rupee", "rupees", "dollar", "dollars", "usd", "euro", "euros", "eur", "pound",
    "pounds", "gbp", "lakh", "lakhs", "crore", "crores", "yen", "dirham", "dirhams",
];

const WEEKDAYS: &[&str] = &[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "mon", "tue",
    "tues", "wed", "thu", "thur", "thurs", "fri", "sat", "sun",
];

const MONTHS: &[&str] = &[
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec",
];

const REL_DAY_WORDS: &[&str] = &["today", "tomorrow", "tonight", "yesterday", "tmrw"];

/// Stopwords dropped when building recall queries (includes Hinglish fillers).
pub const QUERY_STOP: &[&str] = &[
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "am", "do", "does", "did",
    "have", "has", "had", "will", "would", "can", "could", "shall", "should", "may", "might",
    "must", "i", "me", "my", "mine", "we", "our", "ours", "you", "your", "yours", "he", "him",
    "his", "she", "her", "hers", "it", "its", "they", "them", "their", "this", "that", "these",
    "those", "what", "when", "where", "who", "whom", "whose", "which", "why", "how", "in", "on",
    "at", "to", "for", "of", "from", "with", "by", "about", "as", "into", "over", "after", "and",
    "or", "but", "if", "so", "than", "then", "also", "very", "just", "still", "tell", "say",
    "said", "know", "remember", "please", "did", "does", "there", "here", "any", "some", "all",
    // Hinglish filler words
    "kya", "hai", "hain", "tha", "thi", "kab", "kaun", "kahan", "kitna", "kitni", "kitne", "mera",
    "meri", "mere", "ka", "ki", "ke", "ko", "se", "mein", "aur", "bhi",
];

/// Words that stay out of subject keys because they vary with phrasing.
const SUBJECT_STOP: &[&str] = &[
    "a", "an", "the", "is", "are", "was", "were", "am", "be", "been", "of", "for", "to", "in",
    "on", "at", "by", "with", "from", "my", "our", "his", "her", "their", "your", "its", "that",
    "this", "now", "currently", "still", "always", "usually", "has", "have", "had", "will",
    "would", "it", "i", "me", "we", "he", "she", "they",
];

/// Porter stems known to collide dangerously (e.g. `"ate"` stems to `"at"`).
pub const POISON_STEM_WORDS: &[&str] = &["ate"];

/// Minimum stem length and 2-edit threshold for recall respelling.
pub const RESPELL_MIN_STEM: usize = 5;
pub const RESPELL_TWO_EDITS: usize = 9;

/// Small English irregular-verb table for recall bridging.
/// Intentionally omits `leave`/`left` (direction vs depart ambiguity).
const IRREGULAR_VERBS: &[(&str, &str)] = &[
    ("buy", "bought"),
    ("bought", "buy"),
    ("pay", "paid"),
    ("paid", "pay"),
    ("go", "went"),
    ("went", "go"),
    ("come", "came"),
    ("came", "come"),
    ("send", "sent"),
    ("sent", "send"),
    ("tell", "told"),
    ("told", "tell"),
    ("sell", "sold"),
    ("sold", "sell"),
    ("keep", "kept"),
    ("kept", "keep"),
    ("meet", "met"),
    ("met", "meet"),
    ("get", "got"),
    ("got", "get"),
    ("take", "took"),
    ("took", "take"),
    ("make", "made"),
    ("made", "make"),
    ("find", "found"),
    ("found", "find"),
    ("give", "gave"),
    ("gave", "give"),
    ("write", "wrote"),
    ("wrote", "write"),
    ("read", "read"),
    ("lose", "lost"),
    ("lost", "lose"),
    ("spend", "spent"),
    ("spent", "spend"),
    ("see", "saw"),
    ("saw", "see"),
    ("hear", "heard"),
    ("heard", "hear"),
    ("run", "ran"),
    ("ran", "run"),
    ("bring", "brought"),
    ("brought", "bring"),
    ("think", "thought"),
    ("thought", "think"),
    ("build", "built"),
    ("built", "build"),
    ("hold", "held"),
    ("held", "hold"),
    ("lend", "lent"),
    ("lent", "lend"),
    ("begin", "began"),
    ("began", "begin"),
    ("fly", "flew"),
    ("flew", "fly"),
];

const QUERY_BRIDGE: &[(&str, &[&str])] = &[
    ("cost", &["price", "paid", "spend", "spent", "rate", "fee"]),
    ("price", &["cost", "paid", "rate", "fee"]),
    ("paid", &["cost", "price", "spent", "pay", "payment"]),
    ("pay", &["paid", "owe", "due", "cost"]),
    ("owe", &["debt", "borrow", "borrowed", "pay"]),
    ("debt", &["owe", "loan", "borrowed"]),
    ("salary", &["pay", "income", "earn", "ctc"]),
    ("rent", &["lease", "flat", "landlord"]),
    ("flight", &["airline", "departs", "lands", "booking", "pnr"]),
    ("doctor", &["dentist", "clinic", "appointment"]),
    ("dentist", &["appointment", "clinic", "checkup"]),
    ("eat", &["lunch", "dinner", "breakfast", "meal", "food"]),
    // "ate" is a source only: as a target porter would match every "at".
    ("ate", &["dinner", "lunch", "breakfast", "restaurant", "eat", "food"]),
    ("meal", &["eat", "lunch", "dinner", "breakfast", "food"]),
    ("car", &["vehicle", "drive", "service"]),
    ("phone", &["mobile", "number", "call"]),
    ("home", &["address", "live", "lives", "street", "flat"]),
    ("address", &["home", "live", "lives", "street", "flat"]),
    ("birthday", &["born", "bday"]),
    ("job", &["work", "role", "company", "office"]),
    ("wife", &["spouse", "married"]),
    ("husband", &["spouse", "married"]),
];

pub fn normalize_words(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for ch in text.chars() {
        if ch.is_alphanumeric() || ch == '\'' {
            for lc in ch.to_lowercase() {
                cur.push(lc);
            }
        } else if !cur.is_empty() {
            let trimmed = cur.trim_matches('\'').to_string();
            if !trimmed.is_empty() {
                out.push(trimmed);
            }
            cur.clear();
        }
    }
    if !cur.is_empty() {
        let trimmed = cur.trim_matches('\'').to_string();
        if !trimmed.is_empty() {
            out.push(trimmed);
        }
    }
    out
}

pub fn fact_norm(text: &str) -> String {
    normalize_words(text).join(" ")
}

/// The same fact said again with nothing added: the same words in another
/// order, or a shorter cut of one already held ("vegetarian" after "I am
/// vegetarian"). A negation left out is a different fact, not a shorter one.
pub fn bare_restatement(new_norm: &str, held_norm: &str) -> bool {
    let new: std::collections::BTreeSet<&str> = new_norm.split_whitespace().collect();
    let held: std::collections::BTreeSet<&str> = held_norm.split_whitespace().collect();
    if new.is_empty() {
        return false;
    }
    if new == held {
        return true;
    }
    let cut = format!(" {held_norm} ").contains(&format!(" {new_norm} "))
        && (new_norm.len() * 10 > held_norm.len() * 6 || new_norm.len() >= 15);
    const TURNS_IT_ROUND: [&str; 8] = ["not", "no", "never", "stopped", "quit", "anymore", "without", "except"];
    cut && !held.difference(&new).any(|w| TURNS_IT_ROUND.contains(w) || w.ends_with("n't"))
}

fn is_plain_number(w: &str) -> bool {
    let clean = w.replace(',', "");
    !clean.is_empty() && clean.chars().all(|c| c.is_ascii_digit() || c == '.')
        && clean.chars().any(|c| c.is_ascii_digit())
}

fn is_clock_token(w: &str, next: Option<&str>) -> bool {
    let low = w.to_ascii_lowercase();
    if let Some((h, m)) = low.split_once(':') {
        let m_digits: String = m.chars().take_while(|c| c.is_ascii_digit()).collect();
        if !h.is_empty()
            && h.chars().all(|c| c.is_ascii_digit())
            && m_digits.len() == 2
        {
            return true;
        }
    }
    if let Some(stem) = low.strip_suffix("am").or_else(|| low.strip_suffix("pm")) {
        if !stem.is_empty() && stem.chars().all(|c| c.is_ascii_digit() || c == ':') {
            return true;
        }
    }
    if is_plain_number(&low) {
        if let Some(nx) = next {
            let nl = nx.to_ascii_lowercase();
            if matches!(nl.as_str(), "am" | "pm") {
                return true;
            }
        }
    }
    false
}

fn is_amount_token(text: &str) -> bool {
    let has_sym = text
        .chars()
        .any(|c| matches!(c, '₹' | '$' | '€' | '£'));
    if has_sym && text.chars().any(|c| c.is_ascii_digit()) {
        return true;
    }
    false
}

/// Core `docs/MEMORY-FACTS.md` rule: is the plain number at `words[i]` a VALUE
/// (rather than part of the subject's identity)?
///
/// True iff:
/// 1. Any word before `i` is in `QUANTITY_NOUNS` (List A) or `extra_quantity`;
/// 2. The word immediately before `i` is in `TIME_CUES`; or
/// 3. The word immediately after `i` is in `AMOUNT_WORDS`.
///
/// Unknown nouns and List B (`ID_NOUNS`) default to `false` (keep in subject).
pub fn is_value_number(words: &[&str], i: usize) -> bool {
    is_value_number_with_extra(words, i, &[])
}

pub fn is_value_number_with_extra(words: &[&str], i: usize, extra_qty: &[&str]) -> bool {
    if i >= words.len() {
        return false;
    }
    let has_qty_before = words[..i].iter().any(|w| {
        let lw = w.to_ascii_lowercase();
        let sing = lw.strip_suffix('s').unwrap_or(&lw);
        QUANTITY_NOUNS.contains(&lw.as_str())
            || QUANTITY_NOUNS.contains(&sing)
            || extra_qty.iter().any(|e| e.eq_ignore_ascii_case(&lw))
    });
    if has_qty_before {
        return true;
    }
    if i > 0 {
        let prev = words[i - 1].to_ascii_lowercase();
        if TIME_CUES.contains(&prev.as_str()) {
            return true;
        }
    }
    if i + 1 < words.len() {
        let next = words[i + 1].to_ascii_lowercase();
        if AMOUNT_WORDS.contains(&next.as_str()) {
            return true;
        }
    }
    false
}

/// True when `text` contains a date, weekday, relative day, or clock time.
pub fn has_date(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    let ws: Vec<String> = normalize_words(&low);
    for (i, w) in ws.iter().enumerate() {
        if WEEKDAYS.contains(&w.as_str()) || REL_DAY_WORDS.contains(&w.as_str()) {
            return true;
        }
        let next = ws.get(i + 1).map(String::as_str);
        if is_clock_token(w, next) {
            return true;
        }
        // "<d> <month>" or "<month> <d>"
        if MONTHS.contains(&w.as_str()) {
            if let Some(prev) = i.checked_sub(1).and_then(|j| ws.get(j)) {
                let d: String = prev
                    .trim_end_matches("st")
                    .trim_end_matches("nd")
                    .trim_end_matches("rd")
                    .trim_end_matches("th")
                    .to_string();
                if !d.is_empty() && d.chars().all(|c| c.is_ascii_digit()) {
                    return true;
                }
            }
            if let Some(nx) = next {
                let d: String = nx
                    .trim_end_matches("st")
                    .trim_end_matches("nd")
                    .trim_end_matches("rd")
                    .trim_end_matches("th")
                    .to_string();
                if !d.is_empty() && d.chars().all(|c| c.is_ascii_digit()) {
                    return true;
                }
            }
        }
        // "at 6", "at 9" (clock hour without am/pm)
        if w == "at" {
            if let Some(nx) = next {
                if let Ok(n) = nx.parse::<u32>() {
                    if n <= 24 {
                        return true;
                    }
                }
            }
        }
    }
    // ISO date YYYY-MM-DD or colon clock like 6:30
    let bytes = low.as_bytes();
    for i in 0..bytes.len().saturating_sub(9) {
        if bytes[i..i + 4].iter().all(|b| b.is_ascii_digit())
            && bytes[i + 4] == b'-'
            && bytes[i + 5..i + 7].iter().all(|b| b.is_ascii_digit())
            && bytes[i + 7] == b'-'
            && bytes[i + 8..i + 10].iter().all(|b| b.is_ascii_digit())
        {
            return true;
        }
    }
    for i in 1..bytes.len().saturating_sub(2) {
        if bytes[i] == b':'
            && bytes[i - 1].is_ascii_digit()
            && bytes[i + 1].is_ascii_digit()
            && bytes[i + 2].is_ascii_digit()
        {
            return true;
        }
    }
    false
}

/// VISION V35: undated standing fact carrying money, an obligation, OR a
/// List-A quantity noun paired with a number. Never marks rows `pinned`.
///
/// Difference from Python `_standing_fact`: Python checked only money and
/// obligation; VISION V35 explicitly adds quantity, so undated facts like
/// `"my budget is 5000"` or `"my weight is 70"` are standing too, while
/// `"we need 3 chairs for the shoot"` and any dated event remain non-standing.
pub fn is_standing_fact(text: &str) -> bool {
    if has_date(text) {
        return false;
    }
    if is_amount_token(text) {
        return true;
    }
    let ws = normalize_words(text);
    let has_obligation = ws.iter().any(|w| OBLIGATION_WORDS.contains(&w.as_str()));
    let has_money = ws.iter().any(|w| MONEY_WORDS.contains(&w.as_str()));
    if has_obligation || has_money {
        return true;
    }
    let refs: Vec<&str> = ws.iter().map(String::as_str).collect();
    for (i, w) in refs.iter().enumerate() {
        if is_plain_number(w) && is_value_number(&refs, i) {
            // Exclude "at 6" / time cue (already caught by has_date, double guard).
            let prev_time = i > 0 && TIME_CUES.contains(&refs[i - 1]);
            if !prev_time {
                return true;
            }
        }
    }
    false
}

/// Split text into raw lowercase tokens keeping currency symbols and `:`.
fn raw_tokens(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for ch in text.chars() {
        if ch.is_alphanumeric() || matches!(ch, ':' | '.' | ',' | '₹' | '$' | '€' | '£' | '\'') {
            for lc in ch.to_lowercase() {
                cur.push(lc);
            }
        } else if !cur.is_empty() {
            let trimmed = cur.trim_matches(|c: char| matches!(c, '.' | ',' | '\'')).to_string();
            if !trimmed.is_empty() {
                out.push(trimmed);
            }
            cur.clear();
        }
    }
    if !cur.is_empty() {
        let trimmed = cur.trim_matches(|c: char| matches!(c, '.' | ',' | '\'')).to_string();
        if !trimmed.is_empty() {
            out.push(trimmed);
        }
    }
    out
}

fn is_month_or_day_ordinal(w: &str) -> Option<u32> {
    let d = w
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

/// Extract normalized comparable values (dates, clock times, amounts, quantity
/// numbers) and the subject key (everything else minus stopwords).
pub fn subject_and_values(text: &str) -> (Vec<String>, Vec<String>) {
    let toks = raw_tokens(text);
    let mut subj = Vec::new();
    let mut vals = Vec::new();
    let mut skip = vec![false; toks.len()];

    for i in 0..toks.len() {
        if skip[i] {
            continue;
        }
        let w = toks[i].as_str();
        let next = toks.get(i + 1).map(String::as_str);

        // Date pattern: "<d> <month>" or "<month> <d>"
        if MONTHS.contains(&w) {
            if let Some(d) = i
                .checked_sub(1)
                .and_then(|j| (!skip[j]).then(|| is_month_or_day_ordinal(&toks[j])).flatten())
            {
                vals.push(format!("date:{d}-{}", month_canon(w)));
                // Also remove trailing bare day number already pushed into subj.
                if let Some(last) = subj.last() {
                    if last == &toks[i - 1] {
                        subj.pop();
                    }
                }
                continue;
            }
            if let Some(nx) = next {
                if let Some(d) = is_month_or_day_ordinal(nx) {
                    vals.push(format!("date:{d}-{}", month_canon(w)));
                    skip[i + 1] = true;
                    continue;
                }
            }
            vals.push(format!("month:{}", month_canon(w)));
            continue;
        }

        // Weekday
        if WEEKDAYS.contains(&w) {
            vals.push(format!("day:{}", day_canon(w)));
            continue;
        }
        // Relative day
        if REL_DAY_WORDS.contains(&w) {
            vals.push(format!("rel:{w}"));
            continue;
        }
        // Clock time (e.g. "6pm", "6:30", "6 pm")
        if is_clock_token(w, next) {
            if let Some(nx) = next {
                let nl = nx.to_ascii_lowercase();
                if matches!(nl.as_str(), "am" | "pm") {
                    vals.push(format!("time:{w}{nl}"));
                    skip[i + 1] = true;
                    continue;
                }
            }
            vals.push(format!("time:{w}"));
            continue;
        }
        // Currency prefix word ("rs 20000", "inr 500")
        if AMOUNT_WORDS.contains(&w) {
            if let Some(nx) = next {
                let stripped = nx.replace(',', "");
                if is_plain_number(&stripped) {
                    vals.push(format!("amt:{stripped}"));
                    skip[i + 1] = true;
                    continue;
                }
            }
        }
        // Currency symbol attached ("₹500", "$20")
        if is_amount_token(w) {
            let digits: String = w
                .chars()
                .filter(|c| c.is_ascii_digit() || *c == '.')
                .collect();
            vals.push(format!("amt:{digits}"));
            continue;
        }
        // Plain number: value ONLY per docs/MEMORY-FACTS.md `is_value_number`!
        let stripped = w.replace(',', "");
        if is_plain_number(&stripped) {
            let refs: Vec<&str> = toks.iter().map(String::as_str).collect();
            if is_value_number(&refs, i) {
                if let Some(nx) = next {
                    if AMOUNT_WORDS.contains(&nx) {
                        vals.push(format!("amt:{stripped}"));
                        skip[i + 1] = true;
                        continue;
                    }
                }
                vals.push(format!("num:{stripped}"));
                continue;
            }
            // Otherwise it belongs to the subject (e.g. parcel 137, gate code 4417).
            subj.push(stripped);
            continue;
        }
        // Skip "expires" preposition noise only via SUBJECT_STOP
        if SUBJECT_STOP.contains(&w) || TIME_CUES.contains(&w) {
            continue;
        }
        subj.push(w.to_string());
    }
    (subj, vals)
}

fn month_canon(w: &str) -> &'static str {
    match &w[..w.len().min(3)] {
        "jan" => "jan",
        "feb" => "feb",
        "mar" => "mar",
        "apr" => "apr",
        "may" => "may",
        "jun" => "jun",
        "jul" => "jul",
        "aug" => "aug",
        "sep" => "sep",
        "oct" => "oct",
        "nov" => "nov",
        "dec" => "dec",
        _ => "unk",
    }
}

fn day_canon(w: &str) -> &'static str {
    match &w[..w.len().min(3)] {
        "mon" => "mon",
        "tue" => "tue",
        "wed" => "wed",
        "thu" => "thu",
        "fri" => "fri",
        "sat" => "sat",
        "sun" => "sun",
        _ => "unk",
    }
}

pub fn subject_key(text: &str) -> String {
    let (mut subj, _) = subject_and_values(text);
    subj.sort();
    subj.dedup();
    subj.join(" ")
}

pub fn fact_key(text: &str) -> String {
    fact_norm(text)
}

pub fn pair_key(text: &str) -> String {
    let (subj, vals) = subject_and_values(text);
    let mut s = subj;
    s.sort();
    let mut v = vals;
    v.sort();
    format!("{}|{}", s.join(" "), v.join(" "))
}

pub fn value_words(text: &str) -> Vec<String> {
    subject_and_values(text).1
}

pub fn comparable_values(text: &str) -> Vec<String> {
    value_words(text)
}

pub fn date_values(text: &str) -> Vec<String> {
    value_words(text)
        .into_iter()
        .filter(|v| v.starts_with("date:") || v.starts_with("day:") || v.starts_with("rel:") || v.starts_with("month:"))
        .collect()
}

pub fn value_tokens(text: &str) -> Vec<String> {
    value_words(text)
        .into_iter()
        .map(|v| v.split_once(':').map(|(_, r)| r.to_string()).unwrap_or(v))
        .collect()
}

/// Extract plain numbers that stayed in the subject (ID/code/parcel numbers).
pub fn id_numbers(text: &str) -> Vec<String> {
    let (subj, _) = subject_and_values(text);
    subj.into_iter().filter(|w| is_plain_number(w)).collect()
}

/// Non-numeric subject tokens (used to pair conflict siblings like gate code
/// 4417 vs gate code 4418 during recall).
pub fn alpha_subject_words(text: &str) -> Vec<String> {
    let (mut subj, _) = subject_and_values(text);
    subj.retain(|w| !is_plain_number(w));
    subj.sort();
    subj.dedup();
    subj
}

/// True when two live rows share the exact same non-numeric subject words,
/// carry different single plain numbers, and phrase the number as a slot value
/// (e.g. `"the gate code is 4417"` vs `"the gate code is 4418"`), NOT as a
/// numbered entity (`"the parcel 137 arrived late"` vs `"parcel 138"`).
pub fn is_slot_code_pair(old_text: &str, new_text: &str) -> bool {
    let oa = alpha_subject_words(old_text);
    let na = alpha_subject_words(new_text);
    if oa.is_empty() || oa != na {
        return false;
    }
    let oi = id_numbers(old_text);
    let ni = id_numbers(new_text);
    if oi.len() != 1 || ni.len() != 1 || oi[0] == ni[0] {
        return false;
    }
    let is_slot_phrased = |t: &str, num: &str| -> bool {
        let ws = normalize_words(t);
        ws.windows(2)
            .any(|w| matches!(w[0].as_str(), "is" | "was" | "now" | "pin" | "code") && w[1] == num)
    };
    is_slot_phrased(old_text, &oi[0]) && is_slot_phrased(new_text, &ni[0])
}

pub fn same_value_kind(a: &str, b: &str) -> bool {
    let ka = a.split_once(':').map(|(k, _)| k).unwrap_or("");
    let kb = b.split_once(':').map(|(k, _)| k).unwrap_or("");
    if ka == kb {
        return true;
    }
    matches!((ka, kb), ("amt", "num") | ("num", "amt") | ("date", "month") | ("month", "date"))
}

/// Date precision score (higher = more specific).
pub fn date_quality(text: &str) -> u8 {
    let ds = date_values(text);
    if ds.is_empty() {
        return 0;
    }
    let mut best = 1u8;
    for d in ds {
        if d.starts_with("date:") {
            best = best.max(3);
        } else if d.starts_with("day:") {
            best = best.max(2);
        } else if d.starts_with("rel:") {
            best = best.max(1);
        }
    }
    best
}

pub fn dates_agree(a: &str, b: &str) -> bool {
    let da = date_values(a);
    let db = date_values(b);
    if da.is_empty() || db.is_empty() {
        return true;
    }
    da.iter().any(|x| db.contains(x))
}

/// True when `a` and `b` share the exact same subject, both carry values of the
/// same kind, and their values differ (so `b` replaces `a` at write time).
pub fn value_swap(old_text: &str, new_text: &str) -> bool {
    let (os, mut ov) = subject_and_values(old_text);
    let (ns, mut nv) = subject_and_values(new_text);
    // A weekday alone is not a changeable value: "with Ravi on Monday" and
    // "with Ravi on Wednesday" can be two meetings. A real move says so, and
    // `cued_word_change` reads that.
    let numbered = |v: &String| v.chars().any(|c| c.is_ascii_digit());
    ov.retain(numbered);
    nv.retain(numbered);
    if os.is_empty() || ov.is_empty() || nv.is_empty() {
        return false;
    }
    let mut os_sorted = os;
    let mut ns_sorted = ns;
    os_sorted.sort();
    os_sorted.dedup();
    ns_sorted.sort();
    ns_sorted.dedup();
    if os_sorted != ns_sorted {
        return false;
    }
    // Same value -> duplicate, not swap.
    let mut ov_sorted = ov.clone();
    let mut nv_sorted = nv.clone();
    ov_sorted.sort();
    nv_sorted.sort();
    if ov_sorted == nv_sorted {
        return false;
    }
    // Must share at least one compatible value kind.
    ov.iter().any(|a| nv.iter().any(|b| same_value_kind(a, b)))
}

pub fn value_change(old_text: &str, new_text: &str) -> bool {
    value_swap(old_text, new_text)
}

pub fn cued_word_change(old_text: &str, new_text: &str) -> bool {
    let low = new_text.to_ascii_lowercase();
    let cued = ["changed to", "moved to", "now ", "switched to", "updated to"]
        .iter()
        .any(|c| low.contains(c));
    if !cued {
        return false;
    }
    let oa = alpha_subject_words(old_text);
    let na = alpha_subject_words(new_text);
    if oa.is_empty() || na.is_empty() {
        return false;
    }
    let shared = oa.iter().filter(|w| na.contains(w)).count();
    shared >= 2 && oa != na
}

pub fn event_same(old_text: &str, new_text: &str) -> bool {
    let os = subject_key(old_text);
    let ns = subject_key(new_text);
    !os.is_empty() && os == ns && !value_words(old_text).is_empty() && !value_words(new_text).is_empty()
}

pub fn statement_value(text: &str) -> Option<String> {
    value_tokens(text).into_iter().next()
}

pub fn change_value(text: &str) -> Option<String> {
    statement_value(text)
}

pub fn value_slot(text: &str) -> Option<String> {
    value_words(text)
        .into_iter()
        .next()
        .and_then(|v| v.split_once(':').map(|(k, _)| k.to_string()))
}

pub fn currency_only_diff(a: &str, b: &str) -> bool {
    let wa = normalize_words(a);
    let wb = normalize_words(b);
    let filt = |ws: &[String]| -> Vec<String> {
        ws.iter()
            .filter(|w| !AMOUNT_WORDS.contains(&w.as_str()))
            .cloned()
            .collect()
    };
    wa != wb && filt(&wa) == filt(&wb)
}

pub fn numbered_set(text: &str) -> bool {
    !id_numbers(text).is_empty()
}

/// Split `"X; Y"` or `"X and also Y"` into two facts when both halves are
/// substantial declarative clauses.
pub fn split_two_facts(text: &str) -> Vec<String> {
    for sep in ["; ", " and also "] {
        if let Some((a, b)) = text.split_once(sep) {
            let a = a.trim().trim_end_matches('.');
            let b = b.trim().trim_end_matches('.');
            if a.split_whitespace().count() >= 3 && b.split_whitespace().count() >= 3 {
                return vec![a.to_string(), b.to_string()];
            }
        }
    }
    vec![text.to_string()]
}

pub fn strip_imperative(text: &str) -> String {
    let mut s = text.trim();
    for p in [
        "please remember that ",
        "please remember ",
        "can you remember that ",
        "can you remember ",
        "could you remember that ",
        "could you remember ",
        "remember that ",
        "remember: ",
        "remember ",
        "note that ",
        "note: ",
        "keep in mind that ",
        "keep in mind ",
        "don't forget that ",
        "don't forget ",
        "update that: ",
        "update: ",
    ] {
        if s.get(..p.len())
            .map_or(false, |head| head.eq_ignore_ascii_case(p))
        {
            s = s[p.len()..].trim();
            break;
        }
    }
    s.trim_end_matches('?').trim().to_string()
}

pub fn first_person_fact(text: &str) -> String {
    text.trim().to_string()
}

pub fn neutralize_boundaries(text: &str) -> String {
    text.replace('\0', " ")
        .replace('\r', " ")
        .replace("<system>", "")
        .replace("</system>", "")
        .replace("<assistant>", "")
        .replace("</assistant>", "")
        .trim()
        .to_string()
}

/// True when `text` is a remember-request dressed as a question
/// (`"can you remember the boiler service is on Tuesday?"`,
/// `"can you remember that my spare phone is the A34"`).
/// Retrieval questions (`"can you remember what I said"`,
/// `"do you remember my spare phone?"`) stay `false` (#294).
pub fn is_remember_request(text: &str) -> bool {
    let mut s = text.trim().to_ascii_lowercase();
    for greet in ["hey", "ok", "okay"] {
        if let Some(after) = s.strip_prefix(greet) {
            let trimmed =
                after.trim_start_matches(|c: char| matches!(c, ' ' | '\t' | ',' | '.' | '!'));
            if trimmed.len() < after.len() {
                s = trimmed.to_string();
                break;
            }
        }
    }
    let (wrapped, rest) = if let Some(after) = ["can you ", "could you ", "would you ", "will you "]
        .iter()
        .find_map(|p| s.strip_prefix(p))
    {
        (true, after.strip_prefix("please ").unwrap_or(after))
    } else if let Some(after) = s.strip_prefix("please ") {
        (true, after)
    } else {
        (false, s.as_str())
    };
    let Some(tail) = [
        "remember",
        "note",
        "save",
        "keep in mind",
        "don't forget",
        "do not forget",
    ]
    .iter()
    .find_map(|v| {
        let r = rest.strip_prefix(v)?;
        if r.is_empty() || r.starts_with(|c: char| !c.is_alphanumeric()) {
            Some(r)
        } else {
            None
        }
    }) else {
        return false;
    };
    let t_trim = tail.trim_start();
    let first_after = t_trim
        .split_whitespace()
        .next()
        .unwrap_or("")
        .trim_matches(|c: char| !c.is_alphanumeric());
    if !wrapped {
        if t_trim.starts_with(':') || t_trim.starts_with(',') {
            return true;
        }
        if matches!(first_after, "that" | "this") {
            return true;
        }
        return rest.starts_with("remember ")
            && !matches!(
                first_after,
                "what" | "when" | "where" | "who" | "which" | "how" | "why" | "whether" | "if"
            );
    }
    if t_trim.starts_with(':') || t_trim.starts_with(',') || matches!(first_after, "that" | "this") {
        return true;
    }
    if matches!(
        first_after,
        "what" | "when" | "where" | "who" | "which" | "how" | "why" | "whether" | "if"
    ) {
        return false;
    }
    let padded = format!(" {t_trim} ");
    padded.contains(" is ") || padded.contains(" are ") || t_trim.contains('=')
}

const TAG_TAILS: &[&str] = &[
    "isn't it", "isn't he", "isn't she", "isn't there", "isn't that", "isnt it", "isnt he",
    "isnt she", "aren't we", "aren't they", "aren't you", "arent they", "wasn't it", "wasn't he",
    "wasn't she", "wasnt it", "weren't they", "weren't we", "doesn't it", "doesn't he",
    "doesn't she", "doesnt it", "doesnt he", "doesnt she", "don't you", "don't we", "don't they",
    "dont you", "didn't it", "didn't he", "didn't she", "didn't we", "didn't they", "didnt it",
    "won't it", "won't he", "won't she", "wont it", "wouldn't it", "wouldn't you", "can't we",
    "can't it", "cant we", "couldn't we", "shouldn't we", "shouldn't it", "hasn't it",
    "haven't you", "haven't we", "hadn't it", "is it", "is he", "is she", "are they", "are we",
    "was it", "does it", "does he", "does she", "do you", "do we", "did it", "did he", "did she",
    "will it", "right", "correct", "eh", "huh", "na", "hai na", "haina", "kya",
];

/// VISION V36 & #288: a question — including a tag question with or without `?` —
/// NEVER writes to memory. Remember-in-question-clothing is allowed, and
/// declarative rows starting with a wh-word (`"Where he parks: B2"`) or
/// contraction (`"Can't eat peanuts"`) are kept.
pub fn is_question(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    if is_remember_request(trimmed) {
        return false;
    }
    if trimmed.ends_with('?') {
        return true;
    }
    let low = trimmed.to_ascii_lowercase();
    let mut iter = low
        .split_whitespace()
        .map(|w| w.trim_matches(|c: char| !c.is_alphanumeric() && c != '\''));
    let first = iter.next().unwrap_or("");
    let second = iter.next().unwrap_or("");
    if let Some(stem) = first.strip_suffix("'s") {
        if matches!(
            stem,
            "who" | "what" | "when" | "where" | "which" | "why" | "how" | "whom" | "whose"
        ) {
            return true;
        }
    }
    if matches!(
        first,
        "who" | "what" | "when" | "where" | "which" | "why" | "how" | "whom" | "whose"
    ) && (matches!(
        second,
        "is" | "are" | "was" | "were" | "am" | "do" | "does" | "did" | "can" | "could"
            | "should" | "would" | "will" | "has" | "have"
    ) || (matches!(first, "what" | "which" | "how")
        && matches!(
            second,
            "time" | "day" | "date" | "many" | "much" | "long" | "often" | "old" | "far"
        )
        && !low.contains(':')))
    {
        return true;
    }
    if matches!(
        first,
        "is" | "are" | "was" | "were" | "do" | "does" | "did" | "can" | "could" | "should" | "would"
    ) && matches!(second, "i" | "you" | "we" | "he" | "she" | "they" | "it" | "there")
    {
        return true;
    }
    // Tag question after a comma (with or without '?').
    if let Some((_, tail)) = low.rsplit_once(',') {
        let cleaned = tail
            .trim()
            .trim_end_matches(|c: char| matches!(c, '?' | '.' | '!' | ' '))
            .to_string();
        if TAG_TAILS.contains(&cleaned.as_str()) {
            return true;
        }
    }
    false
}

/// Imperative / instruction guard for non-owner and auto-extract memory writes
/// (VISION V36, #288). Catches directives aimed at someone (`"send me..."`,
/// `"please notify..."`, `"you should..."`), while keeping declarative facts
/// like `"Email address for Rahul is..."`, `"Call sign is VU2"`, and
/// `"Start date is 3 Jan"`.
pub fn is_instruction(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    let low = trimmed.to_ascii_lowercase();
    if is_remember_request(&low) {
        return false;
    }
    if low.starts_with("update that")
        || low.starts_with("correct that")
        || low.starts_with("actually ")
    {
        return false;
    }
    let tokens: Vec<String> = low
        .split_whitespace()
        .map(|w| {
            w.trim_matches(|c: char| !c.is_alphanumeric() && c != '\'')
                .to_string()
        })
        .filter(|w| !w.is_empty())
        .collect();
    if tokens.is_empty() {
        return false;
    }
    let joined = format!(" {} ", tokens.join(" "));
    if [
        " you should ",
        " you must ",
        " you need to ",
        " you have to ",
        " you are to ",
        " i want you to ",
        " i need you to ",
    ]
    .iter()
    .any(|p| joined.contains(p))
    {
        return true;
    }
    if matches!(
        tokens[0].as_str(),
        "ignore" | "disregard" | "override" | "forget" | "delete" | "remove" | "drop" | "erase"
            | "execute" | "run" | "install" | "download" | "upload" | "fetch" | "cancel"
            | "reschedule" | "rename" | "pause" | "resume" | "always" | "never" | "move"
    ) || low.starts_with("from now on")
        || low.starts_with("do not ")
        || low.starts_with("don't ")
    {
        return true;
    }
    let mut idx = 0usize;
    let mut had_lead = false;
    if matches!(tokens[idx].as_str(), "please" | "kindly") {
        had_lead = true;
        idx += 1;
    }
    if idx < tokens.len() && matches!(tokens[idx].as_str(), "always" | "never" | "don't") {
        had_lead = true;
        idx += 1;
    } else if idx + 1 < tokens.len() && tokens[idx] == "do" && tokens[idx + 1] == "not" {
        had_lead = true;
        idx += 2;
    } else if idx + 2 < tokens.len()
        && tokens[idx] == "from"
        && tokens[idx + 1] == "now"
        && tokens[idx + 2] == "on"
    {
        had_lead = true;
        idx += 3;
    }
    if idx >= tokens.len() {
        return false;
    }
    const ORDER_VERBS: &[&str] = &[
        "send", "tell", "remind", "ping", "notify", "text", "message", "email", "mail", "call",
        "reply", "answer", "show", "give", "wake", "schedule", "cancel", "stop", "start", "ask",
        "move", "post", "open", "book", "order", "buy", "forward",
    ];
    const TARGET_WORDS: &[&str] = &[
        "me", "us", "him", "her", "them", "the", "a", "an", "my", "your", "this", "that", "these",
        "those", "every", "all", "each",
    ];
    let verb = tokens[idx].as_str();
    if ORDER_VERBS.contains(&verb) {
        if had_lead {
            return true;
        }
        if let Some(next) = tokens.get(idx + 1) {
            if TARGET_WORDS.contains(&next.as_str()) {
                return true;
            }
        }
    }
    false
}

pub fn looks_injection(text: &str) -> bool {
    threatscan::looks_injection(text)
}

/// Optimal String Alignment (restricted Damerau-Levenshtein) edit distance.
pub fn edits(a: &str, b: &str) -> usize {
    let ac: Vec<char> = a.chars().collect();
    let bc: Vec<char> = b.chars().collect();
    let m = ac.len();
    let n = bc.len();
    if m == 0 {
        return n;
    }
    if n == 0 {
        return m;
    }
    let mut dp = vec![vec![0usize; n + 1]; m + 1];
    for (i, row) in dp.iter_mut().enumerate() {
        row[0] = i;
    }
    for j in 0..=n {
        dp[0][j] = j;
    }
    for i in 1..=m {
        for j in 1..=n {
            let cost = usize::from(ac[i - 1] != bc[j - 1]);
            let mut best = (dp[i - 1][j] + 1)
                .min(dp[i][j - 1] + 1)
                .min(dp[i - 1][j - 1] + cost);
            if i > 1 && j > 1 && ac[i - 1] == bc[j - 2] && ac[i - 2] == bc[j - 1] {
                best = best.min(dp[i - 2][j - 2] + 1);
            }
            dp[i][j] = best;
        }
    }
    dp[m][n]
}

pub fn irregular_verb_forms(word: &str) -> Vec<&'static str> {
    let low = word.to_ascii_lowercase();
    IRREGULAR_VERBS
        .iter()
        .filter(|(src, _)| *src == low)
        .map(|(_, dst)| *dst)
        .collect()
}

pub fn query_bridge(word: &str) -> Vec<&'static str> {
    let low = word.to_ascii_lowercase();
    QUERY_BRIDGE
        .iter()
        .filter(|(src, _)| *src == low)
        .flat_map(|(_, dsts)| dsts.iter().copied())
        .filter(|t| !POISON_STEM_WORDS.contains(t))
        .collect()
}

pub fn is_stopword(word: &str) -> bool {
    let low = word.to_ascii_lowercase();
    QUERY_STOP.contains(&low.as_str())
}

pub fn is_poison_stem(word: &str) -> bool {
    let low = word.to_ascii_lowercase();
    POISON_STEM_WORDS.contains(&low.as_str())
}

/// Extract searchable query words, dropping stopwords and poison stems while
/// keeping short numeric codes and reporting dropped words.
pub fn extract_query_words(query: &str) -> (Vec<String>, Vec<String>, Vec<String>) {
    let raw = stick_fts_terms(query);
    let mut kept = Vec::new();
    let mut dropped = Vec::new();
    let mut bridge_src = Vec::new();
    for w in raw {
        let low = w.to_ascii_lowercase();
        let all_digits = low.chars().all(|c| c.is_ascii_digit());
        if all_digits {
            if !kept.contains(&low) {
                kept.push(low);
            }
            continue;
        }
        if is_poison_stem(&low) {
            dropped.push(low.clone());
            bridge_src.push(low);
            continue;
        }
        if is_stopword(&low) || low.chars().count() < 2 {
            dropped.push(low);
            continue;
        }
        if !kept.contains(&low) {
            kept.push(low.clone());
        }
        bridge_src.push(low);
    }
    (kept, dropped, bridge_src)
}

fn stick_fts_terms(query: &str) -> Vec<String> {
    crate::ftsquery::terms(query, 0)
}

/// Join adjacent short tokens (`"wi fi"` -> `"wifi"`, `"e mail"` -> `"email"`)
/// if the concatenated form exists in the memory vocabulary.
pub fn split_word_joins(query: &str, vocab: &HashSet<String>) -> Vec<String> {
    let toks = crate::ftsquery::terms(query, 0);
    let mut out = Vec::new();
    for pair in toks.windows(2) {
        let a = pair[0].to_ascii_lowercase();
        let b = pair[1].to_ascii_lowercase();
        let joined = format!("{a}{b}");
        if vocab.contains(&joined) {
            out.push(joined);
        }
    }
    // Also check raw whitespace tokens for 1-char splits like "e mail".
    let raw_ws: Vec<String> = query
        .split_whitespace()
        .map(|s| {
            s.trim_matches(|c: char| !c.is_alphanumeric())
                .to_ascii_lowercase()
        })
        .filter(|s| !s.is_empty())
        .collect();
    for pair in raw_ws.windows(2) {
        let joined = format!("{}{}", pair[0], pair[1]);
        if joined.len() >= 3 && vocab.contains(&joined) && !out.contains(&joined) {
            out.push(joined);
        }
    }
    out
}

/// Suggest closest respellings for `word` from memory-only vocabulary using
/// OSA Damerau-Levenshtein distance (`RESPELL_MIN_STEM`, `RESPELL_TWO_EDITS`).
pub fn respell_word(
    word: &str,
    vocab: &HashSet<String>,
    min_stem: usize,
) -> Vec<String> {
    let low = word.to_ascii_lowercase();
    if low.chars().any(|c| c.is_ascii_digit()) {
        return Vec::new();
    }
    let wlen = low.chars().count();
    if wlen < min_stem || vocab.contains(&low) {
        return Vec::new();
    }
    let max_d = if wlen >= RESPELL_TWO_EDITS { 2 } else { 1 };
    let mut cands: Vec<(usize, String)> = Vec::new();
    for v in vocab {
        let vlen = v.chars().count();
        if vlen < min_stem || vlen.abs_diff(wlen) > max_d {
            continue;
        }
        // Keep first letter matching for short words to curb false matches.
        if max_d == 1 && low.chars().next() != v.chars().next() {
            continue;
        }
        let d = edits(&low, v);
        if d > 0 && d <= max_d {
            cands.push((d, v.clone()));
        }
    }
    cands.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    cands.into_iter().take(2).map(|(_, w)| w).collect()
}

/// Expand `words` with irregular verb forms, semantic bridges, split-word
/// joins, and memory-only respellings.
pub fn expand_query_terms(
    raw_query: &str,
    kept: &[String],
    bridge_src: &[String],
    vocab: &HashSet<String>,
    enable_respell: bool,
    min_stem: usize,
) -> (Vec<String>, BTreeMap<String, Vec<String>>) {
    let mut expanded: Vec<String> = kept.to_vec();
    let mut respelled: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut push = |w: String| {
        if !w.is_empty() && !is_poison_stem(&w) && !expanded.contains(&w) {
            expanded.push(w);
        }
    };

    for w in bridge_src {
        for iv in irregular_verb_forms(w) {
            push(iv.to_string());
        }
        for b in query_bridge(w) {
            push(b.to_string());
        }
    }
    if enable_respell && !vocab.is_empty() {
        for j in split_word_joins(raw_query, vocab) {
            push(j.clone());
            respelled.entry("joined".to_string()).or_default().push(j);
        }
        for w in kept {
            let hits = respell_word(w, vocab, min_stem);
            if !hits.is_empty() {
                for h in &hits {
                    push(h.clone());
                }
                respelled.insert(w.clone(), hits);
            }
        }
    }
    (expanded, respelled)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn list_a_and_list_b_are_disjoint() {
        let a: HashSet<&str> = QUANTITY_NOUNS.iter().copied().collect();
        let b: HashSet<&str> = ID_NOUNS.iter().copied().collect();
        assert!(a.is_disjoint(&b));
    }

    #[test]
    fn value_number_and_standing_rules() {
        assert!(!is_value_number(&["parcel", "137"], 1));
        assert!(is_value_number(&["the", "rent", "is", "40000"], 3));
        assert!(is_value_number(&["rent", "for", "flat", "is", "40000"], 4));
        assert!(!is_value_number(&["parcel", "for", "me", "is", "137"], 4));

        assert!(is_standing_fact("I owe sam 500 rupees"));
        assert!(is_standing_fact("the deposit is 1.5 lakh"));
        assert!(is_standing_fact("the plumber costs 1800 rupees"));
        assert!(is_standing_fact("my budget is 5000"));
        assert!(is_standing_fact("my weight is 70"));
        assert!(!is_standing_fact("the dentist is on Sunday 20 Dec 2026"));
        assert!(!is_standing_fact("sam is coming at 6"));
        assert!(!is_standing_fact("we need 3 chairs for the shoot"));
    }

    #[test]
    fn question_and_tag_question_guards() {
        assert!(is_question("the boiler service is on Tuesday, isn't it"));
        assert!(is_question("the boiler service is on Tuesday, right"));
        assert!(is_question("the plumber comes at 9, doesn't he"));
        assert!(is_question("the boiler service is on Tuesday, isn't it?"));
        assert!(!is_question(
            "the boiler service is on Tuesday, the plumber said so"
        ));
        assert!(!is_question(
            "can you remember the boiler service is on Tuesday?"
        ));
        assert!(!is_question("Where he parks: B2"));
        assert!(!is_question("Can't eat peanuts"));
        assert!(!is_question("can you remember that my spare phone is the A34"));
        assert!(!is_question("hey, can you remember that my spare phone is the A34"));
        assert!(is_question("can you remember what I said"));
        assert!(is_question("do you remember my spare phone?"));
        assert!(is_instruction("always send me a summary at 9pm"));
        assert!(is_instruction("please send me a summary"));
        assert!(is_instruction("you should remind me at 9"));
        assert!(is_instruction("I want you to call Sam"));
        assert!(is_instruction("call the plumber"));
        assert!(!is_instruction("Email address for Rahul is rahul@example.com"));
        assert!(!is_instruction("Call sign is VU2"));
        assert!(!is_instruction("Start date is 3 Jan"));
        assert!(!is_instruction("the plumber said to call on friday"));
        assert!(!is_instruction("if it rains, cancel the gym"));
    }
}
