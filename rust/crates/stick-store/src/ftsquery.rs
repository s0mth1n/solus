//! Safe FTS5 query builder mirroring `backend/stick/ftsquery.py`.
//!
//! Every user-supplied term is wrapped in double quotes (with internal quotes
//! doubled) so hyphens, `OR`, `AND`, `NOT`, `NEAR`, `*`, `:`, parens, and `^`
//! are always treated as literal text rather than FTS5 syntax.
//! Short numeric tokens (e.g. `"41"`, `"7"`) are preserved; 1-char
//! non-numeric tokens are dropped.

const RESERVED: &[&str] = &["OR", "AND", "NOT", "NEAR"];

/// Extract searchable word tokens in order of appearance.
/// Short numeric tokens survive (a code is a code); single non-numeric chars drop.
pub fn terms(text: &str, most: usize) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for ch in text.chars() {
        if ch.is_alphanumeric() || ch == '_' {
            cur.push(ch);
        } else if !cur.is_empty() {
            push_term(&mut out, std::mem::take(&mut cur));
            if most > 0 && out.len() >= most {
                return out;
            }
        }
    }
    if !cur.is_empty() && (most == 0 || out.len() < most) {
        push_term(&mut out, cur);
    }
    out
}

fn push_term(out: &mut Vec<String>, w: String) {
    let all_digits = w.chars().all(|c| c.is_ascii_digit());
    if w.chars().count() < 2 && !all_digits {
        return;
    }
    out.push(w);
}

/// Quote a single term as an FTS5 phrase literal.
pub fn quote(term: &str) -> String {
    let escaped = term.replace('"', "\"\"");
    format!("\"{escaped}\"")
}

/// Join pre-selected words with `OR`, quoting every term.
pub fn join(words: &[String]) -> String {
    let kept: Vec<String> = words
        .iter()
        .map(|w| w.trim())
        .filter(|w| !w.is_empty())
        .map(quote)
        .collect();
    kept.join(" OR ")
}

/// Build an FTS5 MATCH string from arbitrary user text. Returns `""` when no
/// searchable terms exist. `mode` is `"or"` (default) or `"and"`.
pub fn query(text: &str, most: usize, mode: &str) -> String {
    let words = terms(text, most);
    if words.is_empty() {
        return String::new();
    }
    let sep = if mode.eq_ignore_ascii_case("and") {
        " AND "
    } else {
        " OR "
    };
    words
        .iter()
        .map(|w| quote(w))
        .collect::<Vec<_>>()
        .join(sep)
}

/// True when `word` is an FTS5 reserved operator keyword.
pub fn is_reserved(word: &str) -> bool {
    RESERVED.iter().any(|r| r.eq_ignore_ascii_case(word))
}
