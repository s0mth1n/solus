//! Scrub internal IDs, data directory paths, and empty-reply markers from
//! anything the owner can read. Ported from `backend/stick/visible.py`.

use std::sync::{OnceLock, RwLock};

use regex::Regex;

fn data_dir_slot() -> &'static RwLock<String> {
    static D: OnceLock<RwLock<String>> = OnceLock::new();
    D.get_or_init(|| RwLock::new(String::new()))
}

pub fn set_data_dir(path: &str) {
    let mut g = data_dir_slot().write().unwrap_or_else(|e| e.into_inner());
    *g = path.trim_end_matches('/').to_string();
}

pub fn scrub_ids<F>(text: &str, data_dir: Option<&str>, owned: Option<F>) -> String
where
    F: Fn(u64) -> bool,
{
    static NO_NET: OnceLock<Regex> = OnceLock::new();
    static PAREN_ID: OnceLock<Regex> = OnceLock::new();
    static TASK_ID: OnceLock<Regex> = OnceLock::new();
    static WATCH_ID: OnceLock<Regex> = OnceLock::new();
    static BARE_ID: OnceLock<Regex> = OnceLock::new();
    static SPACE_PUNCT: OnceLock<Regex> = OnceLock::new();
    static MULTI_SPACE: OnceLock<Regex> = OnceLock::new();
    static TRAIL_SPACE: OnceLock<Regex> = OnceLock::new();

    let mut out = text.to_string();
    let dd_owned;
    let dd = match data_dir {
        Some(d) => d.trim_end_matches('/'),
        None => {
            dd_owned = data_dir_slot()
                .read()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            dd_owned.as_str()
        }
    };
    if !out.is_empty() && !dd.is_empty() && out.contains(dd) {
        out = out.replace(&format!("{dd}/"), "").replace(dd, "");
    }
    if out.contains("no network") {
        out = NO_NET
            .get_or_init(|| Regex::new(r"\s*[\(\[]no network[\)\]]").unwrap())
            .replace_all(&out, "")
            .into_owned();
    }
    if out.is_empty() || !out.contains('#') {
        return out;
    }

    let check = |n: u64| owned.as_ref().map(|f| f(n)).unwrap_or(false);
    let parse_digits = |s: &str| -> u64 {
        let d: String = s.chars().filter(|c| c.is_ascii_digit()).collect();
        d.parse().unwrap_or(0)
    };

    let before = out.clone();
    let paren = PAREN_ID.get_or_init(|| {
        Regex::new(r"(?i)[ \t]*[(\[]\s*(?:(?:task|job|watch|reminder)\s*)?#\d+\s*[)\]]").unwrap()
    });
    out = paren
        .replace_all(&out, |caps: &regex::Captures<'_>| {
            let m = caps.get(0).unwrap().as_str();
            if check(parse_digits(m)) {
                String::new()
            } else {
                m.to_string()
            }
        })
        .into_owned();

    out = TASK_ID
        .get_or_init(|| Regex::new(r"\b[Tt]ask\s+#\d+\b").unwrap())
        .replace_all(&out, "your task")
        .into_owned();
    out = WATCH_ID
        .get_or_init(|| Regex::new(r"\b[Ww]atch\s+#\d+\b").unwrap())
        .replace_all(&out, "your watch")
        .into_owned();

    // Avoid lookbehind (unsupported in `regex`): check preceding char manually.
    let bare = BARE_ID.get_or_init(|| Regex::new(r"#\d+\b[ \t]*").unwrap());
    let mut rebuilt = String::with_capacity(out.len());
    let mut last = 0usize;
    for m in bare.find_iter(&out) {
        let prev = out[..m.start()].chars().next_back();
        let boundary_ok = match prev {
            None => true,
            Some(c) => !(c.is_alphanumeric() || matches!(c, '_' | '&' | '/')),
        };
        rebuilt.push_str(&out[last..m.start()]);
        if boundary_ok && check(parse_digits(m.as_str())) {
            // drop owned bare id
        } else {
            rebuilt.push_str(m.as_str());
        }
        last = m.end();
    }
    rebuilt.push_str(&out[last..]);
    out = rebuilt;

    if out == before {
        return out;
    }
    out = SPACE_PUNCT
        .get_or_init(|| Regex::new(r"[ \t]+([.,;:!?])").unwrap())
        .replace_all(&out, "$1")
        .into_owned();
    // Collapse double spaces after non-space without lookbehind.
    let multi = MULTI_SPACE.get_or_init(|| Regex::new(r"(\S) {2,}").unwrap());
    out = multi.replace_all(&out, "$1 ").into_owned();
    TRAIL_SPACE
        .get_or_init(|| Regex::new(r"(?m)[ \t]+$").unwrap())
        .replace_all(&out, "")
        .into_owned()
}

pub fn strip_placeholders(text: &str) -> String {
    static PH: OnceLock<Regex> = OnceLock::new();
    let re = PH.get_or_init(|| {
        Regex::new(
            r"(?i)\s*(?:[\(\[]\s*(?:empty|no\s+(?:reply|response|output))\s*[\)\]]|\(\s*(?:empty|no|silent)\s+(?:reply|response|output)\b[^)\n]*\))",
        )
        .unwrap()
    });
    if re.is_match(text) {
        re.replace_all(text, "").trim().to_string()
    } else {
        text.to_string()
    }
}
