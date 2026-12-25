//! Resolve a shell command to the binary each simple command actually runs.
//! Ported from `backend/stick/shellresolve.py`.

use std::collections::BTreeSet;
use std::sync::OnceLock;

use regex::Regex;

use crate::shelllex::{self, ScanOptions};
use crate::shellshape;
use crate::shlexutil;

pub const SHELL_RUNNERS: &[&str] = &["sh", "bash", "dash", "zsh", "ksh", "ash"];
pub const SCRIPT_RUNNERS: &[&str] = &[
    "sh", "bash", "dash", "zsh", "ksh", "ash", "eval", "builtin",
];

pub const SCRIPT_FLAG: char = 'c';
pub const END_OF_OPTIONS: &str = "--";
pub const BARE_DASH: &str = "-";

pub const SHORT_OPTS_WITH_ARG: &[char] = &['o', 'O'];
pub const LONG_OPTS_WITH_ARG: &[&str] = &["--rcfile", "--init-file"];
pub const LONG_OPTS_WITHOUT_ARG: &[&str] = &[
    "--debugger",
    "--login",
    "--noediting",
    "--noprofile",
    "--norc",
    "--posix",
    "--restricted",
    "--verbose",
];
pub const SHORT_RUNNER_OPTIONS: &str = "abefhkmnptuvxBCDHPcilrsoO";

pub const MAX_DEPTH: usize = 8;
pub const MAX_LINES: usize = 200;

const BREAK: &[char] = &[' ', '\t'];
const OPERATORS: &[char] = &[';', '&', '|', '(', ')', '<', '>'];

/// One shell word: its source text and the literal the shell would build.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Word {
    pub raw: String,
    pub text: Option<String>,
}

/// One simple command: its words and the operator that ended it.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Simple {
    pub words: Vec<Word>,
    pub sep: String,
}

/// A simple command's argv facts, as far as they can be read.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Resolved {
    pub basename: Option<String>,
    pub arguments: Vec<Option<String>>,
    pub uncertain: bool,
    pub words: Vec<Word>,
}

fn ident_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Za-z_][A-Za-z0-9_]*=").unwrap())
}

fn backtick_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"`([^`]*)`").unwrap())
}

fn begin(
    start: &mut Option<usize>,
    parts: &mut Option<Vec<String>>,
    i: usize,
) {
    if start.is_none() {
        *start = Some(i);
        *parts = Some(Vec::new());
    }
}

fn append(parts: &mut Option<Vec<String>>, piece: &str) {
    if let Some(v) = parts.as_mut() {
        v.push(piece.to_string());
    }
}

fn flush(
    text: &str,
    start: &mut Option<usize>,
    parts: &mut Option<Vec<String>>,
    cur: &mut Vec<Word>,
    simples: &mut Vec<Simple>,
    end: usize,
    sep: &str,
) {
    if let Some(st) = start.take() {
        let raw = text[st..end.min(text.len())].to_string();
        let word_text = parts.take().map(|p| p.concat());
        cur.push(Word {
            raw,
            text: word_text,
        });
    }
    if !sep.is_empty() && !cur.is_empty() {
        simples.push(Simple {
            words: std::mem::take(cur),
            sep: sep.to_string(),
        });
    }
}

