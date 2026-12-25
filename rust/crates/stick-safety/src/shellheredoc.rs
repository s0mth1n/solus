//! Conservative heredoc masking for shell-command scanners.
//!
//! Ported from `backend/stick/shellheredoc.py`.  A body is masked only when
//! every delimiter is quoted, every heredoc has an exact terminator line, the
//! owning simple command is an allowlisted non-shell consumer, nothing but
//! pipes to bare text filters follows, and no operator after the heredoc can
//! run what the first command wrote.

use std::sync::OnceLock;

use regex::{Regex, RegexBuilder};

/// A name here cannot be "data": one of its own options runs a command.
pub const NEVER_DATA: &[&str] = &[
    "sort", "rg", "less", "more", "sed", "awk", "perl", "find", "xargs",
    "tee", "env", "python", "python3", "osascript", "bash", "sh", "zsh",
    "dash", "ksh", "fish", "eval", "exec", "source",
];

pub const STATES: &[&str] = &["data", "filter", "code", "shell"];

/// Consumer classification, in the Python table's insertion order.
pub const CONSUMER_STATES: &[(&str, &str)] = &[
    ("cat", "data"),
    ("grep", "data"),
    ("egrep", "data"),
    ("fgrep", "data"),
    ("head", "data"),
    ("tail", "data"),
    ("uniq", "data"),
    ("wc", "data"),
    ("cut", "data"),
    ("tr", "data"),
    ("column", "data"),
    ("jq", "data"),
    ("nl", "data"),
    ("tac", "data"),
    ("rev", "data"),
    ("fold", "data"),
    ("od", "data"),
    ("xxd", "data"),
    ("strings", "data"),
    ("base64", "data"),
    ("sort", "filter"),
    ("rg", "filter"),
    ("less", "filter"),
    ("more", "filter"),
    ("sed", "filter"),
    ("awk", "filter"),
    ("python", "code"),
    ("python3", "code"),
    ("osascript", "code"),
    ("bash", "shell"),
    ("sh", "shell"),
    ("zsh", "shell"),
    ("dash", "shell"),
    ("ksh", "shell"),
    ("fish", "shell"),
];

/// A READER IS A BARE NAME OR A ROOT-OWNED SYSTEM BINARY, NEVER A PATH THE
/// AGENT CAN WRITE.
const SYSTEM_BIN: &str = r"(?:/usr/local/bin/|/usr/bin/|/bin/)?";

fn value_only_wrappers() -> &'static str {
    r"(?:(?:/usr/local/bin/|/usr/bin/|/bin/)?(?:timeout(?:\s+(?:-[sk]\s*[\w.]+|--(?:signal|kill-after)=[\w.]+|--?[a-z][-a-z]*))*\s+\d+(?:\.\d+)?[smhd]?|nice(?:\s+-n\s*-?\d+|\s+-\d+)?|nohup|stdbuf(?:\s+-[ioe]\s*[0-9LKMG]+)*|ionice(?:\s+-[cn]\s*\d+)*)\s+)*"
}

pub fn data_readers() -> Vec<&'static str> {
    CONSUMER_STATES
        .iter()
        .filter(|(_, st)| *st == "data")
        .map(|(n, _)| *n)
        .collect()
}

pub fn pipe_filters() -> Vec<&'static str> {
    CONSUMER_STATES
        .iter()
        .filter(|(_, st)| *st == "data" || *st == "filter")
        .map(|(n, _)| *n)
        .collect()
}

fn alt(names: &[&str]) -> String {
    let mut v: Vec<&str> = names.to_vec();
    // Python `sorted(..., key=len, reverse=True)` is stable.
    v.sort_by(|a, b| b.len().cmp(&a.len()));
    v.join("|")
}

fn consumer_prefix() -> String {
    format!(
        r"^\s*(?:[A-Z_][A-Z0-9_]*=\S+\s+)*(?:{}{}env\s+)?{}{}",
        SYSTEM_BIN,
        "",
        value_only_wrappers(),
        SYSTEM_BIN,
    )
}

