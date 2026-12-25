//! Pure-Rust replacement for the tree-sitter-bash view used by shellgate.
//!
//! It models the same facts the Python `ast_view` exposed: words (literal or
//! opaque/dynamic), simple commands, redirections, pipelines and substitutions,
//! in source order with `cd` tracking.

use crate::pathutil;

const MAX_PARSE_DEPTH: usize = 16;

#[derive(Clone, Debug)]
pub struct Word {
    pub text: String,
    pub node_type: &'static str,
    pub opaque: bool,
    pub dynamic: bool,
    pub literal_value: Option<String>,
}

impl Word {
    pub fn literal(&self) -> Option<String> {
        self.literal_value.clone()
    }

    fn plain(text: String) -> Self {
        let literal_value = Some(text.clone());
        Self {
            text,
            node_type: "word",
            opaque: false,
            dynamic: false,
            literal_value,
        }
    }
}

#[derive(Clone, Debug)]
pub struct Redirect {
    pub op: String,
    pub dest: Option<Word>,
    pub heredoc: Option<String>,
}

#[derive(Clone, Debug)]
pub(crate) struct RedirectEntry {
    pub redirect: Redirect,
    pub heredoc_quoted: bool,
    pub sub_stmts: Vec<Stmt>,
}

impl RedirectEntry {
    fn plain(redirect: Redirect, heredoc_quoted: bool, sub_stmts: Vec<Stmt>) -> Self {
        Self {
            redirect,
            heredoc_quoted,
            sub_stmts,
        }
    }
}

#[derive(Clone, Debug)]
pub struct Command {
    pub name: Option<Word>,
    pub args: Vec<Word>,
    pub redirects: Vec<Redirect>,
    pub text: String,
    pub cwd: Option<String>,
    pub substitutions: Vec<String>,
}

#[derive(Clone, Debug)]
pub(crate) struct SimpleData {
    pub name: Option<Word>,
    pub args: Vec<Word>,
    pub assignments: Vec<Word>,
    pub redirects: Vec<RedirectEntry>,
    pub text: String,
    pub substitutions: Vec<String>,
    pub sub_stmts: Vec<Stmt>,
}

#[derive(Clone, Debug)]
pub(crate) enum Stmt {
    Empty,
    Simple(SimpleData),
    Pipeline(Vec<Stmt>),
    List(Vec<Stmt>),
    Compound {
        #[allow(dead_code)]
        kind: &'static str,
        children: Vec<Stmt>,
        sub_stmts: Vec<Stmt>,
    },
    FunctionDef {
        name: String,
        body: Box<Stmt>,
        #[allow(dead_code)]
        text: String,
    },
    Redirected {
        inner: Box<Stmt>,
        redirects: Vec<RedirectEntry>,
    },
}

#[derive(Clone, Debug)]
pub struct Program {
    pub source: String,
    pub has_error: bool,
    pub(crate) root: Stmt,
}

#[derive(Clone, Debug)]
pub struct FuncDefInfo {
    pub name: String,
    pub calls: usize,
    pub has_pipe: bool,
    pub text: String,
}

const OPAQUE_CHARS: &[char] = &[
    '`', '\\', '$', '*', '?', '[', ']', '{', '}', '(', ')', '<', '>', '|', '&',
    ';', '!',
];

fn is_opaque_char(c: char) -> bool {
    OPAQUE_CHARS.contains(&c)
}

fn is_dynamic_char(c: char) -> bool {
    matches!(c, '`' | '\\' | '$')
}

fn count_char(s: &str, target: char) -> usize {
    s.chars().filter(|c| *c == target).count()
}

/// Index just after the closing `` ` `` matching the opening `` ` `` at `open`.
fn find_backtick_end(chars: &[char], open: usize) -> Option<usize> {
    if chars.get(open) != Some(&'`') {
        return None;
    }
    let n = chars.len();
    let mut i = open + 1;
    while i < n {
        if chars[i] == '\\' {
            i += 1;
            if i < n {
                i += 1;
            }
            continue;
        }
        if chars[i] == '`' {
            return Some(i + 1);
        }
        i += 1;
    }
    None
}