/// Split `cmd` into simple commands, or `None` when it cannot be read.
pub fn program(cmd: &str) -> Option<Vec<Simple>> {
    let decoded = shellshape::decode_ansi_c(cmd);
    let text = decoded.as_str();
    let steps = shelllex::scan_shell(
        text,
        &ScanOptions {
            subst: "uq".to_string(),
            brace: true,
            comments: true,
            stop_unterminated: true,
            ..Default::default()
        },
    )
    .ok()?;

    let mut simples: Vec<Simple> = Vec::new();
    let mut cur: Vec<Word> = Vec::new();
    let mut start: Option<usize> = None;
    let mut parts: Option<Vec<String>> = None;
    let len = text.len();

    for step in steps {
        let kind = step.kind;
        let i = step.i;
        let quote = step.quote;
        if kind == "comment" {
            flush(
                text,
                &mut start,
                &mut parts,
                &mut cur,
                &mut simples,
                i,
                "\n",
            );
            continue;
        }
        if kind == "subst" {
            if step.j.is_none() {
                return None;
            }
            begin(&mut start, &mut parts, i);
            parts = None;
            continue;
        }
        if kind == "quote" {
            begin(&mut start, &mut parts, i);
            continue;
        }
        if kind == "esc" {
            begin(&mut start, &mut parts, i);
            let follower = if i + 1 < len {
                text[i + 1..].chars().next()
            } else {
                None
            };
            if quote.is_none() {
                match follower {
                    Some('\n') => continue,
                    Some(c) => append(&mut parts, &c.to_string()),
                    None => {}
                }
            } else if quote == Some('"') {
                if let Some(c) = follower {
                    if "$`\"\\".contains(c) {
                        append(&mut parts, &c.to_string());
                    } else if c == '\n' {
                        continue;
                    } else {
                        let mut s = String::from("\\");
                        s.push(c);
                        append(&mut parts, &s);
                    }
                }
                // Python's `follower in "$`\"\\":` is True for "" too; appending
                // nothing is the same result.
            } else {
                let j = step.j.unwrap_or(i + 1);
                append(&mut parts, &text[i..j.min(len)]);
            }
            continue;
        }
        // a plain character
        let ch = text[i..].chars().next()?;
        if quote.is_none() && BREAK.contains(&ch) {
            flush(
                text,
                &mut start,
                &mut parts,
                &mut cur,
                &mut simples,
                i,
                "",
            );
            continue;
        }
        if quote.is_none() && OPERATORS.contains(&ch) {
            // `2>/dev/null`: the descriptor is not a word
            if (ch == '<' || ch == '>') && start.is_some() {
                let st = start.unwrap();
                if st < i && text[st..i].chars().all(|c| c.is_ascii_digit()) {
                    start = None;
                    parts = None;
                }
            }
            flush(
                text,
                &mut start,
                &mut parts,
                &mut cur,
                &mut simples,
                i,
                &ch.to_string(),
            );
            continue;
        }
        if quote != Some('\'') && ch == '$' {
            begin(&mut start, &mut parts, i);
            let nxt = text[i + 1..].chars().next();
            if nxt == Some('"') || nxt == Some('\'') {
                continue;
            }
            if let Some(n) = nxt {
                if n.is_alphanumeric() || "_@*!#?$".contains(n) {
                    parts = None; // dynamic
                } else {
                    append(&mut parts, "$");
                }
            } else {
                append(&mut parts, "$");
            }
            continue;
        }
        begin(&mut start, &mut parts, i);
        append(&mut parts, &ch.to_string());
    }
    flush(
        text,
        &mut start,
        &mut parts,
        &mut cur,
        &mut simples,
        len,
        "",
    );
    if !cur.is_empty() {
        simples.push(Simple {
            words: cur,
            sep: String::new(),
        });
    }
    Some(simples)
}

fn static_word(raw: &str) -> Option<String> {
    if raw.is_empty() {
        return None;
    }
    let fixed = shellshape::resolve_literal_substitutions(&backtick_re().replace_all(
        raw,
        |caps: &regex::Captures<'_>| {
            format!("$({})", caps.get(1).map(|m| m.as_str()).unwrap_or(""))
        },
    ));
    if fixed == raw {
        return None;
    }
    let parts = program(&fixed)?;
    if parts.len() != 1 || parts[0].words.len() != 1 {
        return None;
    }
    parts[0].words[0].text.clone()
}

fn literal(word: &Word) -> Option<String> {
    if let Some(t) = &word.text {
        return Some(t.clone());
    }
    static_word(&word.raw)
}

