//! Span-keeping shell lexer: quote state, escapes and substitutions.
//! Ported from `backend/stick/shelllex.py`.

use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScanBudgetExceeded(pub String);

impl fmt::Display for ScanBudgetExceeded {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for ScanBudgetExceeded {}

pub const DEFAULT_UNITS: usize = 4_000_000;
pub const UNITS_PER_CHAR: usize = 16;

/// The ceiling: fixed allowance plus a per-character one.
pub fn budget_for(text: &str) -> usize {
    DEFAULT_UNITS + UNITS_PER_CHAR * text.chars().count()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Step {
    pub kind: &'static str,
    pub i: usize,
    pub j: Option<usize>,
    pub quote: Option<char>,
}

#[derive(Debug, Clone)]
pub struct ScanOptions {
    pub start: usize,
    pub end: Option<usize>,
    pub subst: String,
    pub brace: bool,
    pub stop_unterminated: bool,
    pub naive_backtick: bool,
    pub comments: bool,
    pub units: Option<usize>,
}

impl Default for ScanOptions {
    fn default() -> Self {
        Self {
            start: 0,
            end: None,
            subst: String::new(),
            brace: false,
            stop_unterminated: false,
            naive_backtick: false,
            comments: false,
            units: None,
        }
    }
}

fn next_boundary(text: &str, i: usize, limit: usize) -> usize {
    if i >= limit {
        return limit;
    }
    let mut it = text[i..limit].char_indices();
    if it.next().is_some() {
        if let Some((n, _)) = it.next() {
            i + n
        } else {
            limit
        }
    } else {
        limit
    }
}

fn char_after(text: &str, i: usize, limit: usize, n: usize) -> Option<char> {
    let mut it = text[i..limit].chars();
    it.next()?;
    it.nth(n - 1)
}

fn starts_with_at(text: &str, i: usize, pat: &str, limit: usize) -> bool {
    i + pat.len() <= limit && text[i..limit].starts_with(pat)
}

fn subst_enabled(quote: Option<char>, subst: &str) -> bool {
    let key = if quote.is_some() { 'q' } else { 'u' };
    subst.contains(key)
}

/// Yield lexical steps over `text` in `opts.start..opts.end`.
pub fn scan_shell(text: &str, opts: &ScanOptions) -> Result<Vec<Step>, ScanBudgetExceeded> {
    let n = opts.end.unwrap_or(text.len()).min(text.len());
    let mut steps = Vec::new();
    let mut quote: Option<char> = None;
    let mut i = opts.start;
    let mut remaining: i64 = opts.units.map(|u| u as i64).unwrap_or_else(|| budget_for(text) as i64);
    while i < n {
        remaining -= 1;
        if remaining < 0 {
            let used = opts.units.unwrap_or_else(|| budget_for(text));
            return Err(ScanBudgetExceeded(format!(
                "one scan spent its {used} unit budget"
            )));
        }
        let ch = text[i..].chars().next().unwrap();
        let mut kind: &'static str = "char";
        let mut j = next_boundary(text, i, n);
        let is_comment_start = opts.comments
            && quote.is_none()
            && text[i..].starts_with('#')
            && crate::shellshape::is_shell_comment_start(text, i);
        if is_comment_start {
            kind = "comment";
            j = match text[i..n].find('\n') {
                Some(k) => i + k,
                None => n,
            };
        } else if quote != Some('\'') && ch == '\\' && char_after(text, i, n, 1).is_some() {
            kind = "esc";
            // After the escaped character.
            let next = next_boundary(text, i, n);
            j = next_boundary(text, next, n);
        } else if Some(ch) == quote || (quote.is_none() && (ch == '\'' || ch == '"')) {
            kind = "quote";
        } else if quote != Some('\'')
            && subst_enabled(quote, &opts.subst)
            && (ch == '`'
                || starts_with_at(text, i, "$(", n)
                || (opts.brace && quote.is_none() && starts_with_at(text, i, "${", n)))
        {
            let close: Option<usize> = if ch == '`' {
                if opts.naive_backtick {
                    // text.find("`", i + 1) + 1 or None
                    let after = next_boundary(text, i, n);
                    text[after..n].find('`').map(|k| after + k + 1)
                } else {
                    scan_backtick_end(text, i, n)
                }
            } else if starts_with_at(text, i, "$(", n) {
                let (c, spent) = scan_dollar_paren_end(text, i, n, remaining.max(0) as usize)?;
                remaining -= spent as i64;
                c
            } else {
                let after = next_boundary(text, next_boundary(text, i, n), n);
                text[after..n].find('}').map(|k| after + k + 1)
            };
            if let Some(c) = close {
                kind = "subst";
                j = c;
            } else if opts.stop_unterminated {
                steps.push(Step {
                    kind: "subst",
                    i,
                    j: None,
                    quote,
                });
                return Ok(steps);
            }
        }
        steps.push(Step {
            kind,
            i,
            j: Some(j),
            quote,
        });
        if kind == "quote" {
            quote = if quote.is_some() { None } else { Some(ch) };
        }
        i = j;
    }
    Ok(steps)
}

/// `scan_shell` with the common defaults, expanding substitutions only where
/// requested via `subst`.
pub fn scan_shell_simple(text: &str, subst: &str, brace: bool, comments: bool) -> Result<Vec<Step>, ScanBudgetExceeded> {
    scan_shell(
        text,
        &ScanOptions {
            subst: subst.to_string(),
            brace,
            comments,
            ..Default::default()
        },
    )
}

fn scan_dollar_paren_end(
    command: &str,
    start: usize,
    limit: usize,
    budget: usize,
) -> Result<(Option<usize>, usize), ScanBudgetExceeded> {
    // start points at `$`; track quote/escape state without allocating or
    // swallowing `ScanBudgetExceeded`.
    let mut depth: isize = 1;
    let mut i = start + 2;
    let mut quote: Option<char> = None;
    let mut spent = 0usize;
    let mut remaining = budget as i64;
    while i < limit {
        remaining -= 1;
        spent += 1;
        if remaining < 0 {
            return Err(ScanBudgetExceeded(format!(
                "one scan spent its {budget} unit budget"
            )));
        }
        let ch = command[i..].chars().next().unwrap();
        let mut j = next_boundary(command, i, limit);
        if quote != Some('\'') && ch == '\\' && char_after(command, i, limit, 1).is_some() {
            j = next_boundary(command, j, limit);
        } else if Some(ch) == quote || (quote.is_none() && (ch == '\'' || ch == '"')) {
            quote = if quote.is_some() { None } else { Some(ch) };
        } else if quote.is_none() {
            if starts_with_at(command, i, "$(", limit) {
                depth += 1;
            }
            if ch == ')' {
                depth -= 1;
                if depth == 0 {
                    return Ok((Some(j), spent));
                }
            }
        }
        i = j;
    }
    Ok((None, spent))
}

fn scan_backtick_end(command: &str, start: usize, limit: usize) -> Option<usize> {
    let mut j = next_boundary(command, start, limit);
    while j < limit {
        let ch = command[j..].chars().next()?;
        if ch == '\\' {
            let nxt = next_boundary(command, j, limit);
            if nxt >= limit {
                return None;
            }
            j = next_boundary(command, nxt, limit);
            continue;
        }
        if ch == '`' {
            return Some(next_boundary(command, j, limit));
        }
        j = next_boundary(command, j, limit);
    }
    None
}

// Public aliases corresponding to the Python helper names.
pub fn scan_dollar_paren_end_public(command: &str, start: usize) -> Option<usize> {
    scan_dollar_paren_end(command, start, command.len(), budget_for(command))
        .ok()
        .and_then(|(c, _)| c)
}

pub fn scan_backtick_end_public(command: &str, start: usize) -> Option<usize> {
    scan_backtick_end(command, start, command.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dollar_paren_propagates_budget_and_handles_nested_quotes() {
        let cmd = "echo \"$(printf ')' ; echo hi | sh)\"";
        let end = scan_dollar_paren_end_public(cmd, 6).unwrap();
        assert_eq!(&cmd[6..end], "$(printf ')' ; echo hi | sh)");

        let opts = ScanOptions {
            subst: "u".to_string(),
            units: Some(5),
            ..Default::default()
        };
        assert!(scan_shell("$(aaaaaaaaaaaaaaaaaaaa)", &opts).is_err());
    }
}