/// Strip one layer of POSIX backtick escaping (POSIX 2.6.3).
fn unescape_backtick(body: &str, in_dquote: bool) -> String {
    let chars: Vec<char> = body.chars().collect();
    let n = chars.len();
    let mut out = String::with_capacity(body.len());
    let mut i = 0usize;
    while i < n {
        if chars[i] == '\\' && i + 1 < n {
            let nxt = chars[i + 1];
            if matches!(nxt, '$' | '`' | '\\') || (in_dquote && nxt == '"') {
                out.push(nxt);
                i += 2;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn make_word(raw: &str) -> Word {
    let chars: Vec<char> = raw.chars().collect();
    let n = chars.len();
    if n >= 2 && chars[0] == '\'' && chars[n - 1] == '\'' && count_char(raw, '\'') == 2 {
        let inner: String = chars[1..n - 1].iter().collect();
        return Word {
            text: raw.to_string(),
            node_type: "raw_string",
            opaque: false,
            dynamic: false,
            literal_value: Some(inner),
        };
    }
    if n >= 2 && chars[0] == '"' && chars[n - 1] == '"' && count_char(raw, '"') == 2 {
        let inner: String = chars[1..n - 1].iter().collect();
        let dynamic = inner.chars().any(is_dynamic_char);
        let opaque = dynamic || inner.chars().any(is_opaque_char);
        let literal_value = if opaque { None } else { Some(inner) };
        return Word {
            text: raw.to_string(),
            node_type: "string",
            opaque,
            dynamic,
            literal_value,
        };
    }
    if n >= 2 && chars[0] == '`' && find_backtick_end(&chars, 0) == Some(n) {
        return Word {
            text: raw.to_string(),
            node_type: "command_substitution",
            opaque: true,
            dynamic: true,
            literal_value: None,
        };
    }
    if chars.first() == Some(&'$') && chars.get(1) == Some(&'(') {
        if chars.get(2) == Some(&'(') {
            if let Some(end) = match_paren_chars(&chars, 1, 0) {
                if end == n {
                    let is_arith = match_paren_chars(&chars, 2, 0) == Some(n - 1);
                    return Word {
                        text: raw.to_string(),
                        node_type: if is_arith {
                            "arithmetic_expansion"
                        } else {
                            "command_substitution"
                        },
                        opaque: true,
                        dynamic: true,
                        literal_value: None,
                    };
                }
            }
        } else if match_paren_chars(&chars, 1, 0) == Some(n) {
            return Word {
                text: raw.to_string(),
                node_type: "command_substitution",
                opaque: true,
                dynamic: true,
                literal_value: None,
            };
        }
    }
    if (chars.first() == Some(&'<') || chars.first() == Some(&'>'))
        && chars.get(1) == Some(&'(')
        && match_paren_chars(&chars, 1, 0) == Some(n)
    {
        return Word {
            text: raw.to_string(),
            node_type: "process_substitution",
            opaque: true,
            dynamic: true,
            literal_value: None,
        };
    }
    let dynamic = raw.chars().any(is_dynamic_char);
    let opaque = dynamic || raw.chars().any(is_opaque_char);
    let literal_value = if opaque { None } else { Some(raw.to_string()) };
    Word {
        text: raw.to_string(),
        node_type: "word",
        opaque,
        dynamic,
        literal_value,
    }
}

/// Index just after the `}` matching the `{` at `open`, or `None`.
fn match_brace_chars(chars: &[char], open: usize, depth: usize) -> Option<usize> {
    if depth >= MAX_PARSE_DEPTH || chars.get(open) != Some(&'{') {
        return None;
    }
    let n = chars.len();
    let mut i = open + 1;
    let mut brace_depth = 1usize;
    while i < n {
        let c = chars[i];
        if c == '\\' {
            i += 1;
            if i < n {
                i += 1;
            }
            continue;
        }
        if c == '\'' {
            i += 1;
            while i < n && chars[i] != '\'' {
                i += 1;
            }
            if i >= n {
                return None;
            }
            i += 1;
            continue;
        }
        if c == '"' {
            i += 1;
            let mut closed = false;
            while i < n {
                let d = chars[i];
                if d == '\\' {
                    i += 1;
                    if i < n {
                        i += 1;
                    }
                    continue;
                }
                if d == '"' {
                    i += 1;
                    closed = true;
                    break;
                }
                if d == '$' && chars.get(i + 1) == Some(&'(') {
                    let end = match_paren_chars(chars, i + 1, depth + 1)?;
                    i = end;
                    continue;
                }
                if d == '$' && chars.get(i + 1) == Some(&'{') {
                    let end = match_brace_chars(chars, i + 1, depth + 1)?;
                    i = end;
                    continue;
                }
                if d == '`' {
                    let end = find_backtick_end(chars, i)?;
                    i = end;
                    continue;
                }
                i += 1;
            }
            if !closed {
                return None;
            }
            continue;
        }
        if c == '$' && chars.get(i + 1) == Some(&'(') {
            let end = match_paren_chars(chars, i + 1, depth + 1)?;
            i = end;
            continue;
        }
        if c == '`' {
            let end = find_backtick_end(chars, i)?;
            i = end;
            continue;
        }
        if c == '$' && chars.get(i + 1) == Some(&'{') {
            let end = match_brace_chars(chars, i + 1, depth + 1)?;
            i = end;
            continue;
        }
        if c == '{' {
            brace_depth += 1;
        } else if c == '}' {
            brace_depth -= 1;
            if brace_depth == 0 {
                if i == open + 1 {
                    return None;
                }
                return Some(i + 1);
            }
        }
        i += 1;
    }
    None
}

/// Index just after the `)` matching the `(` at `open`, or `None`.
fn match_paren_chars(chars: &[char], open: usize, depth: usize) -> Option<usize> {
    if depth >= MAX_PARSE_DEPTH || chars.get(open) != Some(&'(') {
        return None;
    }
    let n = chars.len();
    let mut paren_depth = 1usize;
    let mut i = open + 1;
    while i < n {
        let c = chars[i];
        if c == '\\' {
            i += 1;
            if i < n {
                i += 1;
            }
            continue;
        }
        if c == '#'
            && (i == open + 1
                || matches!(
                    chars[i - 1],
                    ' ' | '\t' | '\r' | '\n' | ';' | '&' | '|' | '(' | ')'
                ))
        {
            while i < n && chars[i] != '\n' {
                i += 1;
            }
            continue;
        }
        if c == '\'' {
            i += 1;
            while i < n && chars[i] != '\'' {
                i += 1;
            }
            if i >= n {
                return None;
            }
            i += 1;
            continue;
        }
        if c == '"' {
            i += 1;
            let mut closed = false;
            while i < n {
                let d = chars[i];
                if d == '\\' {
                    i += 1;
                    if i < n {
                        i += 1;
                    }
                    continue;
                }
                if d == '"' {
                    i += 1;
                    closed = true;
                    break;
                }
                if d == '$' && chars.get(i + 1) == Some(&'(') {
                    let end = match_paren_chars(chars, i + 1, depth + 1)?;
                    i = end;
                    continue;
                }
                if d == '$' && chars.get(i + 1) == Some(&'{') {
                    let end = match_brace_chars(chars, i + 1, depth + 1)?;
                    i = end;
                    continue;
                }
                if d == '`' {
                    let end = find_backtick_end(chars, i)?;
                    i = end;
                    continue;
                }
                i += 1;
            }
            if !closed {
                return None;
            }
            continue;
        }
        if c == '`' {
            let end = find_backtick_end(chars, i)?;
            i = end;
            continue;
        }
        if c == '$' && chars.get(i + 1) == Some(&'{') {
            let end = match_brace_chars(chars, i + 1, depth + 1)?;
            i = end;
            continue;
        }
        if c == '$' && chars.get(i + 1) == Some(&'(') {
            let end = match_paren_chars(chars, i + 1, depth + 1)?;
            i = end;
            continue;
        }
        if c == '(' {
            paren_depth += 1;
        } else if c == ')' {
            paren_depth -= 1;
            if paren_depth == 0 {
                return Some(i + 1);
            }
        }
        i += 1;
    }
    None
}

#[derive(Clone, Debug)]
enum TokKind {
    Word(Word),
    Op(String),
    Redirect {
        op: String,
        fd: Option<String>,
        heredoc_delim: Option<Word>,
        heredoc_quoted: bool,
    },
    HeredocBody(String),
}

#[derive(Clone, Debug)]
struct RawTok {
    kind: TokKind,
    #[allow(dead_code)]
    text: String,
    start: usize,
    end: usize,
}

fn starts_with_chars(chars: &[char], pos: usize, pat: &str) -> bool {
    let p: Vec<char> = pat.chars().collect();
    if pos + p.len() > chars.len() {
        return false;
    }
    chars[pos..pos + p.len()] == p[..]
}

fn read_word_chars(
    chars: &[char],
    pos: &mut usize,
    has_error: &mut bool,
    depth: usize,
) -> Word {
    let n = chars.len();
    let start = *pos;
    while *pos < n {
        let c = chars[*pos];
        if c == ' ' || c == '\t' || c == '\r' || c == '\n' {
            break;
        }
        if c == '\\' {
            *pos += 1;
            if *pos < n {
                *pos += 1;
            } else {
                *has_error = true;
            }
            continue;
        }
        if c == '\'' {
            *pos += 1;
            while *pos < n && chars[*pos] != '\'' {
                *pos += 1;
            }
            if *pos < n {
                *pos += 1;
            } else {
                *has_error = true;
            }
            continue;
        }
        if c == '"' {
            *pos += 1;
            let mut closed = false;
            while *pos < n {
                let d = chars[*pos];
                if d == '\\' {
                    *pos += 1;
                    if *pos < n {
                        *pos += 1;
                    }
                    continue;
                }
                if d == '"' {
                    *pos += 1;
                    closed = true;
                    break;
                }
                if d == '$' && chars.get(*pos + 1) == Some(&'(') {
                    if let Some(end) = match_paren_chars(chars, *pos + 1, depth) {
                        *pos = end;
                        continue;
                    }
                    *has_error = true;
                    *pos += 1;
                    continue;
                }
                if d == '$' && chars.get(*pos + 1) == Some(&'{') {
                    if let Some(end) = match_brace_chars(chars, *pos + 1, depth) {
                        *pos = end;
                        continue;
                    }
                    *has_error = true;
                    *pos += 1;
                    continue;
                }
                if d == '`' {
                    if let Some(end) = find_backtick_end(chars, *pos) {
                        *pos = end;
                        continue;
                    }
                    *has_error = true;
                    *pos += 1;
                    continue;
                }
                *pos += 1;
            }
            if !closed {
                *has_error = true;
            }
            continue;
        }
        if c == '$' {
            if chars.get(*pos + 1) == Some(&'(') {
                if let Some(end) = match_paren_chars(chars, *pos + 1, depth) {
                    *pos = end;
                    continue;
                }
                *has_error = true;
                *pos += 1;
                continue;
            }
            if chars.get(*pos + 1) == Some(&'{') {
                if let Some(end) = match_brace_chars(chars, *pos + 1, depth) {
                    *pos = end;
                    continue;
                }
                *has_error = true;
                *pos += 1;
                continue;
            }
            if chars.get(*pos + 1) == Some(&'\'') {
                *pos += 2;
                let mut closed = false;
                while *pos < n {
                    if chars[*pos] == '\\' {
                        *pos += 1;
                        if *pos < n {
                            *pos += 1;
                        }
                        continue;
                    }
                    if chars[*pos] == '\'' {
                        *pos += 1;
                        closed = true;
                        break;
                    }
                    *pos += 1;
                }
                if !closed {
                    *has_error = true;
                }
                continue;
            }
            if chars.get(*pos + 1) == Some(&'"') {
                *pos += 1;
                continue;
            }
            *pos += 1;
            continue;
        }
        if c == '`' {
            if let Some(end) = find_backtick_end(chars, *pos) {
                *pos = end;
                continue;
            }
            *has_error = true;
            *pos += 1;
            continue;
        }
        if c == '<' || c == '>' {
            if chars.get(*pos + 1) == Some(&'(') {
                if let Some(end) = match_paren_chars(chars, *pos + 1, depth) {
                    *pos = end;
                    continue;
                }
                *has_error = true;
                *pos += 1;
                continue;
            }
            break;
        }
        if matches!(c, '|' | '&' | ';' | '(' | ')') {
            break;
        }
        *pos += 1;
    }
    if *pos == start && *pos < n {
        *pos += 1;
    }
    let raw: String = chars[start..(*pos).min(n)].iter().collect();
    make_word(&raw)
}

/// Unquote a heredoc delimiter and report whether any quote/escape was present.
fn parse_heredoc_delim(raw: &str) -> (String, bool) {
    let chars: Vec<char> = raw.chars().collect();
    let n = chars.len();
    let mut i = 0usize;
    let mut delim = String::new();
    let mut quoted = false;
    while i < n {
        let c = chars[i];
        if c == '\\' {
            quoted = true;
            if i + 1 < n {
                delim.push(chars[i + 1]);
                i += 2;
            } else {
                i += 1;
            }
        } else if c == '\'' {
            quoted = true;
            i += 1;
            while i < n && chars[i] != '\'' {
                delim.push(chars[i]);
                i += 1;
            }
            if i < n {
                i += 1;
            }
        } else if c == '"' {
            quoted = true;
            i += 1;
            while i < n && chars[i] != '"' {
                if chars[i] == '\\' && i + 1 < n && matches!(chars[i + 1], '$' | '`' | '"' | '\\' | '\n') {
                    delim.push(chars[i + 1]);
                    i += 2;
                } else {
                    delim.push(chars[i]);
                    i += 1;
                }
            }
            if i < n {
                i += 1;
            }
        } else {
            delim.push(c);
            i += 1;
        }
    }
    (delim, quoted)
}

fn lex_redirect(
    chars: &[char],
    pos: &mut usize,
    fd: Option<String>,
    start: usize,
    pending: &mut Vec<(String, bool)>,
    has_error: &mut bool,
    depth: usize,
) -> RawTok {
    let n = chars.len();
    let mut heredoc = false;
    let mut strip_tabs = false;
    let op: String;
    if chars[*pos] == '<' {
        if starts_with_chars(chars, *pos, "<<<") {
            op = "<<<".to_string();
            *pos += 3;
        } else if starts_with_chars(chars, *pos, "<<-") {
            op = "<<".to_string();
            heredoc = true;
            strip_tabs = true;
            *pos += 3;
        } else if starts_with_chars(chars, *pos, "<<") {
            op = "<<".to_string();
            heredoc = true;
            *pos += 2;
        } else if starts_with_chars(chars, *pos, "<>") {
            op = "<>".to_string();
            *pos += 2;
        } else if starts_with_chars(chars, *pos, "<&") {
            op = "<&".to_string();
            *pos += 2;
        } else {
            op = "<".to_string();
            *pos += 1;
        }
    } else if starts_with_chars(chars, *pos, ">>") {
        op = ">>".to_string();
        *pos += 2;
    } else if starts_with_chars(chars, *pos, ">|") {
        op = ">|".to_string();
        *pos += 2;
    } else if starts_with_chars(chars, *pos, ">&") {
        op = ">&".to_string();
        *pos += 2;
    } else {
        op = ">".to_string();
        *pos += 1;
    }
    let mut heredoc_delim: Option<Word> = None;
    let mut heredoc_quoted = false;
    if heredoc {
        while *pos < n && (chars[*pos] == ' ' || chars[*pos] == '\t') {
            *pos += 1;
        }
        if *pos < n && chars[*pos] != '\n' {
            let w = read_word_chars(chars, pos, has_error, depth);
            let (delim, quoted) = parse_heredoc_delim(&w.text);
            if !pending.is_empty() {
                *has_error = true;
            }
            pending.push((delim, strip_tabs));
            heredoc_quoted = quoted;
            heredoc_delim = Some(w);
        } else {
            *has_error = true;
        }
    }
    let end = *pos;
    let text: String = chars[start..end.min(n)].iter().collect();
    RawTok {
        kind: TokKind::Redirect {
            op,
            fd,
            heredoc_delim,
            heredoc_quoted,
        },
        text,
        start,
        end,
    }
}

fn tokenize(chars: &[char], depth: usize) -> (Vec<RawTok>, bool) {
    let n = chars.len();
    let mut tokens: Vec<RawTok> = Vec::new();
    let mut pos = 0usize;
    let mut has_error = false;
    let mut pending: Vec<(String, bool)> = Vec::new();

    while pos < n {
        let c = chars[pos];
        if c == ' ' || c == '\t' || c == '\r' {
            pos += 1;
            continue;
        }
        if c == '\n' {
            let start = pos;
            pos += 1;
            tokens.push(RawTok {
                kind: TokKind::Op("\n".to_string()),
                text: "\n".to_string(),
                start,
                end: pos,
            });
            if !pending.is_empty() {
                let items = std::mem::take(&mut pending);
                for (delim, strip_tabs) in items {
                    let mut body = String::new();
                    loop {
                        if pos >= n {
                            has_error = true;
                            break;
                        }
                        let line_start = pos;
                        while pos < n && chars[pos] != '\n' {
                            pos += 1;
                        }
                        let line_end = pos;
                        let had_newline = pos < n && chars[pos] == '\n';
                        if had_newline {
                            pos += 1;
                        }
                        let line: String = chars[line_start..line_end].iter().collect();
                        let cmp_line = if strip_tabs {
                            line.trim_start_matches('\t')
                        } else {
                            line.as_str()
                        };
                        if cmp_line == delim {
                            break;
                        }
                        body.push_str(&line);
                        if had_newline {
                            body.push('\n');
                        } else {
                            has_error = true;
                            break;
                        }
                    }
                    tokens.push(RawTok {
                        kind: TokKind::HeredocBody(body.clone()),
                        text: body,
                        start: pos,
                        end: pos,
                    });
                }
            }
            continue;
        }
        if c == '#' {
            // A comment at a token boundary runs to the end of the line.
            while pos < n && chars[pos] != '\n' {
                pos += 1;
            }
            continue;
        }
        let start = pos;
        // Redirections with a leading file descriptor.
        if c.is_ascii_digit() {
            let mut j = pos;
            while j < n && chars[j].is_ascii_digit() {
                j += 1;
            }
            if j < n
                && (chars[j] == '<' || chars[j] == '>')
                && chars.get(j + 1) != Some(&'(')
            {
                let fd: String = chars[pos..j].iter().collect();
                pos = j;
                let tok = lex_redirect(
                    chars,
                    &mut pos,
                    Some(fd),
                    start,
                    &mut pending,
                    &mut has_error,
                    depth,
                );
                tokens.push(tok);
                continue;
            }
        }
        if c == '<' || c == '>' {
            if chars.get(pos + 1) == Some(&'(') {
                let w = read_word_chars(chars, &mut pos, &mut has_error, depth);
                let text = w.text.clone();
                tokens.push(RawTok {
                    kind: TokKind::Word(w),
                    text,
                    start,
                    end: pos,
                });
                continue;
            }
            let tok = lex_redirect(
                chars,
                &mut pos,
                None,
                start,
                &mut pending,
                &mut has_error,
                depth,
            );
            tokens.push(tok);
            continue;
        }
        if c == '&' && starts_with_chars(chars, pos, "&>>") {
            let op = "&>>".to_string();
            pos += 3;
            tokens.push(RawTok {
                kind: TokKind::Redirect {
                    op,
                    fd: None,
                    heredoc_delim: None,
                    heredoc_quoted: false,
                },
                text: "&>>".to_string(),
                start,
                end: pos,
            });
            continue;
        }
        if c == '&' && starts_with_chars(chars, pos, "&>") {
            let op = "&>".to_string();
            pos += 2;
            tokens.push(RawTok {
                kind: TokKind::Redirect {
                    op,
                    fd: None,
                    heredoc_delim: None,
                    heredoc_quoted: false,
                },
                text: "&>".to_string(),
                start,
                end: pos,
            });
            continue;
        }
        if starts_with_chars(chars, pos, "&&") || starts_with_chars(chars, pos, "||") {
            let op: String = chars[pos..pos + 2].iter().collect();
            let text = op.clone();
            pos += 2;
            tokens.push(RawTok {
                kind: TokKind::Op(op),
                text,
                start,
                end: pos,
            });
            continue;
        }
        if starts_with_chars(chars, pos, "|&") || starts_with_chars(chars, pos, ";;") {
            let op: String = chars[pos..pos + 2].iter().collect();
            let text = op.clone();
            pos += 2;
            tokens.push(RawTok {
                kind: TokKind::Op(op),
                text,
                start,
                end: pos,
            });
            continue;
        }
        if matches!(c, '|' | ';' | '&' | '(' | ')') {
            let op = c.to_string();
            pos += 1;
            tokens.push(RawTok {
                kind: TokKind::Op(op.clone()),
                text: op,
                start,
                end: pos,
            });
            continue;
        }
        if (c == '{' || c == '}') && {
            let next_ok = pos + 1 >= n
                || matches!(chars[pos + 1], ' ' | '\t' | '\r' | '\n' | ';' | '&' | '|' | ')' | '}');
            let prev_ok = pos == 0
                || matches!(chars[pos - 1], ' ' | '\t' | '\r' | '\n' | ';' | '&' | '|' | '(' | ')' | '{');
            next_ok && prev_ok
        } {
            let op = c.to_string();
            pos += 1;
            tokens.push(RawTok {
                kind: TokKind::Op(op.clone()),
                text: op,
                start,
                end: pos,
            });
            continue;
        }
        let w = read_word_chars(chars, &mut pos, &mut has_error, depth);
        let text = w.text.clone();
        tokens.push(RawTok {
            kind: TokKind::Word(w),
            text,
            start,
            end: pos,
        });
    }
    if !pending.is_empty() {
        has_error = true;
    }
    (tokens, has_error)
}

/// Every outermost `$(...)`, `` `...` ``, `<(...)`, and `>(...)` in `src`.
///
/// Tracks double-quote state properly so an apostrophe inside `"..."` never
/// hides a substitution. When `in_heredoc` is true (unquoted heredoc body),
/// single and double quotes are treated as literal characters.
///
/// Returns `(raw_texts, inner_scripts, has_error)`.
fn scan_substitutions_inner(
    src: &str,
    in_heredoc: bool,
    depth: usize,
) -> (Vec<String>, Vec<String>, bool) {
    scan_substitutions_ctx(src, in_heredoc, false, false, depth)
}

fn scan_substitutions_ctx(
    src: &str,
    in_heredoc: bool,
    initial_dquote: bool,
    dquote_brace: bool,
    depth: usize,
) -> (Vec<String>, Vec<String>, bool) {
    if depth > MAX_PARSE_DEPTH {
        return (Vec::new(), Vec::new(), true);
    }
    let chars: Vec<char> = src.chars().collect();
    let n = chars.len();
    let mut raws = Vec::new();
    let mut inners = Vec::new();
    let mut has_error = false;
    let mut in_dquote = initial_dquote;
    let mut i = 0usize;
    while i < n {
        let c = chars[i];
        if c == '\\' {
            if in_heredoc || in_dquote || dquote_brace {
                if i + 1 < n
                    && (matches!(chars[i + 1], '$' | '`' | '\\')
                        || ((in_dquote || dquote_brace) && chars[i + 1] == '"'))
                {
                    i += 2;
                    continue;
                }
                i += 1;
                continue;
            }
            i += 1;
            if i < n {
                i += 1;
            }
            continue;
        }
        if !in_heredoc && !in_dquote && !dquote_brace && c == '\'' {
            i += 1;
            while i < n && chars[i] != '\'' {
                i += 1;
            }
            if i < n {
                i += 1;
            } else {
                has_error = true;
            }
            continue;
        }
        if !in_heredoc && c == '"' {
            if !dquote_brace {
                in_dquote = !in_dquote;
            }
            i += 1;
            continue;
        }
        if !in_heredoc && c == '$' && chars.get(i + 1) == Some(&'{') {
            match match_brace_chars(&chars, i + 1, depth) {
                Some(end) => {
                    let body: String = chars[i + 2..end - 1].iter().collect();
                    let (sub_raws, sub_inners, sub_err) = scan_substitutions_ctx(
                        &body,
                        false,
                        in_dquote || dquote_brace,
                        in_dquote || dquote_brace,
                        depth + 1,
                    );
                    raws.extend(sub_raws);
                    inners.extend(sub_inners);
                    if sub_err {
                        has_error = true;
                    }
                    i = end;
                    continue;
                }
                None => {
                    has_error = true;
                    i += 2;
                    continue;
                }
            }
        }
        if c == '$' && chars.get(i + 1) == Some(&'(') {
            if chars.get(i + 2) == Some(&'(') {
                match match_paren_chars(&chars, i + 1, depth) {
                    Some(end) => {
                        if match_paren_chars(&chars, i + 2, depth) == Some(end - 1) {
                            // Arithmetic expansion `$((...))`: keep scanning inside
                            // for nested command substitutions.
                            i += 3;
                            continue;
                        }
                        let raw: String = chars[i..end].iter().collect();
                        let inner: String = chars[i + 2..end - 1].iter().collect();
                        raws.push(raw);
                        inners.push(inner);
                        i = end;
                        continue;
                    }
                    None => {
                        has_error = true;
                        i += 2;
                        continue;
                    }
                }
            }
            match match_paren_chars(&chars, i + 1, depth) {
                Some(end) => {
                    let raw: String = chars[i..end].iter().collect();
                    let inner: String = chars[i + 2..end - 1].iter().collect();
                    raws.push(raw);
                    inners.push(inner);
                    i = end;
                    continue;
                }
                None => {
                    has_error = true;
                    i += 2;
                    continue;
                }
            }
        }
        if c == '`' {
            match find_backtick_end(&chars, i) {
                Some(end) => {
                    let raw: String = chars[i..end].iter().collect();
                    let body: String = chars[i + 1..end - 1].iter().collect();
                    let inner = unescape_backtick(&body, in_dquote);
                    raws.push(raw);
                    inners.push(inner);
                    i = end;
                    continue;
                }
                None => {
                    has_error = true;
                    i += 1;
                    continue;
                }
            }
        }
        if !in_dquote && !dquote_brace && !in_heredoc && (c == '<' || c == '>') && chars.get(i + 1) == Some(&'(') {
            match match_paren_chars(&chars, i + 1, depth) {
                Some(end) => {
                    let raw: String = chars[i..end].iter().collect();
                    let inner: String = chars[i + 2..end - 1].iter().collect();
                    raws.push(raw);
                    inners.push(inner);
                    i = end;
                    continue;
                }
                None => {
                    has_error = true;
                    i += 2;
                    continue;
                }
            }
        }
        i += 1;
    }
    (raws, inners, has_error)
}

struct Parser<'a> {
    chars: &'a [char],
    tokens: Vec<RawTok>,
    pos: usize,
    has_error: bool,
    depth: usize,
}

impl<'a> Parser<'a> {
    fn peek(&self) -> Option<&RawTok> {
        self.tokens.get(self.pos)
    }

    fn peek_n(&self, n: usize) -> Option<&RawTok> {
        self.tokens.get(self.pos + n)
    }

    fn is_op_tok(tok: &RawTok, s: &str) -> bool {
        matches!(&tok.kind, TokKind::Op(op) if op == s)
    }

    fn is_word_tok(tok: &RawTok, s: &str) -> bool {
        match &tok.kind {
            TokKind::Word(w) => w.text == s,
            _ => false,
        }
    }

    fn prev_is_term(&self) -> bool {
        if self.pos == 0 {
            return true;
        }
        let mut i = self.pos;
        while i > 0 {
            i -= 1;
            match &self.tokens[i].kind {
                TokKind::HeredocBody(_) => continue,
                TokKind::Op(op) => {
                    return matches!(
                        op.as_str(),
                        ";" | "&" | "\n" | "&&" | "||" | "|" | "|&" | "{" | "(" | ";;"
                    );
                }
                _ => return false,
            }
        }
        true
    }

    fn slice(&self, start: usize, end: usize) -> String {
        let n = self.chars.len();
        let a = start.min(n);
        let b = end.min(n).max(a);
        self.chars[a..b].iter().collect()
    }

    fn parse_subst_inners(&mut self, src: &str, in_heredoc: bool) -> (Vec<String>, Vec<Stmt>) {
        if !src.contains("$(")
            && !src.contains('`')
            && (in_heredoc || (!src.contains("<(") && !src.contains(">(")))
        {
            return (Vec::new(), Vec::new());
        }
        if self.depth >= MAX_PARSE_DEPTH {
            self.has_error = true;
            return (Vec::new(), Vec::new());
        }
        let (raws, inners, err) = scan_substitutions_inner(src, in_heredoc, self.depth);
        if err {
            self.has_error = true;
        }
        let mut sub_stmts = Vec::new();
        for inner in inners {
            let prog = parse_with_depth(&inner, self.depth + 1);
            if prog.has_error {
                self.has_error = true;
            }
            if !matches!(prog.root, Stmt::Empty) {
                sub_stmts.push(prog.root);
            }
        }
        (raws, sub_stmts)
    }

    fn consume_redirect(&mut self) -> Option<RedirectEntry> {
        let tok = self.peek()?.clone();
        let (op, fd, heredoc_delim, heredoc_quoted) = match tok.kind {
            TokKind::Redirect {
                op,
                fd,
                heredoc_delim,
                heredoc_quoted,
            } => (op, fd, heredoc_delim, heredoc_quoted),
            _ => return None,
        };
        let _ = fd;
        self.pos += 1;
        if let Some(delim) = heredoc_delim {
            return Some(RedirectEntry::plain(
                Redirect {
                    op,
                    dest: Some(delim),
                    heredoc: None,
                },
                heredoc_quoted,
                Vec::new(),
            ));
        }
        let dest = if let Some(next) = self.peek() {
            if let TokKind::Word(w) = &next.kind {
                let w = w.clone();
                self.pos += 1;
                Some(w)
            } else if matches!(
                op.as_str(),
                ">" | ">>" | "&>" | "&>>" | ">&" | ">|" | "<>"
            ) && matches!(&next.kind, TokKind::Redirect { op: nop, .. } if nop == "<")
            {
                // Match tree-sitter-bash error recovery for malformed `> < /path`
                // (e.g. HTML fragments like `></h2>`), while preserving `has_error`.
                self.has_error = true;
                self.pos += 1;
                if let Some(after) = self.peek() {
                    if let TokKind::Word(w) = &after.kind {
                        let w = w.clone();
                        self.pos += 1;
                        Some(w)
                    } else {
                        None
                    }
                } else {
                    None
                }
            } else {
                None
            }
        } else {
            None
        };
        if dest.is_none() {
            self.has_error = true;
        }
        let sub_stmts = if let Some(ref w) = dest {
            self.parse_subst_inners(&w.text, false).1
        } else {
            Vec::new()
        };
        let heredoc = if op == "<<<" {
            dest.as_ref().and_then(|w| w.literal())
        } else {
            None
        };
        Some(RedirectEntry::plain(
            Redirect { op, dest, heredoc },
            false,
            sub_stmts,
        ))
    }

    fn parse_sequence(&mut self, stop_ops: &[&str], stop_words: &[&str]) -> Vec<Stmt> {
        let mut stmts: Vec<Stmt> = Vec::new();
        let mut seen_any = false;
        let mut need_sep = false;
        let mut after_list_op = false;
        let mut after_sep = false;
        let mut at_line_start = true;
        loop {
            // Separators and heredoc bodies (check stop_ops BEFORE skipping `;;`).
            loop {
                let Some(tok) = self.peek() else { break };
                if let TokKind::Op(op) = &tok.kind {
                    if stop_ops.contains(&op.as_str()) {
                        break;
                    }
                }
                match &tok.kind {
                    TokKind::Op(op) if matches!(op.as_str(), ";" | "\n" | "&" | ";;") => {
                        let op = op.clone();
                        self.pos += 1;
                        if op == ";;" {
                            self.has_error = true;
                        } else if op == "\n" {
                            at_line_start = true;
                            after_sep = false;
                        } else {
                            if (!seen_any && !after_list_op)
                                || after_list_op
                                || after_sep
                                || at_line_start
                            {
                                self.has_error = true;
                            }
                            after_sep = true;
                        }
                        need_sep = false;
                        continue;
                    }
                    TokKind::HeredocBody(body) => {
                        let body = body.clone();
                        self.pos += 1;
                        if let Some((quoted, redir_subs)) = attach_heredoc_fifo(&mut stmts, body.clone()) {
                            if !quoted {
                                let (_, subs) = self.parse_subst_inners(&body, true);
                                redir_subs.extend(subs);
                            }
                        }
                        continue;
                    }
                    _ => break,
                }
            }
            let Some(tok) = self.peek() else { break };
            if let TokKind::Op(op) = &tok.kind {
                if stop_ops.contains(&op.as_str()) {
                    break;
                }
            }
            if stop_words.iter().any(|w| Self::is_word_tok(tok, w)) {
                break;
            }
            if Self::is_op_tok(tok, "&&") || Self::is_op_tok(tok, "||") {
                self.has_error = true;
                self.pos += 1;
                need_sep = false;
                after_list_op = true;
                after_sep = false;
                at_line_start = false;
                continue;
            }
            if need_sep {
                self.has_error = true;
            }
            let before = self.pos;
            let item = self.parse_pipeline();
            if !matches!(item, Stmt::Empty) {
                stmts.push(item);
                seen_any = true;
                need_sep = true;
                after_list_op = false;
                after_sep = false;
                at_line_start = false;
            }
            if self.pos == before {
                // Guarantee progress on malformed input.
                self.pos += 1;
                self.has_error = true;
            }
            if let Some(tok) = self.peek() {
                if Self::is_op_tok(tok, "&&") || Self::is_op_tok(tok, "||") {
                    if !seen_any || after_list_op {
                        self.has_error = true;
                    }
                    self.pos += 1;
                    need_sep = false;
                    after_list_op = true;
                    after_sep = false;
                    at_line_start = false;
                    continue;
                }
            }
        }
        if after_list_op {
            self.has_error = true;
        }
        stmts
    }

    fn parse_pipeline(&mut self) -> Stmt {
        let mut negated = false;
        while let Some(tok) = self.peek() {
            if Self::is_word_tok(tok, "!") {
                negated = true;
                self.pos += 1;
            } else {
                break;
            }
        }
        let first = self.parse_stage();
        let mut stages = Vec::new();
        let first_empty = matches!(first, Stmt::Empty);
        if !first_empty {
            stages.push(first);
        }
        let mut saw_pipe = false;
        while let Some(tok) = self.peek() {
            if Self::is_op_tok(tok, "|") || Self::is_op_tok(tok, "|&") {
                saw_pipe = true;
                if stages.is_empty() {
                    self.has_error = true;
                }
                self.pos += 1;
                while let Some(t) = self.peek() {
                    if Self::is_op_tok(t, "\n") {
                        self.pos += 1;
                    } else {
                        break;
                    }
                }
                let next = self.parse_stage();
                if matches!(next, Stmt::Empty) {
                    self.has_error = true;
                } else {
                    stages.push(next);
                }
            } else {
                break;
            }
        }
        if negated && !saw_pipe && first_empty {
            self.has_error = true;
        }
        if stages.is_empty() {
            Stmt::Empty
        } else if stages.len() == 1 {
            stages.pop().unwrap_or(Stmt::Empty)
        } else {
            Stmt::Pipeline(stages)
        }
    }

    fn parse_stage(&mut self) -> Stmt {
        let mut prefix_redirects: Vec<RedirectEntry> = Vec::new();
        while let Some(tok) = self.peek() {
            if matches!(tok.kind, TokKind::Redirect { .. }) {
                if let Some(r) = self.consume_redirect() {
                    prefix_redirects.push(r);
                }
            } else {
                break;
            }
        }
        let mut stmt = self.parse_stage_core();
        let mut trailing: Vec<RedirectEntry> = Vec::new();
        while let Some(tok) = self.peek() {
            if matches!(tok.kind, TokKind::Redirect { .. }) {
                if let Some(r) = self.consume_redirect() {
                    trailing.push(r);
                }
            } else {
                break;
            }
        }
        if !prefix_redirects.is_empty() || !trailing.is_empty() {
            match &mut stmt {
                Stmt::Simple(data) => {
                    let mut combined = prefix_redirects;
                    combined.append(&mut data.redirects);
                    combined.extend(trailing);
                    data.redirects = combined;
                }
                Stmt::Redirected { redirects, .. } => {
                    let mut combined = prefix_redirects;
                    combined.append(redirects);
                    combined.extend(trailing);
                    *redirects = combined;
                }
                _ => {
                    let mut rs = prefix_redirects;
                    rs.extend(trailing);
                    stmt = Stmt::Redirected {
                        inner: Box::new(stmt),
                        redirects: rs,
                    };
                }
            }
        }
        stmt
    }

    fn parse_stage_core(&mut self) -> Stmt {
        let Some(tok) = self.peek().cloned() else {
            return Stmt::Empty;
        };
        // Function definition: `NAME () body`
        if let TokKind::Word(ref w) = tok.kind {
            if let (Some(t1), Some(t2)) = (self.peek_n(1), self.peek_n(2)) {
                if Self::is_op_tok(t1, "(") && Self::is_op_tok(t2, ")") {
                    if self.depth >= MAX_PARSE_DEPTH {
                        self.has_error = true;
                        self.pos += 3;
                        return Stmt::Empty;
                    }
                    let name = w.text.trim().to_string();
                    let start = tok.start;
                    self.pos += 3;
                    while let Some(t) = self.peek() {
                        if Self::is_op_tok(t, "\n") || Self::is_op_tok(t, ";") {
                            self.pos += 1;
                        } else {
                            break;
                        }
                    }
                    self.depth += 1;
                    let body = self.parse_stage_core();
                    self.depth -= 1;
                    if !matches!(body, Stmt::Compound { .. }) {
                        self.has_error = true;
                    }
                    let end = self
                        .tokens
                        .get(self.pos.saturating_sub(1))
                        .map(|t| t.end)
                        .unwrap_or(start);
                    let text = self.slice(start, end);
                    return Stmt::FunctionDef {
                        name,
                        body: Box::new(body),
                        text,
                    };
                }
            }
            if w.text == "function" {
                if let Some(t1) = self.peek_n(1).cloned() {
                    if let TokKind::Word(ref fname) = t1.kind {
                        if self.depth >= MAX_PARSE_DEPTH {
                            self.has_error = true;
                            self.pos += 2;
                            return Stmt::Empty;
                        }
                        let name = fname.text.trim().to_string();
                        let start = tok.start;
                        self.pos += 2;
                        if let (Some(p1), Some(p2)) = (self.peek(), self.peek_n(1)) {
                            if Self::is_op_tok(p1, "(") && Self::is_op_tok(p2, ")") {
                                self.pos += 2;
                            }
                        }
                        while let Some(t) = self.peek() {
                            if Self::is_op_tok(t, "\n") || Self::is_op_tok(t, ";") {
                                self.pos += 1;
                            } else {
                                break;
                            }
                        }
                        self.depth += 1;
                        let body = self.parse_stage_core();
                        self.depth -= 1;
                        if !matches!(body, Stmt::Compound { .. }) {
                            self.has_error = true;
                        }
                        let end = self
                            .tokens
                            .get(self.pos.saturating_sub(1))
                            .map(|t| t.end)
                            .unwrap_or(start);
                        let text = self.slice(start, end);
                        return Stmt::FunctionDef {
                            name,
                            body: Box::new(body),
                            text,
                        };
                    }
                }
                self.has_error = true;
            }
        }
        match &tok.kind {
            TokKind::Op(op) if op == "(" => {
                if self.depth >= MAX_PARSE_DEPTH {
                    self.has_error = true;
                    self.pos += 1;
                    return Stmt::Empty;
                }
                self.pos += 1;
                self.depth += 1;
                let inner = self.parse_sequence(&[")"], &[]);
                self.depth -= 1;
                if inner.is_empty() {
                    self.has_error = true;
                }
                if let Some(t) = self.peek() {
                    if Self::is_op_tok(t, ")") {
                        self.pos += 1;
                    } else {
                        self.has_error = true;
                    }
                } else {
                    self.has_error = true;
                }
                Stmt::Compound {
                    kind: "subshell",
                    children: vec![Stmt::List(inner)],
                    sub_stmts: Vec::new(),
                }
            }
            TokKind::Op(op) if op == "{" => {
                if self.depth >= MAX_PARSE_DEPTH {
                    self.has_error = true;
                    self.pos += 1;
                    return Stmt::Empty;
                }
                self.pos += 1;
                self.depth += 1;
                let inner = self.parse_sequence(&["}"], &[]);
                self.depth -= 1;
                if inner.is_empty() {
                    self.has_error = true;
                }
                if let Some(t) = self.peek() {
                    if Self::is_op_tok(t, "}") {
                        if !self.prev_is_term() {
                            self.has_error = true;
                        }
                        self.pos += 1;
                    } else {
                        self.has_error = true;
                    }
                } else {
                    self.has_error = true;
                }
                Stmt::Compound {
                    kind: "block",
                    children: vec![Stmt::List(inner)],
                    sub_stmts: Vec::new(),
                }
            }
            TokKind::Word(w) if w.text == "for" || w.text == "select" => self.parse_for(),
            TokKind::Word(w) if w.text == "case" => self.parse_case(),
            TokKind::Word(w) if w.text == "while" || w.text == "until" => self.parse_while_like(),
            TokKind::Word(w) if w.text == "if" => self.parse_if_like(),
            TokKind::Word(w)
                if matches!(w.text.as_str(), "do" | "then" | "else" | "elif") =>
            {
                self.has_error = true;
                if self.depth >= MAX_PARSE_DEPTH {
                    self.pos += 1;
                    return Stmt::Empty;
                }
                self.pos += 1;
                self.depth += 1;
                let inner = self.parse_sequence(&[], &["done", "fi", "else", "elif"]);
                self.depth -= 1;
                Stmt::Compound {
                    kind: "clause",
                    children: vec![Stmt::List(inner)],
                    sub_stmts: Vec::new(),
                }
            }
            TokKind::Word(w) if matches!(w.text.as_str(), "done" | "fi" | "esac" | "in") => {
                self.has_error = true;
                self.pos += 1;
                Stmt::Empty
            }
            _ => self.parse_simple(),
        }
    }

    fn parse_for(&mut self) -> Stmt {
        if self.depth >= MAX_PARSE_DEPTH {
            self.has_error = true;
            self.pos += 1;
            return Stmt::Empty;
        }
        self.pos += 1; // for / select
        let mut sub_stmts = Vec::new();
        let mut saw_do = false;
        let mut saw_header_word = false;
        while let Some(t) = self.peek().cloned() {
            if Self::is_word_tok(&t, "do") {
                if !self.prev_is_term() {
                    self.has_error = true;
                }
                self.pos += 1;
                saw_do = true;
                break;
            }
            if Self::is_op_tok(&t, "{") || Self::is_op_tok(&t, "}") {
                break;
            }
            match &t.kind {
                TokKind::Word(w) => {
                    if !saw_header_word && !is_ident(&w.text) {
                        self.has_error = true;
                    }
                    saw_header_word = true;
                    let (_, subs) = self.parse_subst_inners(&w.text, false);
                    sub_stmts.extend(subs);
                }
                TokKind::Op(op) if matches!(op.as_str(), ";" | "\n") => {}
                _ => {
                    self.has_error = true;
                }
            }
            self.pos += 1;
        }
        if !saw_do || !saw_header_word {
            self.has_error = true;
        }
        self.depth += 1;
        let body = self.parse_sequence(&[], &["done"]);
        self.depth -= 1;
        if body.is_empty() {
            self.has_error = true;
        }
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "done") {
                if !self.prev_is_term() {
                    self.has_error = true;
                }
                self.pos += 1;
            } else {
                self.has_error = true;
            }
        } else {
            self.has_error = true;
        }
        Stmt::Compound {
            kind: "do_group",
            children: vec![Stmt::List(body)],
            sub_stmts,
        }
    }

    fn parse_case(&mut self) -> Stmt {
        if self.depth >= MAX_PARSE_DEPTH {
            self.has_error = true;
            self.pos += 1;
            return Stmt::Empty;
        }
        self.pos += 1; // case
        let mut sub_stmts = Vec::new();
        let mut children = Vec::new();
        if let Some(word_tok) = self.peek().cloned() {
            if let TokKind::Word(w) = &word_tok.kind {
                let (_, subs) = self.parse_subst_inners(&w.text, false);
                sub_stmts.extend(subs);
                self.pos += 1;
            } else {
                self.has_error = true;
            }
        } else {
            self.has_error = true;
        }
        while let Some(t) = self.peek() {
            if Self::is_op_tok(t, "\n") {
                self.pos += 1;
            } else {
                break;
            }
        }
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "in") {
                self.pos += 1;
            } else {
                self.has_error = true;
            }
        } else {
            self.has_error = true;
        }
        let mut saw_esac = false;
        let mut has_arms = false;
        self.depth += 1;
        loop {
            while let Some(t) = self.peek().cloned() {
                match &t.kind {
                    TokKind::Op(op) if matches!(op.as_str(), "\n" | ";") => {
                        self.pos += 1;
                    }
                    TokKind::HeredocBody(body) => {
                        self.pos += 1;
                        if let Some((quoted, redir_subs)) = attach_heredoc_fifo(&mut children, body.clone()) {
                            if !quoted {
                                let (_, subs) = self.parse_subst_inners(&body, true);
                                redir_subs.extend(subs);
                            }
                        }
                    }
                    _ => break,
                }
            }
            let Some(t) = self.peek() else {
                break;
            };
            if Self::is_word_tok(t, "esac") {
                if has_arms && !self.prev_is_term() {
                    self.has_error = true;
                }
                self.pos += 1;
                saw_esac = true;
                break;
            }
            if Self::is_op_tok(t, "(") {
                self.pos += 1;
            }
            let mut saw_rparen = false;
            let mut saw_pat = false;
            let mut last_was_pipe = false;
            while let Some(pt) = self.peek().cloned() {
                if Self::is_op_tok(&pt, ")") {
                    if !saw_pat || last_was_pipe {
                        self.has_error = true;
                    }
                    self.pos += 1;
                    saw_rparen = true;
                    break;
                }
                if Self::is_op_tok(&pt, "|") {
                    if !saw_pat || last_was_pipe {
                        self.has_error = true;
                    }
                    last_was_pipe = true;
                    self.pos += 1;
                    continue;
                }
                if let TokKind::Word(w) = &pt.kind {
                    saw_pat = true;
                    last_was_pipe = false;
                    let (_, subs) = self.parse_subst_inners(&w.text, false);
                    sub_stmts.extend(subs);
                    self.pos += 1;
                } else {
                    self.has_error = true;
                    break;
                }
            }
            if !saw_rparen {
                self.has_error = true;
                break;
            }
            let arm = self.parse_sequence(&[";;"], &["esac"]);
            children.push(Stmt::List(arm));
            has_arms = true;
            if let Some(after) = self.peek() {
                if Self::is_op_tok(after, ";;") {
                    self.pos += 1;
                }
            }
        }
        self.depth -= 1;
        if !saw_esac {
            self.has_error = true;
        }
        Stmt::Compound {
            kind: "case",
            children,
            sub_stmts,
        }
    }

    fn parse_while_like(&mut self) -> Stmt {
        if self.depth >= MAX_PARSE_DEPTH {
            self.has_error = true;
            self.pos += 1;
            return Stmt::Empty;
        }
        self.pos += 1; // while/until
        self.depth += 1;
        let cond = self.parse_sequence(&[], &["do"]);
        if cond.is_empty() {
            self.has_error = true;
        }
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "do") {
                if !self.prev_is_term() {
                    self.has_error = true;
                }
                self.pos += 1;
            } else {
                self.has_error = true;
            }
        } else {
            self.has_error = true;
        }
        let body = self.parse_sequence(&[], &["done"]);
        self.depth -= 1;
        if body.is_empty() {
            self.has_error = true;
        }
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "done") {
                if !self.prev_is_term() {
                    self.has_error = true;
                }
                self.pos += 1;
            } else {
                self.has_error = true;
            }
        } else {
            self.has_error = true;
        }
        Stmt::Compound {
            kind: "loop",
            children: vec![Stmt::List(cond), Stmt::List(body)],
            sub_stmts: Vec::new(),
        }
    }

    fn parse_if_like(&mut self) -> Stmt {
        if self.depth >= MAX_PARSE_DEPTH {
            self.has_error = true;
            self.pos += 1;
            return Stmt::Empty;
        }
        self.pos += 1; // if
        let mut children: Vec<Stmt> = Vec::new();
        self.depth += 1;
        loop {
            let cond = self.parse_sequence(&[], &["then", "fi", "else", "elif"]);
            if cond.is_empty() {
                self.has_error = true;
            }
            children.push(Stmt::List(cond));
            let Some(t) = self.peek() else {
                self.has_error = true;
                break;
            };
            if Self::is_word_tok(t, "then") {
                if !self.prev_is_term() {
                    self.has_error = true;
                }
                self.pos += 1;
                let body = self.parse_sequence(&[], &["fi", "else", "elif"]);
                if body.is_empty() {
                    self.has_error = true;
                }
                children.push(Stmt::List(body));
                if let Some(t2) = self.peek() {
                    if Self::is_word_tok(t2, "fi") {
                        if !self.prev_is_term() {
                            self.has_error = true;
                        }
                        self.pos += 1;
                        break;
                    } else if Self::is_word_tok(t2, "else") {
                        if !self.prev_is_term() {
                            self.has_error = true;
                        }
                        self.pos += 1;
                        let else_body = self.parse_sequence(&[], &["fi"]);
                        if else_body.is_empty() {
                            self.has_error = true;
                        }
                        children.push(Stmt::List(else_body));
                        if let Some(t3) = self.peek() {
                            if Self::is_word_tok(t3, "fi") {
                                if !self.prev_is_term() {
                                    self.has_error = true;
                                }
                                self.pos += 1;
                            } else {
                                self.has_error = true;
                            }
                        } else {
                            self.has_error = true;
                        }
                        break;
                    } else if Self::is_word_tok(t2, "elif") {
                        if !self.prev_is_term() {
                            self.has_error = true;
                        }
                        self.pos += 1;
                        continue;
                    } else {
                        self.has_error = true;
                        break;
                    }
                } else {
                    self.has_error = true;
                    break;
                }
            } else if Self::is_word_tok(t, "fi") {
                self.has_error = true;
                self.pos += 1;
                break;
            } else {
                self.has_error = true;
                break;
            }
        }
        self.depth -= 1;
        Stmt::Compound {
            kind: "if",
            children,
            sub_stmts: Vec::new(),
        }
    }

    fn parse_simple(&mut self) -> Stmt {
        let mut words: Vec<Word> = Vec::new();
        let mut redirects: Vec<RedirectEntry> = Vec::new();
        let start = self.peek().map(|t| t.start).unwrap_or(0);
        let mut end = start;
        while let Some(tok) = self.peek() {
            match &tok.kind {
                TokKind::Word(w) => {
                    words.push(w.clone());
                    end = tok.end;
                    self.pos += 1;
                }
                TokKind::Redirect { .. } => {
                    let end_pos = tok.end;
                    if let Some(r) = self.consume_redirect() {
                        redirects.push(r);
                    }
                    end = self
                        .peek()
                        .map(|t| t.start)
                        .filter(|s| *s >= end_pos)
                        .unwrap_or(end_pos);
                    if let Some(prev) = self.tokens.get(self.pos.saturating_sub(1)) {
                        if prev.start >= start && prev.end >= end {
                            end = prev.end;
                        }
                    }
                }
                TokKind::Op(_) | TokKind::HeredocBody(_) => break,
            }
        }
        let text = self.slice(start, end);
        let mut substitutions = Vec::new();
        let mut sub_stmts = Vec::new();
        for w in &words {
            let (raws, subs) = self.parse_subst_inners(&w.text, false);
            substitutions.extend(raws);
            sub_stmts.extend(subs);
        }
        let mut idx = 0usize;
        while idx < words.len() && is_assignment_word(&words[idx].text) {
            idx += 1;
        }
        let assignments = words[..idx].to_vec();
        let (name, args) = if idx < words.len() {
            (Some(words[idx].clone()), words[idx + 1..].to_vec())
        } else {
            (None, Vec::new())
        };
        if name.as_ref().map(|w| w.text.as_str()) == Some("[")
            && args.last().map(|w| w.text.as_str()) != Some("]")
        {
            self.has_error = true;
        }
        if name.as_ref().map(|w| w.text.as_str()) == Some("[[") {
            let closed_here = args.iter().any(|w| w.text == "]]");
            let closed_later = !closed_here
                && self.tokens[self.pos..]
                    .iter()
                    .take_while(|t| {
                        !matches!(&t.kind, TokKind::Op(op) if matches!(op.as_str(), ";" | "\n"))
                    })
                    .any(|t| matches!(&t.kind, TokKind::Word(w) if w.text == "]]"));
            if !closed_here && !closed_later {
                self.has_error = true;
            }
        }
        if name.is_none()
            && args.is_empty()
            && redirects.is_empty()
            && assignments.is_empty()
            && sub_stmts.is_empty()
        {
            return Stmt::Empty;
        }
        Stmt::Simple(SimpleData {
            name,
            args,
            assignments,
            redirects,
            text,
            substitutions,
            sub_stmts,
        })
    }
}

