//! The shape of a shell command: which spans are code, which are data, and
//! what the shell will actually see.  Ported from `backend/stick/shellshape.py`.

use std::sync::OnceLock;

use regex::Regex;

fn ansi_named(ch: char) -> Option<&'static str> {
    Some(match ch {
        'a' => "\u{7}",
        'b' => "\u{8}",
        'e' | 'E' => "\u{1b}",
        'f' => "\u{c}",
        'n' => "\n",
        'r' => "\r",
        't' => "\t",
        'v' => "\u{b}",
        '\\' => "\\",
        '\'' => "'",
        '"' => "\"",
        '?' => "?",
        _ => return None,
    })
}

/// Decode one backslash escape starting at `chars[i]` (which is `\\`).
/// Returns (replacement, next index).
fn ansi_escape(chars: &[char], i: usize) -> (String, usize) {
    if i + 1 >= chars.len() {
        return ("\\".to_string(), i + 1);
    }
    let g = chars[i + 1];
    if g == 'x' || g == 'u' || g == 'U' {
        let max = match g {
            'x' => 2,
            'u' => 4,
            _ => 8,
        };
        let mut j = i + 2;
        let mut digits = String::new();
        while j < chars.len() && digits.chars().count() < max && chars[j].is_ascii_hexdigit() {
            digits.push(chars[j]);
            j += 1;
        }
        if !digits.is_empty() {
            if let Ok(code) = u32::from_str_radix(&digits, 16) {
                if code <= 0x10FFFF && !(0xD800..=0xDFFF).contains(&code) {
                    if let Some(c) = char::from_u32(code) {
                        return (c.to_string(), j);
                    }
                }
            }
            return (chars[i..j].iter().collect(), j);
        }
        // An `x`/`u`/`U` with no hex digits falls through to the generic
        // one-character escape branch, matching `_ansi_char`.
        if let Some(s) = ansi_named(g) {
            return (s.to_string(), i + 2);
        }
        return (chars[i..(i + 2).min(chars.len())].iter().collect(), (i + 2).min(chars.len()));
    }
    if ('0'..='7').contains(&g) {
        let mut j = i + 1;
        let mut digits = String::new();
        while j < chars.len() && digits.len() < 3 && ('0'..='7').contains(&chars[j]) {
            digits.push(chars[j]);
            j += 1;
        }
        if let Ok(v) = u32::from_str_radix(&digits, 8) {
            // Python mask: int(g, 8) & 0xFF
            let c = char::from_u32(v & 0xFF).unwrap_or('\u{0}');
            return (c.to_string(), j);
        }
    }
    if g == 'c' && i + 2 < chars.len() {
        let c = ((chars[i + 2] as u32) & 0x1F) as u32;
        return (
            char::from_u32(c).unwrap_or('\u{0}').to_string(),
            i + 3,
        );
    }
    if let Some(s) = ansi_named(g) {
        return (s.to_string(), i + 2);
    }
    (chars[i..(i + 2).min(chars.len())].iter().collect(), (i + 2).min(chars.len()))
}

fn ansi_decode(body: &str) -> String {
    let chars: Vec<char> = body.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '\\' {
            let (s, j) = ansi_escape(&chars, i);
            out.push_str(&s);
            i = j.max(i + 1);
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out
}

/// Apply the ANSI-C escape rules to a body (the same substitution used after
/// decoding `$'...'`).
pub fn ansi_unescape(body: &str) -> String {
    ansi_decode(body)
}

/// Rewrite each shell-recognised `$'...'` span as the single-quoted literal
/// the shell would produce.  Inside double quotes `$'` is literal.
pub fn decode_ansi_c(cmd: &str) -> String {
    if !cmd.contains("$'") {
        return cmd.to_string();
    }
    let chars: Vec<char> = cmd.chars().collect();
    let n = chars.len();
    let mut out = String::new();
    let mut quote: Option<char> = None;
    let mut i = 0usize;
    while i < n {
        let ch = chars[i];
        if quote == Some('"') {
            if ch == '\\' && i + 1 < n {
                out.push(chars[i]);
                out.push(chars[i + 1]);
                i += 2;
                continue;
            }
            if ch == '"' {
                quote = None;
            }
            out.push(ch);
            i += 1;
            continue;
        }
        if quote == Some('\'') {
            if ch == '\'' {
                quote = None;
            }
            out.push(ch);
            i += 1;
            continue;
        }
        if ch == '"' {
            quote = Some('"');
            out.push(ch);
            i += 1;
            continue;
        }
        if ch == '\'' {
            quote = Some('\'');
            out.push(ch);
            i += 1;
            continue;
        }
        if ch == '$' && i + 1 < n && chars[i + 1] == '\'' {
            let mut j = i + 2;
            let mut body = String::new();
            while j < n {
                if chars[j] == '\\' && j + 1 < n {
                    body.push(chars[j]);
                    body.push(chars[j + 1]);
                    j += 2;
                    continue;
                }
                if chars[j] == '\'' {
                    break;
                }
                body.push(chars[j]);
                j += 1;
            }
            if j >= n {
                for c in &chars[i..] {
                    out.push(*c);
                }
                break;
            }
            let mut literal = ansi_decode(&body);
            if let Some(p) = literal.find('\0') {
                literal.truncate(p);
            }
            out.push('\'');
            out.push_str(&literal.replace('\'', "'\"'\"'"));
            out.push('\'');
            i = j + 1;
            continue;
        }
        out.push(ch);
        i += 1;
    }
    out
}

/// Whether the `#` at byte index `index` starts a shell comment.
pub fn is_shell_comment_start(command: &str, index: usize) -> bool {
    if !command[index..].starts_with('#') {
        return false;
    }
    if index == 0 {
        return true;
    }
    let prev = match command[..index].chars().last() {
        Some(c) => c,
        None => return true,
    };
    if !(prev.is_whitespace() || matches!(prev, ';' | '&' | '|' | '(' | ')' | '<' | '>')) {
        return false;
    }
    // Find the byte start of the previous char so we can count backslashes
    // immediately before it.
    let prev_start = command[..index]
        .char_indices()
        .last()
        .map(|(i, _)| i)
        .unwrap_or(0);
    let slashes = command[..prev_start]
        .chars()
        .rev()
        .take_while(|c| *c == '\\')
        .count();
    slashes % 2 == 0
}

pub fn mask_heredoc_bodies(cmd: &str) -> String {
    crate::shellheredoc::mask_heredoc_bodies_for_shell_scan(cmd, false)
}

/// What the shell will actually see, as far as we can tell it.
pub fn project(cmd: &str) -> String {
    mask_heredoc_bodies(&decode_ansi_c(cmd))
}

fn literal_sub_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)\$\(\s*(echo|printf)\s+([^()]*?)\s*\)").unwrap())
}