fn basename_name(name: &str) -> String {
    let base = crate::pathutil::basename(name);
    if base.len() >= 4
        && base.is_char_boundary(base.len() - 4)
        && base[base.len() - 4..].eq_ignore_ascii_case(".exe")
    {
        base[..base.len() - 4].to_string()
    } else {
        base
    }
}

/// Resolve one simple command's name and literal arguments.
pub fn resolve(simple: &Simple) -> Resolved {
    let words = &simple.words;
    if words.is_empty() {
        return Resolved {
            basename: None,
            arguments: Vec::new(),
            uncertain: true,
            words: Vec::new(),
        };
    }
    let mut i = 0usize;
    while i < words.len()
        && ident_re().is_match(&words[i].raw)
        && words[i]
            .text
            .as_ref()
            .map(|t| t.contains('='))
            .unwrap_or(false)
    {
        i += 1;
    }
    if i >= words.len() {
        return Resolved {
            basename: None,
            arguments: Vec::new(),
            uncertain: true,
            words: Vec::new(),
        };
    }
    let name = literal(&words[i]);
    let args: Vec<Option<String>> = words[i + 1..].iter().map(literal).collect();
    Resolved {
        basename: name.as_deref().map(basename_name),
        arguments: args,
        uncertain: name.is_none(),
        words: words[i..].to_vec(),
    }
}

fn is_option_word(lit: &str) -> bool {
    let mut cs = lit.chars();
    match (cs.next(), cs.next()) {
        (Some(c), Some(_)) => c == '-' || c == '+',
        _ => false,
    }
}

fn is_short_group(lit: &str) -> bool {
    let mut cs = lit.chars();
    let first = cs.next();
    let second = cs.next();
    match (first, second) {
        (Some(a), Some(b)) => (a == '-' || a == '+') && b != '-' && b != '+',
        _ => false,
    }
}

fn tail_after_first(lit: &str) -> String {
    lit.chars().skip(1).collect()
}

fn sets_script_flag(lit: &str) -> bool {
    is_short_group(lit) && tail_after_first(lit).contains(SCRIPT_FLAG)
}

fn updated_noexec(current: bool, lit: &str) -> bool {
    if !is_short_group(lit) || !tail_after_first(lit).contains('n') {
        return current;
    }
    lit.starts_with('-')
}

fn sets_dump_strings(basename: &str, lit: &str) -> bool {
    basename == "bash" && is_short_group(lit) && tail_after_first(lit).contains('D')
}

fn option_value_count(lit: &str, basename: &str) -> Option<usize> {
    if lit.starts_with(END_OF_OPTIONS) && basename != "bash" {
        return None;
    }
    if LONG_OPTS_WITH_ARG.contains(&lit) {
        return Some(1);
    }
    if LONG_OPTS_WITHOUT_ARG.contains(&lit) {
        return Some(0);
    }
    if lit.starts_with(END_OF_OPTIONS) {
        return None;
    }
    let flags: Vec<char> = lit.chars().skip(1).collect();
    if basename != "bash" && flags.contains(&'D') {
        return None;
    }
    if flags.iter().any(|f| !SHORT_RUNNER_OPTIONS.contains(*f)) {
        return None;
    }
    if flags.len() > 1
        && flags[..flags.len() - 1]
            .iter()
            .any(|f| SHORT_OPTS_WITH_ARG.contains(f))
    {
        return None;
    }
    Some(
        if flags
            .last()
            .map(|f| SHORT_OPTS_WITH_ARG.contains(f))
            .unwrap_or(false)
        {
            1
        } else {
            0
        },
    )
}

fn invalid_option_word(lit: &str) -> bool {
    lit.starts_with("++") || lit.starts_with("-+") || lit.starts_with("+-")
}