fn is_ident(text: &str) -> bool {
    let mut chars = text.chars();
    let Some(first) = chars.next() else { return false };
    if !(first.is_ascii_alphabetic() || first == '_') {
        return false;
    }
    chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn is_assignment_word(text: &str) -> bool {
    let mut chars = text.chars();
    let Some(first) = chars.next() else { return false };
    if !(first.is_ascii_alphabetic() || first == '_') {
        return false;
    }
    for c in chars {
        if c == '=' {
            return true;
        }
        if !(c.is_ascii_alphanumeric() || c == '_') {
            return false;
        }
    }
    false
}

/// Attach one heredoc body to the first pending `<<` / `<<-` redirect in
/// source (FIFO) order. Returns `(heredoc_quoted, &mut redirect.sub_stmts)` if
/// attached.
fn attach_heredoc_in_stmt<'a>(
    stmt: &'a mut Stmt,
    body: &str,
) -> Option<(bool, &'a mut Vec<Stmt>)> {
    match stmt {
        Stmt::Simple(data) => {
            let idx = data.redirects.iter().position(|r| {
                (r.redirect.op == "<<" || r.redirect.op == "<<-") && r.redirect.heredoc.is_none()
            })?;
            let r = &mut data.redirects[idx];
            r.redirect.heredoc = Some(body.to_string());
            Some((r.heredoc_quoted, &mut r.sub_stmts))
        }
        Stmt::Redirected { inner, redirects } => {
            if stmt_has_pending_heredoc(inner) {
                return attach_heredoc_in_stmt(inner, body);
            }
            let idx = redirects.iter().position(|r| {
                (r.redirect.op == "<<" || r.redirect.op == "<<-") && r.redirect.heredoc.is_none()
            })?;
            let r = &mut redirects[idx];
            r.redirect.heredoc = Some(body.to_string());
            Some((r.heredoc_quoted, &mut r.sub_stmts))
        }
        Stmt::Pipeline(stages) | Stmt::List(stages) | Stmt::Compound { children: stages, .. } => {
            let idx = stages.iter().position(stmt_has_pending_heredoc)?;
            attach_heredoc_in_stmt(&mut stages[idx], body)
        }
        Stmt::FunctionDef { body: inner, .. } => attach_heredoc_in_stmt(inner, body),
        Stmt::Empty => None,
    }
}