fn token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"'[^']*'|"[^"]*"|\S+"#).unwrap())
}

fn echo_flags_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^-[neE]+$").unwrap())
}

fn double_dynamic_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"[\\`]|\$[({A-Za-z0-9_]"#).unwrap())
}

/// One shell word's text, if it is a literal.
fn literal_word(text: &str) -> Option<String> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    let chars: Vec<char> = text.chars().collect();
    if chars.len() >= 2 && chars[0] == chars[chars.len() - 1] && matches!(chars[0], '\'' | '"') {
        let body: String = chars[1..chars.len() - 1].iter().collect();
        if chars[0] == '\'' {
            return Some(body);
        }
        if double_dynamic_re().is_match(&body) {
            return None;
        }
        return Some(body);
    }
    if text
        .chars()
        .any(|c| matches!(c, '$' | '`' | '*' | '?' | '[' | '\\'))
    {
        return None;
    }
    Some(text.to_string())
}

fn tokens(args: &str) -> Vec<String> {
    token_re()
        .find_iter(args)
        .map(|m| m.as_str().to_string())
        .collect()
}

fn printf_output(args: &str) -> Option<String> {
    let parts = tokens(args);
    let words: Vec<Option<String>> = parts.iter().map(|p| literal_word(p)).collect();
    if words.is_empty() || words.iter().any(|w| w.is_none()) {
        return None;
    }
    let words: Vec<String> = words.into_iter().flatten().collect();
    let fmt = &words[0];
    let rest = &words[1..];
    if rest.is_empty() {
        // Python: re.search(r"%(?!%)", fmt)
        let chars: Vec<char> = fmt.chars().collect();
        let mut i = 0usize;
        while i < chars.len() {
            if chars[i] == '%' {
                if i + 1 < chars.len() && chars[i + 1] == '%' {
                    i += 2;
                    continue;
                }
                return None;
            }
            i += 1;
        }
        let out = ansi_decode(fmt);
        return Some(out.split('\0').next().unwrap_or("").to_string());
    }
    if fmt == "%s" && rest.len() == 1 {
        return Some(rest[0].clone());
    }
    None
}

fn echo_output(args: &str) -> Option<String> {
    let parts = tokens(args);
    let mut words: Vec<String> = Vec::new();
    for p in parts {
        words.push(literal_word(&p)?);
    }
    if words.is_empty() {
        return None;
    }
    let mut escapes = false;
    while !words.is_empty() && echo_flags_re().is_match(&words[0]) {
        let flag = words.remove(0);
        if flag.contains('e') {
            escapes = true;
        } else if flag.contains('E') {
            escapes = false;
        }
    }
    if words.is_empty() {
        return None;
    }
    let out = words.join(" ");
    if escapes {
        Some(ansi_decode(&out))
    } else {
        Some(out)
    }
}

/// Rewrite each `$(echo ...)` / `$(printf ...)` that can only print one
/// literal string with that string, in place.
pub fn resolve_literal_substitutions(text: &str) -> String {
    literal_sub_re()
        .replace_all(text, |caps: &regex::Captures<'_>| {
            let which = caps.get(1).map(|m| m.as_str()).unwrap_or("");
            let args = caps.get(2).map(|m| m.as_str()).unwrap_or("");
            let out = if which == "echo" {
                echo_output(args)
            } else {
                printf_output(args)
            };
            match out {
                Some(s) => s,
                None => caps.get(0).map(|m| m.as_str()).unwrap_or("").to_string(),
            }
        })
        .into_owned()
}