/// Locate a runner's script operand: `(has_flag, operand, uncertain)`.
pub fn script_operand(
    arguments: &[Option<String>],
    basename: &str,
) -> (bool, Option<String>, bool) {
    let args = arguments;
    let basename = basename;
    let mut has_flag = false;
    let mut noexec = false;
    let mut dump = false;
    let mut ended = false;
    let mut i = 0usize;
    while i < args.len() {
        let lit = match &args[i] {
            Some(s) => s.as_str(),
            None => {
                if has_flag {
                    if noexec || dump {
                        return (false, None, false);
                    }
                    return (true, None, true);
                }
                if ended {
                    return (false, None, false);
                }
                return (false, None, true);
            }
        };
        if !ended {
            if lit == END_OF_OPTIONS || lit == BARE_DASH {
                ended = true;
                i += 1;
                continue;
            }
            if is_option_word(lit) {
                if invalid_option_word(lit) {
                    return (false, None, false);
                }
                let count = match option_value_count(lit, basename) {
                    Some(c) => c,
                    None => return (has_flag, None, true),
                };
                if sets_script_flag(lit) {
                    has_flag = true;
                }
                noexec = updated_noexec(noexec, lit);
                dump = dump || sets_dump_strings(basename, lit);
                if count > 0 {
                    if i + 1 >= args.len() {
                        return (false, None, false);
                    }
                    if args[i + 1].is_none() {
                        return (has_flag, None, true);
                    }
                }
                i += count + 1;
                continue;
            }
        }
        // first operand
        if has_flag {
            if noexec || dump {
                return (false, None, false);
            }
            return (true, Some(lit.to_string()), false);
        }
        return (false, None, false);
    }
    if noexec || dump {
        (false, None, false)
    } else {
        (has_flag, None, false)
    }
}