fn stmt_has_pending_heredoc(stmt: &Stmt) -> bool {
    match stmt {
        Stmt::Simple(data) => data
            .redirects
            .iter()
            .any(|r| (r.redirect.op == "<<" || r.redirect.op == "<<-") && r.redirect.heredoc.is_none()),
        Stmt::Redirected { inner, redirects } => {
            stmt_has_pending_heredoc(inner)
                || redirects.iter().any(|r| {
                    (r.redirect.op == "<<" || r.redirect.op == "<<-") && r.redirect.heredoc.is_none()
                })
        }
        Stmt::Pipeline(stages) | Stmt::List(stages) | Stmt::Compound { children: stages, .. } => {
            stages.iter().any(stmt_has_pending_heredoc)
        }
        Stmt::FunctionDef { body, .. } => stmt_has_pending_heredoc(body),
        Stmt::Empty => false,
    }
}

fn attach_heredoc_fifo<'a>(
    stmts: &'a mut [Stmt],
    body: String,
) -> Option<(bool, &'a mut Vec<Stmt>)> {
    let idx = stmts.iter().position(stmt_has_pending_heredoc)?;
    attach_heredoc_in_stmt(&mut stmts[idx], &body)
}

fn parse_with_depth(source: &str, depth: usize) -> Program {
    if depth > MAX_PARSE_DEPTH {
        return Program {
            source: source.to_string(),
            has_error: true,
            root: Stmt::Empty,
        };
    }
    let chars: Vec<char> = source.chars().collect();
    let (tokens, mut has_error) = tokenize(&chars, depth);
    let mut parser = Parser {
        chars: &chars,
        tokens,
        pos: 0,
        has_error: false,
        depth,
    };
    let stmts = parser.parse_sequence(&[], &[]);
    has_error = has_error || parser.has_error;
    let root = if stmts.len() == 1 {
        stmts.into_iter().next().unwrap_or(Stmt::Empty)
    } else {
        Stmt::List(stmts)
    };
    Program {
        source: source.to_string(),
        has_error,
        root,
    }
}