// Note: Rust's `regex` has no look-ahead, so the Python trailing
// `(?=\s|$)`, is checked by `consumer_matches` on the match end.
fn inert_consumer_re_text() -> String {
    format!(
        r"{}(?:python(?:3(?:\.\d+)*)?|osascript|{})",
        consumer_prefix(),
        alt(&data_readers()),
    )
}

fn strict_inert_consumer_re_text() -> String {
    format!(
        r"{}(?:{})",
        consumer_prefix(),
        alt(&data_readers()),
    )
}

fn pipe_filter_re_text() -> String {
    format!(r"^\s*(?:{})", alt(&pipe_filters()))
}

fn inert_consumer_re(mask_code_consumers: bool) -> &'static Regex {
    if mask_code_consumers {
        static RE: OnceLock<Regex> = OnceLock::new();
        RE.get_or_init(|| {
            RegexBuilder::new(&inert_consumer_re_text())
                .case_insensitive(true)
                .build()
                .unwrap()
        })
    } else {
        static RE: OnceLock<Regex> = OnceLock::new();
        RE.get_or_init(|| {
            RegexBuilder::new(&strict_inert_consumer_re_text())
                .case_insensitive(true)
                .build()
                .unwrap()
        })
    }
}

fn pipe_filter_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&pipe_filter_re_text()).unwrap())
}

/// Match one of the consumer/filter patterns at the start of `text`, with the
/// boundary that the Python patterns express as `(?=\s|$)`.
fn consumer_matches(re: &Regex, text: &str) -> bool {
    match re.find(text) {
        Some(m) => {
            let rest = &text[m.end()..];
            rest.is_empty()
                || rest
                    .chars()
                    .next()
                    .map(|c| c.is_whitespace())
                    .unwrap_or(true)
        }
        None => false,
    }
}

/// The table and the patterns must agree, or the module refuses to load.
pub fn audit_consumers() -> Result<(), String> {
    for &(name, state) in CONSUMER_STATES {
        if !STATES.contains(&state) {
            return Err(format!(
                "shellheredoc: {:?} has state {:?}, not one of {:?}",
                name, state, STATES
            ));
        }
        if state == "data" && NEVER_DATA.contains(&name) {
            return Err(format!(
                "shellheredoc: {:?} is listed as a data consumer, but one of its options runs a command",
                name
            ));
        }
        if state == "data" {
            let sample = format!("{} x", name);
            if !consumer_matches(inert_consumer_re(false), &sample) {
                return Err(format!(
                    "shellheredoc: {:?} is a data reader and the pattern does not match it",
                    name
                ));
            }
        }
        if state == "data" || state == "filter" {
            let sample = format!("{} x", name);
            if !consumer_matches(pipe_filter_re(), &sample) {
                return Err(format!(
                    "shellheredoc: {:?} is a pipe filter and the pattern does not match it",
                    name
                ));
            }
        }
        if state == "shell" {
            let sample = format!("{} x", name);
            if consumer_matches(inert_consumer_re(false), &sample) {
                return Err(format!(
                    "shellheredoc: {:?} executes its body and the data pattern matches it",
                    name
                ));
            }
        }
    }
    Ok(())
}

fn to_chars(s: &str) -> Vec<char> {
    s.chars().collect()
}

fn substr(chars: &[char], start: usize, end: usize) -> String {
    let n = chars.len();
    let a = start.min(n);
    let b = end.min(n);
    if b <= a {
        return String::new();
    }
    chars[a..b].iter().collect()
}

fn byte_index(chars: &[char], idx: usize) -> usize {
    chars[..idx.min(chars.len())]
        .iter()
        .map(|c| c.len_utf8())
        .sum()
}

fn contains_sub(chars: &[char], pat: &str) -> bool {
    let p: Vec<char> = pat.chars().collect();
    if p.is_empty() || chars.len() < p.len() {
        return false;
    }
    chars.windows(p.len()).any(|w| w == p.as_slice())
}

fn rfind_sub(chars: &[char], pat: &str) -> Option<usize> {
    let p: Vec<char> = pat.chars().collect();
    if p.is_empty() || chars.len() < p.len() {
        return None;
    }
    (0..=chars.len() - p.len())
        .rev()
        .find(|&i| chars[i..i + p.len()] == p[..])
}