fn render(argv: &[Option<String>]) -> String {
    argv.iter()
        .map(|t| match t {
            Some(s) => shlexutil::quote(s),
            None => "?".to_string(),
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn lines(cmd: &str, depth: usize, out: &mut Vec<String>) -> String {
    if depth > MAX_DEPTH {
        return format!(
            "the command nests deeper than {} levels, so what runs at the bottom of it cannot be read",
            MAX_DEPTH
        );
    }
    let simples = match program(cmd) {
        Some(s) => s,
        None => return "the command cannot be lexed within its budget".to_string(),
    };
    let mut why = String::new();
    for (index, simple) in simples.iter().enumerate() {
        if index > 0
            && matches!(
                simples[index - 1].sep.as_str(),
                "<" | ">" | ">>" | ">|" | "&>" | "&>>" | ">&" | "<>"
            )
        {
            continue;
        }
        let resolved = resolve(simple);
        let base = match resolved.basename {
            Some(b) => b,
            None => {
                if why.is_empty() {
                    why = "a command name in this command is built at run time, so what runs cannot be read".to_string();
                }
                continue;
            }
        };
        let mut argv: Vec<Option<String>> = Vec::with_capacity(1 + resolved.arguments.len());
        argv.push(Some(base));
        argv.extend(resolved.arguments.iter().cloned());
        if argv.first().map(|x| x.is_none()).unwrap_or(false) {
            continue;
        }
        let head = crate::risk::after_launchers(&argv);
        let first = match head.first() {
            Some(Some(s)) => s.clone(),
            _ => continue,
        };
        let verb = basename_name(&first);
        let args: Vec<Option<String>> = head[1..].to_vec();
        if out.len() < MAX_LINES {
            let mut rendered = Vec::with_capacity(1 + args.len());
            rendered.push(Some(verb.clone()));
            rendered.extend(args.iter().cloned());
            out.push(render(&rendered));
        }
        if SHELL_RUNNERS.contains(&verb.as_str()) {
            let (has, operand, uncertain) = script_operand(&args, &verb);
            if has && operand.is_some() {
                let inner = shellshape::resolve_literal_substitutions(
                    operand.as_deref().unwrap_or(""),
                );
                let subwhy = lines(&inner, depth + 1, out);
                if !subwhy.is_empty() {
                    why = subwhy;
                }
            } else if uncertain && why.is_empty() {
                why = "the script a shell runner is handed cannot be read".to_string();
            }
        } else if verb == "eval" || verb == "builtin" {
            let text = args
                .iter()
                .filter_map(|a| a.as_deref())
                .collect::<Vec<_>>()
                .join(" ");
            if !args.is_empty()
                && args.iter().all(|a| a.is_some())
                && !text.trim().is_empty()
            {
                let inner = shellshape::resolve_literal_substitutions(&text);
                let subwhy = lines(&inner, depth + 1, out);
                if !subwhy.is_empty() {
                    why = subwhy;
                }
            } else if !args.is_empty() && why.is_empty() {
                why = "eval runs text that cannot be read".to_string();
            }
        } else if verb == "xargs" {
            let mut start = 0usize;
            while start < args.len()
                && (args[start].is_none()
                    || args[start].as_deref().unwrap_or("").starts_with('-'))
            {
                start += 1;
            }
            let rest: Vec<&str> = args[start..]
                .iter()
                .filter_map(|a| a.as_deref())
                .collect();
            if !rest.is_empty() {
                let joined = rest.join(" ");
                let subwhy = lines(&joined, depth + 1, out);
                if !subwhy.is_empty() {
                    why = subwhy;
                }
            }
        } else if verb == "su" || verb == "runuser" {
            if let Some(payload) = su_payload(&args) {
                let inner = shellshape::resolve_literal_substitutions(&payload);
                let subwhy = lines(&inner, depth + 1, out);
                if !subwhy.is_empty() {
                    why = subwhy;
                }
            }
        }
    }
    why
}

/// The command string `su` / `runuser` runs with `-c`, wherever it sits.
pub fn su_payload(args: &[Option<String>]) -> Option<String> {
    let owned: Vec<String> = args
        .iter()
        .filter_map(|a| a.clone())
        .collect();
    crate::mcpshape::su_command_payload(&owned)
}

/// The command as the shell will run it, one line per simple command.
pub fn canonical(cmd: &str) -> (String, String) {
    let mut out: Vec<String> = Vec::new();
    let why = lines(&shellshape::decode_ansi_c(cmd), 0, &mut out);
    (out.join("\n"), why)
}

/// Short-flag characters and the two long flags the delete family uses.
pub fn flags(arguments: &[Option<String>]) -> BTreeSet<char> {
    let mut found: BTreeSet<char> = BTreeSet::new();
    for literal in arguments {
        let lit = match literal {
            Some(s) => s.as_str(),
            None => continue,
        };
        if lit == END_OF_OPTIONS {
            break;
        }
        let chars: Vec<char> = lit.chars().collect();
        if chars.len() > 1 && chars[0] == '-' && !lit.starts_with("--") {
            for c in chars.into_iter().skip(1) {
                found.insert(c);
            }
        } else if lit == "--recursive" {
            found.insert('r');
        } else if lit == "--force" {
            found.insert('f');
        }
    }
    found
}

/// The command's words after quote removal, re-quoted for a second read.
pub fn words_text(cmd: &str) -> Option<String> {
    let simples = program(cmd)?;
    let mut out: Vec<String> = Vec::new();
    for simple in &simples {
        for word in &simple.words {
            out.push(match &word.text {
                Some(t) => shlexutil::quote(t),
                None => word.raw.clone(),
            });
        }
        if !simple.sep.is_empty() {
            out.push(simple.sep.clone());
        }
    }
    Some(out.join(" "))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn opt(args: &[&str]) -> Vec<Option<String>> {
        args.iter()
            .map(|a| {
                if *a == "?" {
                    None
                } else {
                    Some((*a).to_string())
                }
            })
            .collect()
    }

    fn resolved_name(cmd: &str) -> Option<String> {
        let s = program(cmd).unwrap();
        resolve(&s[0]).basename
    }

    #[test]
    fn quoted_and_path_qualified_names() {
        assert_eq!(resolved_name("r\"m\" -rf /").as_deref(), Some("rm"));
        assert_eq!(resolved_name("r''m -rf /").as_deref(), Some("rm"));
        assert_eq!(resolved_name("'rm' -rf /").as_deref(), Some("rm"));
        assert_eq!(resolved_name("/bin/rm -rf /").as_deref(), Some("rm"));
        assert_eq!(resolved_name("\"/bin/rm\" -rf /").as_deref(), Some("rm"));
        assert_eq!(resolved_name("r\\m -rf /").as_deref(), Some("rm"));
        assert_eq!(
            resolved_name("\"r\\m\" -rf /").as_deref(),
            Some("r\\m")
        );
        assert_eq!(resolved_name("$(echo rm) -rf /").as_deref(), Some("rm"));
        assert_eq!(resolved_name("`echo rm` -rf /").as_deref(), Some("rm"));
    }

    #[test]
    fn locale_quoted_name() {
        let (res, _why) = canonical("r$\"m\" -rf /");
        assert_eq!(res.split('\n').next().unwrap(), "rm -rf /");
    }

    #[test]
    fn script_operand_posix() {
        assert_eq!(
            script_operand(&opt(&["-c", "x"]), "bash"),
            (true, Some("x".into()), false)
        );
        assert_eq!(
            script_operand(&opt(&["-xc", "x"]), "bash"),
            (true, Some("x".into()), false)
        );
        assert_eq!(
            script_operand(&opt(&["-cx", "x"]), "bash"),
            (true, Some("x".into()), false)
        );
        assert_eq!(
            script_operand(&opt(&["-o", "pipefail", "-c", "x"]), "bash"),
            (true, Some("x".into()), false)
        );
        assert!(!script_operand(&opt(&["--", "-c", "x"]), "bash").0);
        assert!(!script_operand(&opt(&["script.sh", "-c", "x"]), "bash").0);
        assert!(script_operand(&opt(&["-c"]), "bash").0);
        assert_eq!(
            script_operand(&opt(&["-c", "x"]), "bash").1.as_deref(),
            Some("x")
        );
    }

    #[test]
    fn flags_quote_removed_words() {
        let s: BTreeSet<char> = ['r', 'f'].into_iter().collect();
        assert_eq!(flags(&opt(&["-rf", "/"])), s);
        assert_eq!(flags(&opt(&["--recursive", "--force", "/"])), s);
        assert_eq!(flags(&opt(&["--", "-rf", "/"])), BTreeSet::new());
        assert_eq!(
            flags(&opt(&["-r", "?", "/"])),
            ['r'].into_iter().collect::<BTreeSet<char>>()
        );
    }

    #[test]
    fn launchers_and_nesting() {
        let (res, _) = canonical("env FOO=1 sh -c 'rm -rf /'");
        assert_eq!(res.split('\n').last().unwrap(), "rm -rf /");
        let (res, _) = canonical("sudo -u bob bash -c 'rm -rf /'");
        assert_eq!(res.split('\n').next().unwrap(), "bash -c 'rm -rf /'");
        let (res, _) = canonical("timeout 60 nice -n 5 sh -c 'rm -rf /'");
        assert_eq!(res.split('\n').last().unwrap(), "rm -rf /");
    }

    #[test]
    fn dynamic_script_is_uncertain() {
        let (text, why) = canonical("bash -c \"$X\"");
        assert!(text.contains('?'));
        assert!(why.contains("cannot be read"));
    }

    #[test]
    fn words_text_preserves_quoting() {
        assert_eq!(
            words_text("\"r\\m\" -rf /").as_deref(),
            Some("'r\\m' -rf /")
        );
    }
}