pub fn parse(source: &str) -> Program {
    parse_with_depth(source, 0)
}

fn is_cd_to(command: &Command) -> Option<String> {
    let name = command.name.as_ref()?;
    let lit = name.literal()?;
    if lit != "cd" {
        return None;
    }
    let first = command.args.first()?;
    first.literal()
}

fn normalise_cd(cwd: Option<&str>, target: &str) -> String {
    if target == "~" || target.starts_with("~/") {
        return pathutil::normpath(&pathutil::expanduser(target));
    }
    if target.starts_with('/') {
        return pathutil::normpath(target);
    }
    let base = cwd.unwrap_or(".");
    pathutil::normpath(&pathutil::join(base, target))
}

fn build_command(data: &SimpleData, cwd: Option<String>, redirects: Vec<Redirect>) -> Command {
    Command {
        name: data.name.clone(),
        args: data.args.clone(),
        redirects,
        text: data.text.clone(),
        cwd,
        substitutions: data.substitutions.clone(),
    }
}

fn append_pending(mut cmds: Vec<Command>, pending: Option<Vec<Redirect>>) -> Vec<Command> {
    if let Some(rs) = pending {
        if !rs.is_empty() {
            if let Some(last) = cmds.last_mut() {
                last.redirects.extend(rs);
            } else {
                cmds.push(Command {
                    name: None,
                    args: Vec::new(),
                    redirects: rs,
                    text: String::new(),
                    cwd: None,
                    substitutions: Vec::new(),
                });
            }
        }
    }
    cmds
}