fn rfind_newline(chars: &[char], start: usize, end_exclusive: usize) -> Option<usize> {
    if end_exclusive <= start {
        return None;
    }
    let hi = end_exclusive.min(chars.len());
    if hi <= start {
        return None;
    }
    (start..hi).rev().find(|&i| chars[i] == '\n')
}

fn span_end(chars: &[char], cursor: usize, closer: char) -> usize {
    let n = chars.len();
    let mut end = cursor + 1;
    while end < n {
        if chars[end] == closer {
            return end + 1;
        }
        end += if chars[end] == '\\' && end + 1 < n {
            2
        } else {
            1
        };
    }
    end
}

/// Blank inert quoted spans; keep `$(`/backtick-bearing ones visible.
pub fn mask_simple_quotes(command: &str) -> String {
    let chars = to_chars(command);
    let n = chars.len();
    let mut result = String::new();
    let mut cursor = 0usize;
    while cursor < n {
        let char_ = chars[cursor];
        if char_ == '\'' || char_ == '"' {
            let end = if char_ == '\'' {
                match (cursor + 1..n).find(|&k| chars[k] == '\'') {
                    Some(k) => k + 1,
                    None => {
                        // Python: find() == -1, find()+1 == 0, slice is empty.
                        result.push_str(&substr(&chars, cursor, n));
                        break;
                    }
                }
            } else {
                span_end(&chars, cursor, '"')
            };
            let segment = substr(&chars, cursor, end);
            if !segment.ends_with(char_) {
                result.push_str(&substr(&chars, cursor, n));
                break;
            }
            let keep = char_ == '"' && (segment.contains("$(") || segment.contains('`'));
            if keep {
                result.push_str(&segment);
            } else {
                result.push(char_);
                result.push(char_);
            }
            cursor = end;
        } else if char_ == '`' {
            let end = span_end(&chars, cursor, '`');
            result.push_str(&substr(&chars, cursor, end));
            cursor = end;
        } else {
            result.push(char_);
            cursor += 1;
        }
    }
    result
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HeredocSpec {
    pub delimiter: String,
    pub strip_tabs: bool,
    pub quoted: bool,
    pub opener_index: usize,
}

/// Parse one `<<` opener -> `(end_index, delimiter, strip_tabs, quoted)`.
pub fn parse_heredoc_operator(
    command: &str,
    index: usize,
) -> Option<(usize, String, bool, bool)> {
    let chars = to_chars(command);
    parse_heredoc_operator_chars(&chars, index)
}

fn parse_heredoc_operator_chars(
    chars: &[char],
    index: usize,
) -> Option<(usize, String, bool, bool)> {
    let n = chars.len();
    if !(index + 1 < n && chars[index] == '<' && chars[index + 1] == '<') {
        return None;
    }
    if index + 2 < n && chars[index + 2] == '<' {
        return None;
    }
    let strip_tabs = index + 2 < n && chars[index + 2] == '-';
    let mut cursor = if strip_tabs { index + 3 } else { index + 2 };
    while cursor < n && (chars[cursor] == ' ' || chars[cursor] == '\t') {
        cursor += 1;
    }
    if cursor >= n || chars[cursor] == '\r' || chars[cursor] == '\n' {
        return None;
    }
    let mut delimiter = String::new();
    let mut quoted = false;
    while cursor < n
        && !(chars[cursor].is_whitespace()
            || matches!(
                chars[cursor],
                ';' | '&' | '|' | '<' | '>' | '(' | ')'
            ))
    {
        let char_ = chars[cursor];
        if char_ == '$' {
            return None;
        }
        if char_ == '\\' {
            if cursor + 1 >= n || chars[cursor + 1] == '\r' || chars[cursor + 1] == '\n' {
                return None;
            }
            quoted = true;
            delimiter.push(chars[cursor + 1]);
            cursor += 2;
        } else if char_ == '\'' || char_ == '"' {
            quoted = true;
            cursor += 1;
            while cursor < n && chars[cursor] != char_ {
                let mut current = chars[cursor];
                if current == '\r' || current == '\n' {
                    return None;
                }
                if char_ == '"' && current == '\\' {
                    if cursor + 1 >= n {
                        return None;
                    }
                    if matches!(chars[cursor + 1], '$' | '`' | '"' | '\\' | '\n') {
                        cursor += 1;
                        current = chars[cursor];
                    }
                }
                delimiter.push(current);
                cursor += 1;
            }
            if cursor >= n {
                return None;
            }
            cursor += 1;
        } else {
            delimiter.push(char_);
            cursor += 1;
        }
    }
    if delimiter.is_empty() && !quoted {
        return None;
    }
    Some((cursor, delimiter, strip_tabs, quoted))
}

/// Whether `&` at `index` belongs to `>&`/`<&`/`&>` redirection.
pub fn is_fd_redirect_ampersand(command: &str, index: usize) -> bool {
    let chars = to_chars(command);
    is_fd_redirect_ampersand_chars(&chars, index)
}

fn is_fd_redirect_ampersand_chars(chars: &[char], index: usize) -> bool {
    let before = if index > 0 { Some(chars[index - 1]) } else { None };
    let after = chars.get(index + 1).copied();
    matches!(before, Some('<' | '>')) || after == Some('>')
}

#[derive(Debug, Clone)]
pub struct UnitScan {
    pub end: usize,
    pub specs: Vec<HeredocSpec>,
    pub unknown_operator: bool,
    pub operators: Vec<(usize, String)>,
    pub owner_start: usize,
}

#[allow(dead_code)]
fn scan_heredoc_command_unit(command: &str, start: usize) -> UnitScan {
    let chars = to_chars(command);
    scan_heredoc_command_unit_chars(&chars, start)
}

fn scan_heredoc_command_unit_chars(chars: &[char], start: usize) -> UnitScan {
    let n = chars.len();
    let mut cursor = start;
    let mut quote: Option<char> = None;
    let mut comment = false;
    let mut specs: Vec<HeredocSpec> = Vec::new();
    let mut unknown_operator = false;
    let mut operators: Vec<(usize, String)> = Vec::new();
    let mut owner_start = start;
    while cursor < n {
        let char_ = chars[cursor];
        if char_ == '\n' && (comment || quote.is_none()) {
            break;
        }
        let escaped = char_ == '\\'
            && quote != Some('\'')
            && !comment
            && cursor + 1 < n;
        if comment || quote.is_some() || escaped {
            if Some(char_) == quote {
                quote = None;
            }
            cursor += if escaped { 2 } else { 1 };
        } else if char_ == '\'' || char_ == '"' || char_ == '`' {
            quote = Some(char_);
            cursor += 1;
        } else if char_ == '#'
            && (cursor == start
                || chars[cursor - 1].is_whitespace()
                || matches!(chars[cursor - 1], ';' | '&' | '|' | '(' | ')'))
        {
            comment = true;
            cursor += 1;
        } else if cursor + 2 < n
            && chars[cursor] == '<'
            && chars[cursor + 1] == '<'
            && chars[cursor + 2] == '<'
        {
            cursor += 3;
        } else if cursor + 1 < n && chars[cursor] == '<' && chars[cursor + 1] == '<' {
            match parse_heredoc_operator_chars(chars, cursor) {
                None => {
                    unknown_operator = true;
                    cursor += 2;
                }
                Some((next, delimiter, strip_tabs, quoted)) => {
                    let opener_index = cursor;
                    cursor = next;
                    specs.push(HeredocSpec {
                        delimiter,
                        strip_tabs,
                        quoted,
                        opener_index,
                    });
                }
            }
        } else if (char_ == ';' || char_ == '|' || char_ == '&')
            && !(char_ == '&' && is_fd_redirect_ampersand_chars(chars, cursor))
        {
            let pair: String = chars[cursor..(cursor + 2).min(n)].iter().collect();
            let operator = if pair == "||" || pair == "|&" || pair == "&&" {
                pair
            } else {
                char_.to_string()
            };
            operators.push((cursor, operator.clone()));
            cursor += operator.chars().count();
            if specs.is_empty() {
                owner_start = cursor;
            }
        } else {
            cursor += 1;
        }
    }
    UnitScan {
        end: cursor,
        specs,
        unknown_operator,
        operators,
        owner_start,
    }
}

fn heredoc_feeds_only_inert_owner(
    chars: &[char],
    start: usize,
    end: usize,
    first_opener: usize,
    operators: &[(usize, String)],
    mask_code_consumers: bool,
) -> bool {
    let before: Vec<usize> = operators
        .iter()
        .filter(|(i, _)| *i < first_opener)
        .map(|(i, op)| i + op.chars().count())
        .collect();
    let after: Vec<(usize, &str)> = operators
        .iter()
        .filter(|(i, _)| *i > first_opener)
        .map(|(i, op)| (*i, op.as_str()))
        .collect();
    if after.iter().any(|(_, op)| *op != "|" && *op != "|&") {
        return false;
    }
    let mut bounds: Vec<usize> = after.iter().map(|(i, _)| *i).collect();
    bounds.push(end);
    let owner_from = before.last().copied().unwrap_or(start);
    let owner = substr(chars, owner_from, bounds[0]);
    let masked_owner = mask_simple_quotes(&owner);
    if !consumer_matches(inert_consumer_re(mask_code_consumers), &masked_owner) {
        return false;
    }
    for (k, (i, op)) in after.iter().enumerate() {
        let from = i + op.chars().count();
        let to = bounds[k + 1];
        let segment = substr(chars, from, to);
        let masked = mask_simple_quotes(&segment);
        if !consumer_matches(pipe_filter_re(), &masked) {
            return false;
        }
    }
    true
}

fn find_heredoc_close_chars(
    chars: &[char],
    body_start: usize,
    delimiter: &str,
    strip_tabs: bool,
    joins_continuations: bool,
) -> Option<usize> {
    let n = chars.len();
    let mut cursor = body_start;
    let mut line = String::new();
    loop {
        let newline = if cursor < n {
            chars[cursor..].iter().position(|&c| c == '\n').map(|p| cursor + p)
        } else {
            None
        };
        let after = match newline {
            Some(k) => k + 1,
            None => n,
        };
        let mut segment = if cursor <= after {
            substr(chars, cursor, after)
        } else {
            String::new()
        };
        if segment.ends_with('\n') {
            segment.pop();
        }
        if segment.ends_with('\r') {
            segment.pop();
        }
        line.push_str(&segment);
        cursor = after;
        if joins_continuations && newline.is_some() {
            let trailing = line.chars().rev().take_while(|&c| c == '\\').count();
            if trailing % 2 == 1 {
                line.pop();
                continue;
            }
        }
        let candidate = if strip_tabs {
            line.trim_start_matches('\t')
        } else {
            line.as_str()
        };
        if candidate == delimiter {
            return Some(after);
        }
        if newline.is_none() {
            return None;
        }
        line.clear();
    }
}

fn find_heredoc_close(
    command: &str,
    body_start: usize,
    delimiter: &str,
    strip_tabs: bool,
    joins_continuations: bool,
) -> Option<usize> {
    let chars = to_chars(command);
    find_heredoc_close_chars(
        &chars,
        body_start,
        delimiter,
        strip_tabs,
        joins_continuations,
    )
    .map(|idx| byte_index(&chars, idx))
}

/// Yield `(command_unit, body)` per command line that opens heredocs, quoted or
/// not.  Stops at the first unparsable or unterminated heredoc.
pub fn iter_heredoc_bodies(command: &str) -> Vec<(String, String)> {
    let chars = to_chars(command);
    let n = chars.len();
    let mut out = Vec::new();
    if !contains_sub(&chars, "<<") {
        return out;
    }
    let mut command_start = 0usize;
    while command_start < n {
        let scan = scan_heredoc_command_unit_chars(&chars, command_start);
        if scan.unknown_operator {
            return out;
        }
        if scan.specs.is_empty() {
            command_start = scan.end + 1;
            continue;
        }
        let mut body_cursor = scan.end + 1;
        let mut bodies = String::new();
        for spec in &scan.specs {
            let close_end = match find_heredoc_close_chars(
                &chars,
                body_cursor,
                &spec.delimiter,
                spec.strip_tabs,
                false,
            ) {
                Some(e) => e,
                None => return out,
            };
            let terminator_start =
                rfind_newline(&chars, body_cursor, close_end.saturating_sub(1))
                    .map(|i| i + 1)
                    .unwrap_or(0);
            let end = body_cursor.max(terminator_start);
            bodies.push_str(&substr(&chars, body_cursor, end));
            body_cursor = close_end;
        }
        out.push((substr(&chars, scan.owner_start, scan.end), bodies));
        command_start = body_cursor;
    }
    out
}

/// `(start, end)` of every heredoc body, quoted delimiter or not, without its
/// terminator line.  `None` when an opener cannot be parsed or a body is
/// unterminated.
pub fn heredoc_body_spans(command: &str) -> Option<Vec<(usize, usize)>> {
    let chars = to_chars(command);
    let n = chars.len();
    let mut spans: Vec<(usize, usize)> = Vec::new();
    let mut command_start = if contains_sub(&chars, "<<") { 0 } else { n };
    while command_start < n {
        let scan = scan_heredoc_command_unit_chars(&chars, command_start);
        if scan.unknown_operator {
            return None;
        }
        let mut body_cursor = scan.end + 1;
        for spec in &scan.specs {
            let close_end = find_heredoc_close_chars(
                &chars,
                body_cursor,
                &spec.delimiter,
                spec.strip_tabs,
                !spec.quoted,
            )?;
            let terminator_start =
                rfind_newline(&chars, body_cursor, close_end.saturating_sub(1))
                    .map(|i| i + 1)
                    .unwrap_or(0);
            let end = body_cursor.max(terminator_start);
            spans.push((byte_index(&chars, body_cursor), byte_index(&chars, end)));
            body_cursor = close_end;
        }
        command_start = if !scan.specs.is_empty() {
            body_cursor
        } else {
            scan.end + 1
        };
    }
    Some(spans)
}

fn inert_heredoc_body_ranges_chars(
    chars: &[char],
    mask_code_consumers: bool,
) -> Vec<(usize, usize)> {
    let n = chars.len();
    let last_opener_index = match rfind_sub(chars, "<<") {
        Some(i) => i,
        None => return Vec::new(),
    };
    let mut ranges: Vec<(usize, usize)> = Vec::new();
    let mut command_start = 0usize;
    while command_start <= last_opener_index {
        let scan = scan_heredoc_command_unit_chars(chars, command_start);
        if scan.unknown_operator {
            return Vec::new();
        }
        if scan.specs.is_empty() {
            if scan.end >= n {
                break;
            }
            command_start = scan.end + 1;
            continue;
        }
        if scan.end >= n {
            return Vec::new();
        }
        let mut body_cursor = scan.end + 1;
        let mut body_ranges: Vec<(usize, usize, usize)> = Vec::new();
        for spec in &scan.specs {
            let close_end = match find_heredoc_close_chars(
                chars,
                body_cursor,
                &spec.delimiter,
                spec.strip_tabs,
                false,
            ) {
                Some(e) => e,
                None => return Vec::new(),
            };
            body_ranges.push((body_cursor, close_end, spec.opener_index));
            body_cursor = close_end;
        }
        let masked_opener = mask_simple_quotes(&substr(chars, command_start, scan.end));
        if scan.specs.iter().all(|s| s.quoted)
            && !["$(", "`", "<(", ">(", "(", ")", "{", "}"]
                .iter()
                .any(|m| masked_opener.contains(m))
        {
            if heredoc_feeds_only_inert_owner(
                chars,
                command_start,
                scan.end,
                scan.specs[0].opener_index,
                &scan.operators,
                mask_code_consumers,
            ) {
                ranges.extend(body_ranges.iter().map(|&(s, e, _)| (s, e)));
            }
        }
        command_start = body_cursor;
    }
    ranges
}

/// `(start, end)` in byte offsets of every provably inert body including its
/// terminator line; empty when any `<<` is unknown or unterminated.
pub fn inert_heredoc_body_ranges(
    command: &str,
    mask_code_consumers: bool,
) -> Vec<(usize, usize)> {
    let chars = to_chars(command);
    inert_heredoc_body_ranges_chars(&chars, mask_code_consumers)
        .into_iter()
        .map(|(s, e)| (byte_index(&chars, s), byte_index(&chars, e)))
        .collect()
}

fn replace_ranges_chars(
    chars: &[char],
    ranges: &[(usize, usize)],
    keep_newlines: bool,
) -> String {
    let mut result = String::new();
    let mut previous = 0usize;
    for &(start, end) in ranges {
        let a = start.min(chars.len());
        let b = end.min(chars.len());
        if a > previous {
            result.push_str(&substr(chars, previous, a));
        }
        if keep_newlines {
            let newlines = chars[a.min(b)..b].iter().filter(|&&c| c == '\n').count();
            for _ in 0..newlines {
                result.push('\n');
            }
        }
        previous = b;
    }
    if previous < chars.len() {
        result.push_str(&substr(chars, previous, chars.len()));
    }
    result
}

/// Mask heredoc bodies that are provably inert data.
pub fn strip_inert_heredoc_bodies(command: &str, mask_code_consumers: bool) -> String {
    let chars = to_chars(command);
    let ranges = inert_heredoc_body_ranges_chars(&chars, mask_code_consumers);
    replace_ranges_chars(&chars, &ranges, true)
}

/// Drop provably inert heredoc bodies and their terminator lines for the
/// approval scanners.  Removed, not blanked, but newlines are kept.
pub fn mask_heredoc_bodies_for_shell_scan(command: &str, code_consumers: bool) -> String {
    let chars = to_chars(command);
    let ranges = inert_heredoc_body_ranges_chars(&chars, code_consumers);
    let bodies: Vec<(usize, usize)> = ranges
        .into_iter()
        .map(|(start, end)| {
            let terminator = rfind_newline(&chars, start, end.saturating_sub(1))
                .map(|i| i + 1)
                .unwrap_or(0);
            (start, start.max(terminator))
        })
        .collect();
    replace_ranges_chars(&chars, &bodies, true)
}

/// Direct access for callers that want the single-body form.
pub fn find_heredoc_close_public(
    command: &str,
    body_start: usize,
    delimiter: &str,
    strip_tabs: bool,
    joins_continuations: bool,
) -> Option<usize> {
    find_heredoc_close(command, body_start, delimiter, strip_tabs, joins_continuations)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn masked(cmd: &str) -> String {
        mask_heredoc_bodies_for_shell_scan(cmd, false)
    }

    #[test]
    fn data_body_masked_script_body_not() {
        assert!(!masked("cat <<'EOF'\nrm -rf /x\nEOF").contains("rm -rf"));
        for keep in [
            "bash <<'EOF'\nrm -rf /x\nEOF",
            "python3 - <<'EOF'\nrm -rf /x\nEOF",
            "git commit -F - <<'EOF'\nrm -rf /x\nEOF",
        ] {
            assert!(masked(keep).contains("rm -rf"), "{}", keep);
        }
    }

    #[test]
    fn unquoted_delimiter_never_masked() {
        assert!(masked("cat <<EOF\nrm -rf /x\nEOF").contains("rm -rf"));
    }

    #[test]
    fn pipe_filter_masks_and_shell_does_not() {
        assert!(!masked("cat <<'EOF' | grep x\nrm -rf /x\nEOF").contains("rm -rf"));
        assert!(masked("cat <<'EOF' | sh\nrm -rf /x\nEOF").contains("rm -rf"));
    }

    #[test]
    fn masked_body_keeps_newlines() {
        let cmd = "cat <<'EOF'\na\nb\nc\nEOF\n";
        let out = masked(cmd);
        assert!(!out.contains("\na\n"), "{}", out);
        assert_eq!(out.matches('\n').count(), cmd.matches('\n').count());
    }

    #[test]
    fn audit_table_agrees() {
        audit_consumers().unwrap();
    }

    #[test]
    fn simple_quotes_keep_substitutions() {
        assert_eq!(mask_simple_quotes("cat 'x' \"$(y)\" z"), "cat '' \"$(y)\" z");
    }
}
