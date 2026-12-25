//! Pure-Rust replacement for the tree-sitter-bash view used by shellgate.
//!
//! It models the same facts the Python `ast_view` exposed: words (literal or
//! opaque/dynamic), simple commands, redirections, pipelines and substitutions,
//! in source order with `cd` tracking.

use crate::pathutil;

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
    pub redirects: Vec<Redirect>,
    pub text: String,
    pub substitutions: Vec<String>,
}

#[derive(Clone, Debug)]
pub(crate) enum Stmt {
    Empty,
    Simple(SimpleData),
    Pipeline(Vec<Stmt>),
    List(Vec<Stmt>),
    Compound { #[allow(dead_code)] kind: &'static str, children: Vec<Stmt> },
    FunctionDef { name: String, body: Box<Stmt>, #[allow(dead_code)] text: String },
    Redirected { inner: Box<Stmt>, redirects: Vec<Redirect> },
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
    if chars.first() == Some(&'$') && chars.get(1) == Some(&'(') {
        if chars.get(2) == Some(&'(') {
            if match_paren_chars(&chars, 1) == Some(n) {
                return Word {
                    text: raw.to_string(),
                    node_type: "arithmetic_expansion",
                    opaque: true,
                    dynamic: true,
                    literal_value: None,
                };
            }
        } else if match_paren_chars(&chars, 1) == Some(n) {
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
        && match_paren_chars(&chars, 1) == Some(n)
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

/// Index just after the `)` matching the `(` at `open`, or None.
fn match_paren_chars(chars: &[char], open: usize) -> Option<usize> {
    if chars.get(open) != Some(&'(') {
        return None;
    }
    let n = chars.len();
    let mut depth = 1usize;
    let mut i = open + 1;
    while i < n {
        let c = chars[i];
        if c == '\\' {
            i += 2;
            continue;
        }
        if c == '\'' {
            i += 1;
            while i < n && chars[i] != '\'' {
                i += 1;
            }
            if i < n {
                i += 1;
            }
            continue;
        }
        if c == '"' {
            i += 1;
            while i < n {
                if chars[i] == '\\' {
                    i += 2;
                    continue;
                }
                if chars[i] == '"' {
                    i += 1;
                    break;
                }
                if chars[i] == '$' && chars.get(i + 1) == Some(&'(') {
                    if let Some(end) = match_paren_chars(chars, i + 1) {
                        i = end;
                        continue;
                    }
                }
                i += 1;
            }
            continue;
        }
        if c == '`' {
            i += 1;
            while i < n {
                if chars[i] == '\\' {
                    i += 2;
                    continue;
                }
                if chars[i] == '`' {
                    i += 1;
                    break;
                }
                i += 1;
            }
            continue;
        }
        if c == '(' {
            depth += 1;
        } else if c == ')' {
            depth -= 1;
            if depth == 0 {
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

fn read_word_chars(chars: &[char], pos: &mut usize, has_error: &mut bool) -> Word {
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
                    if let Some(end) = match_paren_chars(chars, *pos + 1) {
                        *pos = end;
                        continue;
                    }
                    *has_error = true;
                    *pos += 1;
                    continue;
                }
                if d == '`' {
                    *pos += 1;
                    while *pos < n {
                        if chars[*pos] == '\\' {
                            *pos += 2;
                            continue;
                        }
                        if chars[*pos] == '`' {
                            *pos += 1;
                            break;
                        }
                        *pos += 1;
                    }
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
                if let Some(end) = match_paren_chars(chars, *pos + 1) {
                    *pos = end;
                    continue;
                }
                *has_error = true;
                *pos += 1;
                continue;
            }
            if chars.get(*pos + 1) == Some(&'{') {
                *pos += 2;
                let mut depth = 1usize;
                while *pos < n && depth > 0 {
                    match chars[*pos] {
                        '{' => depth += 1,
                        '}' => depth -= 1,
                        _ => {}
                    }
                    *pos += 1;
                }
                if depth > 0 {
                    *has_error = true;
                }
                continue;
            }
            if chars.get(*pos + 1) == Some(&'\'') {
                *pos += 2;
                let mut closed = false;
                while *pos < n {
                    if chars[*pos] == '\\' {
                        *pos += 2;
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
            *pos += 1;
            let mut closed = false;
            while *pos < n {
                if chars[*pos] == '\\' {
                    *pos += 2;
                    continue;
                }
                if chars[*pos] == '`' {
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
        if c == '<' || c == '>' {
            if chars.get(*pos + 1) == Some(&'(') {
                if let Some(end) = match_paren_chars(chars, *pos + 1) {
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

fn lex_redirect(
    chars: &[char],
    pos: &mut usize,
    fd: Option<String>,
    start: usize,
    pending: &mut Vec<(String, bool)>,
    has_error: &mut bool,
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
    } else {
        if starts_with_chars(chars, *pos, ">>") {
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
    }
    let mut heredoc_delim: Option<Word> = None;
    if heredoc {
        while *pos < n && (chars[*pos] == ' ' || chars[*pos] == '\t') {
            *pos += 1;
        }
        if *pos < n && chars[*pos] != '\n' {
            let w = read_word_chars(chars, pos, has_error);
            let delim = w
                .literal()
                .unwrap_or_else(|| w.text.trim_matches(|c| c == '\'' || c == '"').to_string());
            pending.push((delim, strip_tabs));
            heredoc_delim = Some(w);
        } else {
            *has_error = true;
        }
    }
    let end = *pos;
    let text: String = chars[start..end.min(n)].iter().collect();
    RawTok {
        kind: TokKind::Redirect { op, fd, heredoc_delim },
        text,
        start,
        end,
    }
}

fn tokenize(chars: &[char]) -> (Vec<RawTok>, bool) {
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
                let tok = lex_redirect(chars, &mut pos, Some(fd), start, &mut pending, &mut has_error);
                tokens.push(tok);
                continue;
            }
        }
        if c == '<' || c == '>' {
            if chars.get(pos + 1) == Some(&'(') {
                let w = read_word_chars(chars, &mut pos, &mut has_error);
                let text = w.text.clone();
                tokens.push(RawTok {
                    kind: TokKind::Word(w),
                    text,
                    start,
                    end: pos,
                });
                continue;
            }
            let tok = lex_redirect(chars, &mut pos, None, start, &mut pending, &mut has_error);
            tokens.push(tok);
            continue;
        }
        if c == '&' && starts_with_chars(chars, pos, "&>>") {
            let op = "&>>".to_string();
            pos += 3;
            tokens.push(RawTok {
                kind: TokKind::Redirect { op, fd: None, heredoc_delim: None },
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
                kind: TokKind::Redirect { op, fd: None, heredoc_delim: None },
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
            tokens.push(RawTok { kind: TokKind::Op(op), text, start, end: pos });
            continue;
        }
        if starts_with_chars(chars, pos, "|&") || starts_with_chars(chars, pos, ";;") {
            let op: String = chars[pos..pos + 2].iter().collect();
            let text = op.clone();
            pos += 2;
            tokens.push(RawTok { kind: TokKind::Op(op), text, start, end: pos });
            continue;
        }
        if matches!(c, '|' | ';' | '&' | '(' | ')') {
            let op = c.to_string();
            pos += 1;
            tokens.push(RawTok { kind: TokKind::Op(op.clone()), text: op, start, end: pos });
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
            tokens.push(RawTok { kind: TokKind::Op(op.clone()), text: op, start, end: pos });
            continue;
        }
        let w = read_word_chars(chars, &mut pos, &mut has_error);
        let text = w.text.clone();
        tokens.push(RawTok { kind: TokKind::Word(w), text, start, end: pos });
    }
    (tokens, has_error)
}

/// Every outermost `$(...)` / `<(...)` / `>(...)` in command text.
fn scan_substitutions(src: &str) -> Vec<String> {
    let chars: Vec<char> = src.chars().collect();
    let n = chars.len();
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < n {
        let c = chars[i];
        if c == '\\' {
            i += 2;
            continue;
        }
        if c == '\'' {
            i += 1;
            while i < n && chars[i] != '\'' {
                i += 1;
            }
            if i < n {
                i += 1;
            }
            continue;
        }
        if c == '"' {
            // Keep scanning inside double quotes: substitutions expand there.
            i += 1;
            continue;
        }
        if c == '$'
            && chars.get(i + 1) == Some(&'(')
            && chars.get(i + 2) != Some(&'(')
        {
            if let Some(end) = match_paren_chars(&chars, i + 1) {
                let s: String = chars[i..end].iter().collect();
                out.push(s);
                i = end;
                continue;
            }
        }
        if (c == '<' || c == '>') && chars.get(i + 1) == Some(&'(') {
            if let Some(end) = match_paren_chars(&chars, i + 1) {
                let s: String = chars[i..end].iter().collect();
                out.push(s);
                i = end;
                continue;
            }
        }
        i += 1;
    }
    out
}

struct Parser<'a> {
    chars: &'a [char],
    tokens: Vec<RawTok>,
    pos: usize,
    has_error: bool,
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

    fn slice(&self, start: usize, end: usize) -> String {
        let n = self.chars.len();
        let a = start.min(n);
        let b = end.min(n).max(a);
        self.chars[a..b].iter().collect()
    }

    fn consume_redirect(&mut self) -> Option<Redirect> {
        let tok = self.peek()?.clone();
        let (op, fd, heredoc_delim) = match tok.kind {
            TokKind::Redirect { op, fd, heredoc_delim } => (op, fd, heredoc_delim),
            _ => return None,
        };
        let _ = fd;
        self.pos += 1;
        if let Some(delim) = heredoc_delim {
            return Some(Redirect {
                op,
                dest: Some(delim),
                heredoc: None,
            });
        }
        let dest = if let Some(next) = self.peek() {
            if let TokKind::Word(w) = &next.kind {
                let w = w.clone();
                self.pos += 1;
                Some(w)
            } else {
                None
            }
        } else {
            None
        };
        if dest.is_none() {
            self.has_error = true;
        }
        let heredoc = if op == "<<<" {
            dest.as_ref().and_then(|w| w.literal())
        } else {
            None
        };
        Some(Redirect { op, dest, heredoc })
    }

    fn parse_sequence(&mut self, stop_ops: &[&str], stop_words: &[&str]) -> Vec<Stmt> {
        let mut stmts: Vec<Stmt> = Vec::new();
        loop {
            // separators and heredoc bodies
            loop {
                let Some(tok) = self.peek() else { break };
                match &tok.kind {
                    TokKind::Op(op) if matches!(op.as_str(), ";" | "\n" | "&" | ";;") => {
                        self.pos += 1;
                        continue;
                    }
                    TokKind::HeredocBody(body) => {
                        let body = body.clone();
                        self.pos += 1;
                        if let Some(last) = stmts.last_mut() {
                            attach_heredoc(last, body);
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
            let before = self.pos;
            let item = self.parse_pipeline();
            if !matches!(item, Stmt::Empty) {
                stmts.push(item);
            }
            if self.pos == before {
                // guarantee progress on malformed input
                self.pos += 1;
                self.has_error = true;
            }
            // separators between list items are consumed at top of loop;
            // `&&`/`||` are sequential siblings too.
            if let Some(tok) = self.peek() {
                if Self::is_op_tok(tok, "&&") || Self::is_op_tok(tok, "||") {
                    self.pos += 1;
                    continue;
                }
            }
        }
        stmts
    }

    fn parse_pipeline(&mut self) -> Stmt {
        let mut stages = vec![self.parse_stage()];
        while let Some(tok) = self.peek() {
            if Self::is_op_tok(tok, "|") || Self::is_op_tok(tok, "|&") {
                self.pos += 1;
                while let Some(t) = self.peek() {
                    if Self::is_op_tok(t, "\n") {
                        self.pos += 1;
                    } else {
                        break;
                    }
                }
                stages.push(self.parse_stage());
            } else {
                break;
            }
        }
        if stages.len() == 1 {
            stages.pop().unwrap_or(Stmt::Empty)
        } else {
            Stmt::Pipeline(stages)
        }
    }

    fn parse_stage(&mut self) -> Stmt {
        let mut prefix_redirects: Vec<Redirect> = Vec::new();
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
        let mut trailing: Vec<Redirect> = Vec::new();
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
                    data.redirects.extend(prefix_redirects);
                    data.redirects.extend(trailing);
                }
                Stmt::Redirected { redirects, .. } => {
                    redirects.extend(prefix_redirects);
                    redirects.extend(trailing);
                }
                _ => {
                    if !prefix_redirects.is_empty() || !trailing.is_empty() {
                        let mut rs = prefix_redirects;
                        rs.extend(trailing);
                        stmt = Stmt::Redirected {
                            inner: Box::new(stmt),
                            redirects: rs,
                        };
                    }
                }
            }
        }
        stmt
    }

    fn parse_stage_core(&mut self) -> Stmt {
        let Some(tok) = self.peek().cloned() else {
            return Stmt::Empty;
        };
        // Function definition: NAME ( )
        if let TokKind::Word(ref w) = tok.kind {
            if let (Some(t1), Some(t2)) = (self.peek_n(1), self.peek_n(2)) {
                if Self::is_op_tok(t1, "(") && Self::is_op_tok(t2, ")") {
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
                    let body = self.parse_stage_core();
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
        }
        match &tok.kind {
            TokKind::Op(op) if op == "(" => {
                self.pos += 1;
                let inner = self.parse_sequence(&[")"], &[]);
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
                }
            }
            TokKind::Op(op) if op == "{" => {
                self.pos += 1;
                let inner = self.parse_sequence(&["}"], &[]);
                if let Some(t) = self.peek() {
                    if Self::is_op_tok(t, "}") {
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
                }
            }
            TokKind::Word(w) if w.text == "for" => self.parse_for(),
            TokKind::Word(w) if w.text == "while" || w.text == "until" => {
                self.parse_while_like()
            }
            TokKind::Word(w) if w.text == "if" => self.parse_if_like(),
            TokKind::Word(w) if w.text == "do" || w.text == "then" || w.text == "else" || w.text == "elif" => {
                self.pos += 1;
                let inner = self.parse_sequence(&[], &["done", "fi", "else", "elif"]);
                Stmt::Compound {
                    kind: "clause",
                    children: vec![Stmt::List(inner)],
                }
            }
            _ => self.parse_simple(),
        }
    }

    fn parse_for(&mut self) -> Stmt {
        self.pos += 1; // for
        while let Some(t) = self.peek() {
            if Self::is_word_tok(t, "do") {
                self.pos += 1;
                break;
            }
            if Self::is_op_tok(t, "{") || Self::is_op_tok(t, "}") {
                break;
            }
            self.pos += 1;
        }
        let body = self.parse_sequence(&[], &["done"]);
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "done") {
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
        }
    }

    fn parse_while_like(&mut self) -> Stmt {
        self.pos += 1; // while/until
        let cond = self.parse_sequence(&[], &["do"]);
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "do") {
                self.pos += 1;
            } else {
                self.has_error = true;
            }
        } else {
            self.has_error = true;
        }
        let body = self.parse_sequence(&[], &["done"]);
        if let Some(t) = self.peek() {
            if Self::is_word_tok(t, "done") {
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
        }
    }

    fn parse_if_like(&mut self) -> Stmt {
        self.pos += 1; // if
        let mut children: Vec<Stmt> = Vec::new();
        loop {
            let cond = self.parse_sequence(&[], &["then", "fi", "else", "elif"]);
            children.push(Stmt::List(cond));
            let Some(t) = self.peek() else {
                self.has_error = true;
                break;
            };
            if Self::is_word_tok(t, "then") {
                self.pos += 1;
                let body = self.parse_sequence(&[], &["fi", "else", "elif"]);
                children.push(Stmt::List(body));
                if let Some(t2) = self.peek() {
                    if Self::is_word_tok(t2, "fi") {
                        self.pos += 1;
                        break;
                    } else if Self::is_word_tok(t2, "else") {
                        self.pos += 1;
                        let else_body = self.parse_sequence(&[], &["fi"]);
                        children.push(Stmt::List(else_body));
                        if let Some(t3) = self.peek() {
                            if Self::is_word_tok(t3, "fi") {
                                self.pos += 1;
                            } else {
                                self.has_error = true;
                            }
                        }
                        break;
                    } else if Self::is_word_tok(t2, "elif") {
                        self.pos += 1;
                        continue;
                    } else {
                        self.has_error = true;
                        break;
                    }
                }
            } else if Self::is_word_tok(t, "fi") {
                self.pos += 1;
                break;
            } else {
                self.has_error = true;
                break;
            }
        }
        Stmt::Compound {
            kind: "if",
            children,
        }
    }

    fn parse_simple(&mut self) -> Stmt {
        let mut words: Vec<Word> = Vec::new();
        let mut redirects: Vec<Redirect> = Vec::new();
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
                    // include destination word in command text
                    if let Some(prev) = self.tokens.get(self.pos.saturating_sub(1)) {
                        if prev.start >= start && prev.end >= end {
                            end = prev.end;
                        }
                    }
                }
                TokKind::Op(op)
                    if matches!(
                        op.as_str(),
                        ";" | ";;" | "\n" | "&" | "&&" | "||" | "|" | "|&" | ")" | "}"
                    ) =>
                {
                    break;
                }
                TokKind::Op(_) => break,
                TokKind::HeredocBody(_) => break,
            }
        }
        let text = self.slice(start, end);
        let substitutions = scan_substitutions(&text);
        let mut idx = 0usize;
        while idx < words.len() && is_assignment_word(&words[idx].text) {
            idx += 1;
        }
        let (name, args) = if idx < words.len() {
            (Some(words[idx].clone()), words[idx + 1..].to_vec())
        } else {
            (None, Vec::new())
        };
        if name.is_none() && args.is_empty() && redirects.is_empty() {
            return Stmt::Empty;
        }
        Stmt::Simple(SimpleData {
            name,
            args,
            redirects,
            text,
            substitutions,
        })
    }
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

fn attach_heredoc(stmt: &mut Stmt, body: String) {
    match stmt {
        Stmt::Simple(data) => {
            if let Some(r) = data
                .redirects
                .iter_mut()
                .rev()
                .find(|r| (r.op == "<<" || r.op == "<<-") && r.heredoc.is_none())
            {
                r.heredoc = Some(body);
            }
        }
        Stmt::Redirected { inner, .. } => attach_heredoc(inner, body),
        Stmt::Pipeline(stages) | Stmt::List(stages) | Stmt::Compound { children: stages, .. } => {
            if let Some(last) = stages.last_mut() {
                attach_heredoc(last, body);
            }
        }
        Stmt::FunctionDef { body: inner, .. } => attach_heredoc(inner, body),
        Stmt::Empty => {}
    }
}

pub fn parse(source: &str) -> Program {
    let chars: Vec<char> = source.chars().collect();
    let (tokens, mut has_error) = tokenize(&chars);
    let mut parser = Parser {
        chars: &chars,
        tokens,
        pos: 0,
        has_error: false,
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
            }
        }
    }
    cmds
}

fn walk_stmt(stmt: &Stmt, cwd: Option<String>, pending: Option<Vec<Redirect>>) -> Vec<Command> {
    match stmt {
        Stmt::Empty => Vec::new(),
        Stmt::Simple(data) => {
            let mut redirects = data.redirects.clone();
            if let Some(rs) = pending {
                redirects.extend(rs);
            }
            vec![build_command(data, cwd, redirects)]
        }
        Stmt::Redirected { inner, redirects } => {
            let cmds = walk_stmt(inner, cwd, None);
            append_pending(cmds, Some(redirects.clone()))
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
        Stmt::Compound { children, .. } => {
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
        Stmt::Simple(data) => Some(build_command(data, cwd, data.redirects.clone())),
        Stmt::Redirected { inner, redirects } => {
            let mut cmd = simple_command_of(inner, cwd)?;
            cmd.redirects.extend(redirects.clone());
            Some(cmd)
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
        Stmt::List(children) | Stmt::Compound { children, .. } => {
            for c in children {
                collect_pipelines(c, out);
            }
        }
        Stmt::Redirected { inner, .. } => collect_pipelines(inner, out),
        Stmt::FunctionDef { body, .. } => collect_pipelines(body, out),
        Stmt::Simple(_) | Stmt::Empty => {}
    }
}

/// Each pipeline as its stages, left to right.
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
    if match_paren_chars(&chars, 1) != Some(chars.len()) {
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
        }
        Stmt::Pipeline(stages) => {
            *has_pipe = true;
            for s in stages {
                count_calls(s, name, calls, has_pipe);
            }
        }
        Stmt::List(children) | Stmt::Compound { children, .. } => {
            for c in children {
                count_calls(c, name, calls, has_pipe);
            }
        }
        Stmt::Redirected { inner, .. } => count_calls(inner, name, calls, has_pipe),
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
        Stmt::Pipeline(children) | Stmt::List(children) | Stmt::Compound { children, .. } => {
            for c in children {
                collect_funcs(c, out);
            }
        }
        Stmt::Redirected { inner, .. } => collect_funcs(inner, out),
        Stmt::Simple(_) | Stmt::Empty => {}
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