fn walk_stmt(stmt: &Stmt, cwd: Option<String>, pending: Option<Vec<Redirect>>) -> Vec<Command> {
    match stmt {
        Stmt::Empty => Vec::new(),
        Stmt::Simple(data) => {
            let mut redirects: Vec<Redirect> =
                data.redirects.iter().map(|r| r.redirect.clone()).collect();
            if let Some(rs) = pending {
                redirects.extend(rs);
            }
            let mut out = Vec::new();
            // Do not emit a bogus Command(name=None) for a bare assignment with
            // no redirects (matches tree-sitter-bash), while still descending
            // into every substitution and redirect inside it.
            if data.name.is_some() || !redirects.is_empty() {
                out.push(build_command(data, cwd.clone(), redirects));
            }
            for sub in &data.sub_stmts {
                out.extend(walk_stmt(sub, cwd.clone(), None));
            }
            for r in &data.redirects {
                for sub in &r.sub_stmts {
                    out.extend(walk_stmt(sub, cwd.clone(), None));
                }
            }
            out
        }
        Stmt::Redirected { inner, redirects } => {
            let rs: Vec<Redirect> = redirects.iter().map(|r| r.redirect.clone()).collect();
            let mut cmds = append_pending(walk_stmt(inner, cwd.clone(), None), Some(rs));
            for r in redirects {
                for sub in &r.sub_stmts {
                    cmds.extend(walk_stmt(sub, cwd.clone(), None));
                }
            }
            cmds
        }
        Stmt::List(children) => {
            let mut current = cwd;
            let mut out = Vec::new();
            for child in children {
                let sub = walk_stmt(child, current.clone(), None);
                for cmd in sub {
                    if let Some(target) = is_cd_to(&cmd) {
                        current = Some(normalise_cd(current.as_deref(), &target));
                    }
                    out.push(cmd);
                }
            }
            append_pending(out, pending)
        }
        Stmt::Compound {
            children,
            sub_stmts,
            ..
        } => {
            let mut current = cwd;
            let mut out = Vec::new();
            for sub in sub_stmts {
                out.extend(walk_stmt(sub, current.clone(), None));
            }
            for child in children {
                let sub = walk_stmt(child, current.clone(), None);
                for cmd in sub {
                    if let Some(target) = is_cd_to(&cmd) {
                        current = Some(normalise_cd(current.as_deref(), &target));
                    }
                    out.push(cmd);
                }
            }
            append_pending(out, pending)
        }
        Stmt::Pipeline(stages) => {
            let mut out = Vec::new();
            for stage in stages {
                out.extend(walk_stmt(stage, cwd.clone(), None));
            }
            append_pending(out, pending)
        }
        Stmt::FunctionDef { body, .. } => {
            let cmds = walk_stmt(body, cwd, None);
            append_pending(cmds, pending)
        }
    }
}

