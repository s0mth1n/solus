//! Fact staleness classification and plain-word age notes mirroring
//! `backend/stick/decay.py`.
//!
//! Identity facts never age. Decaying facts are never deleted or retired; only
//! the note shown beside the recalled fact changes.

pub struct DecayClass {
    pub code: &'static str,
    pub covers: &'static str,
    pub words: &'static [&'static str],
    pub days: f64,
    pub refresh: &'static str,
}

pub const CLASSES: &[DecayClass] = &[
    DecayClass {
        code: "price",
        covers: "prices, costs, fares, rent, fees, rates",
        words: &[
            "price", "prices", "cost", "costs", "rate", "rates", "fare", "fares", "rent", "fee",
            "fees", "salary", "charge", "charges", "worth", "expensive", "cheap",
        ],
        days: 30.0,
        refresh: "check the current price",
    },
    DecayClass {
        code: "schedule",
        covers: "flight times, appointments, meetings, class times, slots",
        words: &[
            "flight", "flights", "train", "bus", "appointment", "appointments", "meeting",
            "meetings", "schedule", "class", "classes", "slot", "slots", "lands", "departs",
            "leaves",
        ],
        days: 14.0,
        refresh: "confirm the time with whoever owns it",
    },
    DecayClass {
        code: "version",
        covers: "versions, builds, releases, model ids",
        words: &[
            "version", "versions", "build", "builds", "release", "releases", "upgrade", "updated",
            "model",
        ],
        days: 90.0,
        refresh: "check what the current version is",
    },
    DecayClass {
        code: "availability",
        covers: "opening hours, stock, seats, whether a place is open",
        words: &[
            "opens", "closes", "hours", "open", "closed", "stock", "available", "availability",
            "seats", "vacancy",
        ],
        days: 60.0,
        refresh: "check whether it is still open",
    },
    DecayClass {
        code: "count",
        covers: "how many of something he has",
        words: &["how many", "left", "remaining", "balance", "total"],
        days: 45.0,
        refresh: "count it again",
    },
];

pub const NEVER_AGED_WORDS: &[&str] = &[
    "my name", "name is", "born", "birthday", "birth", "sister", "brother", "mother", "mom",
    "father", "dad", "wife", "husband", "son", "daughter", "allergic", "allergy", "hometown",
    "grew up", "native", "nickname", "called",
];

const MONTHS: &[&str] = &[
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
];

fn hay(text: &str) -> String {
    let mut s = String::with_capacity(text.len() + 2);
    s.push(' ');
    for ch in text.chars() {
        let low = ch.to_ascii_lowercase();
        if low.is_ascii_alphanumeric() || low == ' ' {
            s.push(low);
        } else {
            s.push(' ');
        }
    }
    s.push(' ');
    s
}

fn has_any(haystack: &str, words: &[&str]) -> bool {
    for &w in words {
        if w.contains(' ') {
            if haystack.contains(w) {
                return true;
            }
        } else {
            let needle = format!(" {w} ");
            if haystack.contains(&needle) {
                return true;
            }
        }
    }
    false
}

/// Classify a fact into a decaying class, or `None` if it never ages.
/// Identity wins over any decaying keyword.
pub fn classify(text: &str) -> Option<&'static DecayClass> {
    let h = hay(text);
    if has_any(&h, NEVER_AGED_WORDS) {
        return None;
    }
    CLASSES.iter().find(|c| has_any(&h, c.words))
}

/// Convert Unix seconds to `(year, month 1..=12, day 1..=31)` in UTC (Howard
/// Hinnant's civil-from-days algorithm, zero external crates).
pub fn unix_to_ymd(ts: f64) -> (i64, u32, u32) {
    let days = (ts.floor() as i64).div_euclid(86_400);
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let mut y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    if m <= 2 {
        y += 1;
    }
    (y, m as u32, d as u32)
}

/// Format `"you told me in June"` (adding the year when different from `now`).
pub fn told_phrase(ts: f64, now: f64, who: &str) -> String {
    if ts <= 0.0 {
        return format!("{who}, with no date on it");
    }
    let (ty, tm, _) = unix_to_ymd(ts);
    let (ny, _, _) = unix_to_ymd(now);
    let idx = (tm.clamp(1, 12) - 1) as usize;
    let month = MONTHS[idx];
    if ny != ty {
        format!("{who} in {month} {ty}")
    } else {
        format!("{who} in {month}")
    }
}

pub fn age_of(ts: f64, now: f64) -> f64 {
    let base = if ts > 0.0 { ts } else { now };
    ((now - base).max(0.0)) / 86_400.0
}

/// Plain-word parenthetical note for a decaying fact, or empty string.
pub fn note(text: &str, ts: f64, now: f64, who: &str) -> String {
    let Some(c) = classify(text) else {
        return String::new();
    };
    let days = age_of(ts, now);
    let said = told_phrase(ts, now, who);
    if days <= c.days {
        said
    } else {
        format!(
            "{said}, and a {} like this goes stale after {} days, so {}",
            c.code, c.days as i64, c.refresh
        )
    }
}

/// The classification, as he reads it: one table, not a guess per answer.
pub fn table_text() -> String {
    let mut out = String::from(
        "What I age, and how long it holds (stated here, not guessed per answer):",
    );
    for c in CLASSES {
        out.push_str(&format!(
            "\n- {}: {} - holds {} days, then I say so and suggest: {}",
            c.code,
            c.covers,
            c.days as i64,
            c.refresh
        ));
    }
    out.push_str(
        "\n- never aged: his name, where he was born, his family, his birthday, his allergies, what he is called",
    );
    out.push_str(
        "\nAgeing never deletes or retires a fact: it changes what the answer \
         says, not what is stored.",
    );
    out
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecayDescription {
    pub decays: bool,
    pub class_code: String,
    pub covers: String,
    pub days_old: i64,
    pub holds_days: i64,
    pub stale: bool,
    pub refresh: String,
    pub said: String,
}

pub fn describe(text: &str, ts: f64, now: f64, who: &str) -> DecayDescription {
    let Some(c) = classify(text) else {
        return DecayDescription {
            decays: false,
            class_code: String::new(),
            covers: String::new(),
            days_old: 0,
            holds_days: 0,
            stale: false,
            refresh: String::new(),
            said: String::new(),
        };
    };
    let days = age_of(ts, now);
    DecayDescription {
        decays: true,
        class_code: c.code.to_string(),
        covers: c.covers.to_string(),
        days_old: days as i64,
        holds_days: c.days as i64,
        stale: days > c.days,
        refresh: c.refresh.to_string(),
        said: told_phrase(ts, now, who),
    }
}
