//! Small POSIX-ish shell word and quoting helpers matching Python's `shlex`
//! in the modes used by the safety modules.

/// Quote one word the way `shlex.quote` does.
pub fn quote(s: &str) -> String {
    if s.is_empty() {
        return "''".to_string();
    }
    let safe = s.chars().all(|c| {
        c.is_alphanumeric() || matches!(c, '_' | '@' | '%' | '+' | '=' | ':' | ',' | '.' | '/' | '-')
    });
    if safe {
        return s.to_string();
    }
    let mut out = String::from("'");
    for c in s.chars() {
        if c == '\'' {
            out.push_str("'\\''");
        } else {
            out.push(c);
        }
    }
    out.push('\'');
    out
}

pub fn join<I, S>(parts: I) -> String
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let v: Vec<String> = parts.into_iter().map(|s| quote(s.as_ref())).collect();
    v.join(" ")
}

fn is_punct(c: char) -> bool {
    matches!(c, ';' | '&' | '|')
}

fn split_impl(text: &str, punctuation: bool, comments: bool) -> Result<Vec<String>, ()> {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let mut out = Vec::new();
    // Current word as characters.  `active` distinguishes an empty quoted
    // word (a real token) from no word at all.
    let mut cur = String::new();
    let mut active = false;
    let mut i = 0usize;
    while i < n {
        let c = chars[i];
        if c.is_whitespace() {
            if active {
                out.push(std::mem::take(&mut cur));
                active = false;
            }
            i += 1;
            continue;
        }
        if comments && c == '#' {
            // Python shlex treats `#` as a comment introducer both at the
            // start of a token and immediately after an unquoted word: the
            // word accumulated so far is emitted, the rest of the line is
            // skipped.
            if active {
                out.push(std::mem::take(&mut cur));
                active = false;
            }
            while i < n && chars[i] != '\n' {
                i += 1;
            }
            continue;
        }
        if punctuation && is_punct(c) {
            if active {
                out.push(std::mem::take(&mut cur));
                active = false;
            }
            let mut p = String::new();
            while i < n && is_punct(chars[i]) {
                p.push(chars[i]);
                i += 1;
            }
            out.push(p);
            continue;
        }
        if c == '\\' {
            active = true;
            if i + 1 >= n {
                return Err(());
            }
            // shlex (posix) removes the backslash and keeps the next char.
            cur.push(chars[i + 1]);
            i += 2;
            continue;
        }
        if c == '\'' {
            active = true;
            i += 1;
            let mut closed = false;
            while i < n {
                if chars[i] == '\'' {
                    closed = true;
                    i += 1;
                    break;
                }
                cur.push(chars[i]);
                i += 1;
            }
            if !closed {
                return Err(());
            }
            continue;
        }
        if c == '"' {
            active = true;
            i += 1;
            let mut closed = false;
            while i < n {
                let q = chars[i];
                if q == '"' {
                    closed = true;
                    i += 1;
                    break;
                }
                if q == '\\' {
                    if i + 1 >= n {
                        return Err(());
                    }
                    let nxt = chars[i + 1];
                    // Python shlex: inside double quotes only the quote
                    // itself and the escape character are escaped; before
                    // any other character the backslash is kept.
                    if nxt == '"' || nxt == '\\' {
                        cur.push(nxt);
                    } else {
                        cur.push('\\');
                        cur.push(nxt);
                    }
                    i += 2;
                    continue;
                }
                cur.push(q);
                i += 1;
            }
            if !closed {
                return Err(());
            }
            continue;
        }
        active = true;
        cur.push(c);
        i += 1;
    }
    if active {
        out.push(cur);
    }
    Ok(out)
}

/// `shlex.split(s)` (posix, no comments, no punctuation splitting).
pub fn split(s: &str) -> Result<Vec<String>, ()> {
    split_impl(s, false, false)
}

/// `shlex.shlex(s, posix=True, punctuation_chars=";&|")` with
/// `whitespace_split=True` and the default `#` commenter, as used by the
/// Python risk/effect split helpers.
pub fn split_punct(s: &str) -> Result<Vec<String>, ()> {
    split_impl(s, true, true)
}