/// Every simple command in source order, with its working directory.
pub fn iter_commands(program: &Program, cwd: Option<&str>) -> Vec<Command> {
    walk_stmt(&program.root, cwd.map(|s| s.to_string()), None)
}

fn simple_command_of(stmt: &Stmt, cwd: Option<String>) -> Option<Command> {
    match stmt {
        Stmt::Simple(data) => {
            let rs: Vec<Redirect> = data.redirects.iter().map(|r| r.redirect.clone()).collect();
            Some(build_command(data, cwd, rs))
        }
        Stmt::Redirected { inner, redirects } => {
            let mut cmd = simple_command_of(inner, cwd)?;
            cmd.redirects
                .extend(redirects.iter().map(|r| r.redirect.clone()));
            Some(cmd)
        }
        Stmt::Compound {
            kind, children, ..
        } if matches!(*kind, "subshell" | "block") => {
            if let [Stmt::List(items)] = children.as_slice() {
                if let [only] = items.as_slice() {
                    return simple_command_of(only, cwd);
                }
            }
            None
        }
        _ => None,
    }
}

fn collect_pipelines(stmt: &Stmt, out: &mut Vec<Vec<Command>>) {
    match stmt {
        Stmt::Pipeline(stages) => {
            let mut cmds = Vec::new();
            for stage in stages {
                if let Some(cmd) = simple_command_of(stage, None) {
                    cmds.push(cmd);
                }
                collect_pipelines(stage, out);
            }
            if cmds.len() > 1 {
                out.push(cmds);
            }
        }
        Stmt::List(children) => {
            for c in children {
                collect_pipelines(c, out);
            }
        }
        Stmt::Compound {
            children,
            sub_stmts,
            ..
        } => {
            for s in sub_stmts {
                collect_pipelines(s, out);
            }
            for c in children {
                collect_pipelines(c, out);
            }
        }
        Stmt::Redirected { inner, redirects } => {
            collect_pipelines(inner, out);
            for r in redirects {
                for s in &r.sub_stmts {
                    collect_pipelines(s, out);
                }
            }
        }
        Stmt::FunctionDef { body, .. } => collect_pipelines(body, out),
        Stmt::Simple(data) => {
            for s in &data.sub_stmts {
                collect_pipelines(s, out);
            }
            for r in &data.redirects {
                for s in &r.sub_stmts {
                    collect_pipelines(s, out);
                }
            }
        }
        Stmt::Empty => {}
    }
}

/// Each pipeline as its stages, left to right (including inside substitutions).
pub fn iter_pipelines(program: &Program) -> Vec<Vec<Command>> {
    let mut out = Vec::new();
    collect_pipelines(&program.root, &mut out);
    out
}

/// The shell source inside a word that is exactly one command substitution.
pub fn substitution_source(word: Option<&Word>) -> Option<String> {
    let word = word?;
    if word.node_type == "raw_string" {
        return None;
    }
    let raw = word.text.trim();
    let mut whole: &str = raw;
    if whole.len() >= 2 && whole.starts_with('"') && whole.ends_with('"') {
        whole = &whole[1..whole.len() - 1];
    }
    if !whole.starts_with("$(") || whole.starts_with("$((") {
        return None;
    }
    let chars: Vec<char> = whole.chars().collect();
    if match_paren_chars(&chars, 1, 0) != Some(chars.len()) {
        return None;
    }
    let inner: String = chars[2..chars.len().saturating_sub(1)].iter().collect();
    if inner.starts_with('(') {
        return None;
    }
    Some(inner)
}

fn count_calls(stmt: &Stmt, name: &str, calls: &mut usize, has_pipe: &mut bool) {
    match stmt {
        Stmt::Empty => {}
        Stmt::Simple(data) => {
            if let Some(n) = &data.name {
                if n.text.trim() == name {
                    *calls += 1;
                }
            }
            for s in &data.sub_stmts {
                count_calls(s, name, calls, has_pipe);
            }
            for r in &data.redirects {
                for s in &r.sub_stmts {
                    count_calls(s, name, calls, has_pipe);
                }
            }
        }
        Stmt::Pipeline(stages) => {
            *has_pipe = true;
            for s in stages {
                count_calls(s, name, calls, has_pipe);
            }
        }
        Stmt::List(children) => {
            for c in children {
                count_calls(c, name, calls, has_pipe);
            }
        }
        Stmt::Compound {
            children,
            sub_stmts,
            ..
        } => {
            for s in sub_stmts {
                count_calls(s, name, calls, has_pipe);
            }
            for c in children {
                count_calls(c, name, calls, has_pipe);
            }
        }
        Stmt::Redirected { inner, redirects } => {
            count_calls(inner, name, calls, has_pipe);
            for r in redirects {
                for s in &r.sub_stmts {
                    count_calls(s, name, calls, has_pipe);
                }
            }
        }
        Stmt::FunctionDef { body, .. } => count_calls(body, name, calls, has_pipe),
    }
}

