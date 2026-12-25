//! Resolve a literal command substitution into the text it would print.
//! Ported from `backend/stick/shellgate/substitute.py`.
//!
//! Only what can be proved:
//! - a single command, `echo` or `printf`, whose arguments are all literal
//!   (or themselves resolvable literal substitutions up to `MAX_SUBSTITUTION_DEPTH`);
//! - `printf` with `%s`, `%b`, and `%%` only;
//! - `echo` with `-n`, `-e`, `-E`, and the backslash escapes `-e` honours.

use super::ast_view::{iter_commands, parse, substitution_source, Command, Word};

pub const MAX_SUBSTITUTION_DEPTH: usize = 3;

fn decode(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        if ch != '\\' || i + 1 >= chars.len() {
            out.push(ch);
            i += 1;
            continue;
        }
        let nxt = chars[i + 1];
        if nxt == 'x' {
            let mut end = i + 2;
            while end < chars.len() && end < i + 4 && chars[end].is_ascii_hexdigit() {
                end += 1;
            }
            if end > i + 2 {
                let hex: String = chars[i + 2..end].iter().collect();
                if let Ok(val) = u32::from_str_radix(&hex, 16) {
                    if let Some(c) = char::from_u32(val) {
                        out.push(c);
                        i = end;
                        continue;
                    }
                }
            }
        }
        if matches!(nxt, '0'..='7') {
            let mut end = i + 1;
            while end < chars.len() && end < i + 4 && matches!(chars[end], '0'..='7') {
                end += 1;
            }
            let oct: String = chars[i + 1..end].iter().collect();
            if let Ok(val) = u32::from_str_radix(&oct, 8) {
                if let Some(c) = char::from_u32(val) {
                    out.push(c);
                    i = end;
                    continue;
                }
            }
        }
        if nxt == 'c' {
            break;
        }
        let mapped = match nxt {
            'a' => Some('\x07'),
            'b' => Some('\x08'),
            'e' => Some('\x1b'),
            'f' => Some('\x0c'),
            'n' => Some('\n'),
            'r' => Some('\r'),
            't' => Some('\t'),
            'v' => Some('\x0b'),
            '\\' => Some('\\'),
            '"' => Some('"'),
            '\'' => Some('\''),
            _ => None,
        };
        if let Some(c) = mapped {
            out.push(c);
            i += 2;
        } else {
            out.push(ch);
            i += 1;
        }
    }
    out
}

fn echo_output(args: &[String]) -> String {
    let mut newline = true;
    let mut interpret = false;
    let mut i = 0usize;
    while i < args.len() {
        match args[i].as_str() {
            "-n" => newline = false,
            "-e" => interpret = true,
            "-E" => interpret = false,
            _ => break,
        }
        i += 1;
    }
    let mut body = args[i..].join(" ");
    if interpret {
        body = decode(&body);
        if let Some(pos) = body.find('\0') {
            body.truncate(pos);
        }
    }
    if newline {
        body.push('\n');
    }
    body
}

fn printf_output(args: &[String]) -> Option<String> {
    let first = args.first()?;
    let fmt = decode(first);
    let rest = &args[1..];
    if !fmt.contains('%') {
        return if rest.is_empty() { Some(fmt) } else { None };
    }
    let chars: Vec<char> = fmt.chars().collect();
    let mut out = String::new();
    let mut ai = 0usize;
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        if ch != '%' {
            out.push(ch);
            i += 1;
            continue;
        }
        let spec = chars.get(i + 1).copied();
        match spec {
            Some('%') => {
                out.push('%');
                i += 2;
            }
            Some('s') => {
                if let Some(v) = rest.get(ai) {
                    out.push_str(v);
                }
                ai += 1;
                i += 2;
            }
            Some('b') => {
                if let Some(v) = rest.get(ai) {
                    out.push_str(&decode(v));
                }
                ai += 1;
                i += 2;
            }
            _ => return None,
        }
    }
    Some(out)
}

fn static_output(command: &Command, depth: usize) -> Option<String> {
    let name = command.name.as_ref().and_then(|w| w.literal())?;
    let base = crate::pathutil::basename(&name);
    let mut args = Vec::with_capacity(command.args.len());
    for word in &command.args {
        if let Some(lit) = word.literal() {
            args.push(lit);
            continue;
        }
        if depth < MAX_SUBSTITUTION_DEPTH {
            let inner = static_script_text(Some(word), depth + 1)?;
            args.push(inner);
            continue;
        }
        return None;
    }
    match base.as_str() {
        "echo" => Some(echo_output(&args)),
        "printf" => printf_output(&args),
        _ => None,
    }
}

/// What this one-command script prints, or `None` when it is not provable.
pub fn static_output_of_script(source: &str, depth: usize) -> Option<String> {
    if depth > MAX_SUBSTITUTION_DEPTH {
        return None;
    }
    let program = parse(source);
    if program.has_error {
        return None;
    }
    let commands = iter_commands(&program, None);
    if commands.len() != 1 {
        return None;
    }
    static_output(&commands[0], depth)
}

/// The text a word that is one literal command substitution prints.
pub fn static_script_text(word: Option<&Word>, depth: usize) -> Option<String> {
    if depth > MAX_SUBSTITUTION_DEPTH {
        return None;
    }
    let inner = substitution_source(word)?;
    static_output_of_script(&inner, depth)
}