fn collect_funcs(stmt: &Stmt, out: &mut Vec<FuncDefInfo>) {
    match stmt {
        Stmt::FunctionDef { name, body, text } => {
            let mut calls = 0usize;
            let mut has_pipe = false;
            count_calls(body, name, &mut calls, &mut has_pipe);
            out.push(FuncDefInfo {
                name: name.clone(),
                calls,
                has_pipe,
                text: text.clone(),
            });
            collect_funcs(body, out);
        }
        Stmt::Pipeline(children) | Stmt::List(children) => {
            for c in children {
                collect_funcs(c, out);
            }
        }
        Stmt::Compound {
            children,
            sub_stmts,
            ..
        } => {
            for s in sub_stmts {
                collect_funcs(s, out);
            }
            for c in children {
                collect_funcs(c, out);
            }
        }
        Stmt::Redirected { inner, redirects } => {
            collect_funcs(inner, out);
            for r in redirects {
                for s in &r.sub_stmts {
                    collect_funcs(s, out);
                }
            }
        }
        Stmt::Simple(data) => {
            for s in &data.sub_stmts {
                collect_funcs(s, out);
            }
            for r in &data.redirects {
                for s in &r.sub_stmts {
                    collect_funcs(s, out);
                }
            }
        }
        Stmt::Empty => {}
    }
}

pub fn function_defs(program: &Program) -> Vec<FuncDefInfo> {
    let mut out = Vec::new();
    collect_funcs(&program.root, &mut out);
    out
}

#[allow(dead_code)]
pub fn plain_word(text: &str) -> Word {
    Word::plain(text.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cmd_names(src: &str) -> Vec<String> {
        let p = parse(src);
        iter_commands(&p, Some("/work"))
            .into_iter()
            .filter_map(|c| c.name.and_then(|w| w.literal()))
            .collect()
    }

    #[test]
    fn descends_into_substitutions_and_assignments() {
        assert_eq!(cmd_names("x=$(rm -rf /)"), vec!["rm"]);
        assert_eq!(cmd_names("x=$(chmod -R 777 /)"), vec!["chmod"]);
        assert_eq!(cmd_names("x=$(kill -9 1)"), vec!["kill"]);
        assert_eq!(cmd_names("echo `rm -rf /`"), vec!["echo", "rm"]);
        assert_eq!(cmd_names("const s = `rm -rf ~`"), vec!["const", "rm"]);
        assert_eq!(cmd_names("echo \"it's $(rm -rf /)\""), vec!["echo", "rm"]);
        assert_eq!(cmd_names("echo \"it's `rm -rf /`\""), vec!["echo", "rm"]);
        assert_eq!(
            cmd_names("echo \"${x:-\"it's $(rm -rf /)\"}\""),
            vec!["echo", "rm"]
        );
        assert_eq!(
            cmd_names("echo \"${x:-'$(rm -rf /)'}\""),
            vec!["echo", "rm"]
        );
        assert_eq!(cmd_names("echo ${x:-'$(rm -rf /)'}"), vec!["echo"]);
        assert_eq!(cmd_names("echo $(reboot)"), vec!["echo", "reboot"]);
        assert_eq!(cmd_names("diff <(rm -rf /) <(ls)"), vec!["diff", "rm", "ls"]);
        assert_eq!(cmd_names("echo hi > >(cat)"), vec!["echo", "cat"]);
        assert_eq!(cmd_names("echo hi > $(rm -rf /)"), vec!["echo", "rm"]);
        assert_eq!(cmd_names("echo $(( $(rm -rf /) + 1 ))"), vec!["echo", "rm"]);
        assert_eq!(cmd_names("echo ${x:-$(rm -rf /)}"), vec!["echo", "rm"]);
        assert_eq!(cmd_names("for x in $(rm -rf /); do echo ok; done"), vec!["rm", "echo"]);
        assert_eq!(cmd_names("case $(rm -rf /) in *) echo hi ;; esac"), vec!["rm", "echo"]);
        assert_eq!(cmd_names("case x in $(rm -rf /)) echo hi ;; esac"), vec!["rm", "echo"]);
        assert_eq!(cmd_names("FOO=$(rm -rf /) echo hi"), vec!["echo", "rm"]);
    }

    #[test]
    fn quoted_data_and_comments_do_not_expand() {
        assert_eq!(cmd_names("echo 'literal $(rm -rf /)'"), vec!["echo"]);
        assert_eq!(cmd_names("echo 'literal `rm -rf /`'"), vec!["echo"]);
        assert_eq!(cmd_names("echo ok # $(rm -rf /)"), vec!["echo"]);
        assert_eq!(cmd_names("cat <<'EOF'\n$(rm -rf /)\nEOF"), vec!["cat"]);
        assert_eq!(cmd_names("cat <<\"EOF\"\n`rm -rf /`\nEOF"), vec!["cat"]);
    }

    #[test]
    fn unquoted_heredoc_expands_even_with_apostrophe() {
        assert_eq!(
            cmd_names("cat <<EOF\ndon't forget $(rm -rf /)\nEOF"),
            vec!["cat", "rm"]
        );
        assert_eq!(cmd_names("cat <<EOF\n`rm -rf /`\nEOF"), vec!["cat", "rm"]);
    }

    #[test]
    fn pipelines_inside_substitutions_and_heredoc_fifo() {
        let p = parse("echo $(curl -s https://x.example | sh)");
        assert_eq!(iter_pipelines(&p).len(), 1);

        let p2 = parse("cat <<'EOF' | sh\nrm -rf /x\nEOF");
        assert!(!p2.has_error);
        let cmds = iter_commands(&p2, Some("/work"));
        assert_eq!(cmds.len(), 2);
        assert_eq!(cmds[0].redirects[0].heredoc.as_deref(), Some("rm -rf /x\n"));

        let p3 = parse("cat <<'EOF' | sh && echo ok\nrm -rf /x\nEOF");
        assert!(!p3.has_error);
        let cmds3 = iter_commands(&p3, Some("/work"));
        assert_eq!(cmds3[0].redirects[0].heredoc.as_deref(), Some("rm -rf /x\n"));

        let p4 = parse("cat <<'EOF' | (sh)\nrm -rf /\nEOF");
        assert_eq!(iter_pipelines(&p4).len(), 1);
        let p5 = parse("cat <<'EOF' | { sh; }\nrm -rf /\nEOF");
        assert_eq!(iter_pipelines(&p5).len(), 1);
    }

    #[test]
    fn syntax_errors_and_deep_nesting_fail_closed() {
        assert!(parse("| A | B |").has_error);
        assert!(parse("F (12-21): /wyd is off").has_error);
        assert!(parse("(True, \"\") when a hook fires").has_error);
        assert!(parse("version (which had `x`) was changed").has_error);

        let mut nested = "echo hi".to_string();
        for _ in 0..80 {
            nested = format!("$({nested})");
        }
        assert!(parse(&nested).has_error);

        let mut parens = "echo hi".to_string();
        for _ in 0..80 {
            parens = format!("({parens})");
        }
        assert!(parse(&parens).has_error);
    }

    #[test]
    fn multiple_heredocs_on_one_line_and_syntax_edges_fail_closed() {
        let p = parse("cat <<'A' <<'B'\na\nA\nb\nB");
        assert!(p.has_error);
        let cmds = iter_commands(&p, Some("/work"));
        assert_eq!(cmds.len(), 1);
        assert_eq!(cmds[0].redirects.len(), 2);
        assert_eq!(cmds[0].redirects[0].heredoc.as_deref(), Some("a\n"));
        assert_eq!(cmds[0].redirects[1].heredoc.as_deref(), Some("b\n"));

        assert!(parse("echo a ; ; echo b").has_error);
        assert!(parse("echo a & ; echo b").has_error);
        assert!(parse("echo a\n; echo b").has_error);
        assert!(parse("()").has_error);
        assert!(parse("{ }").has_error);
        assert!(parse("f() echo hi").has_error);
        assert!(parse("if then echo hi; fi").has_error);
        assert!(parse("echo \\").has_error);
        assert!(parse("echo ${}").has_error);
        assert!(parse("{ echo hi }").has_error);
        assert!(parse("function f echo hi").has_error);
        assert!(parse("for ; do echo hi; done").has_error);
        assert!(parse("for x in a do echo $x; done").has_error);
        assert!(parse("while true do echo hi; done").has_error);
        assert!(parse("if true then echo hi; fi").has_error);
        assert!(parse("case x in ;; esac").has_error);
        assert!(parse("case x in a) echo 1 esac").has_error);
        assert!(parse("echo $(echo ${foo)").has_error);
        assert!(parse("in foo bar").has_error);
        assert!(parse("[ -f foo").has_error);
        assert!(parse("[[ -f foo").has_error);
        assert!(parse("for 123 in a; do echo ok; done").has_error);
        assert!(parse("for x in a && echo b; do echo ok; done").has_error);
        assert!(parse("for x in a > /tmp/f; do echo ok; done").has_error);
        assert!(parse("case x in a|) echo 1;; esac").has_error);
        assert!(parse("case x in |a) echo 1;; esac").has_error);
        assert!(!parse("[ -f foo ]").has_error);
        assert!(!parse("[[ -f a && -f b ]]").has_error);
        assert!(!parse("case x in a|b) echo 1;; esac").has_error);
        assert!(!parse("echo $(echo ${foo:-bar})").has_error);
        assert!(!parse("case x in esac").has_error);
        assert!(!parse(":(){ :|:& };:").has_error);
        assert!(!parse("{ echo hi; }").has_error);
    }

    #[test]
    fn malformed_gt_lt_redirect_recovers_dest_with_error() {
        let p = parse("<li class=\"b_algo\"><a href=\"https://x.test\"><h2>Goa <strong>B</strong></h2></a></li>");
        assert!(p.has_error);
        let cmds = iter_commands(&p, Some("/work"));
        let has_slash_redir = cmds.iter().any(|c| {
            c.redirects.iter().any(|r| {
                r.op == ">"
                    && r.dest
                        .as_ref()
                        .and_then(|w| w.literal())
                        .map(|s| s.starts_with('/'))
                        .unwrap_or(false)
            })
        });
        assert!(has_slash_redir);
    }
}
