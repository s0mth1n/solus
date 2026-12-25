//! Find the program a command really runs.
//! Ported from `backend/stick/shellgate/resolve.py`.

use crate::shlexutil;

use super::ast_view::{plain_word, Command, Word};

pub const MAX_WRAPPER_DEPTH: usize = 8;

pub fn wrapper_options(base: &str) -> Option<&'static [(&'static str, usize)]> {
    Some(match base {
        "env" => &[
            ("-i", 0),
            ("--ignore-environment", 0),
            ("-u", 1),
            ("--unset", 1),
            ("-C", 1),
            ("--chdir", 1),
        ],
        "sudo" => &[
            ("-E", 0),
            ("-H", 0),
            ("-i", 0),
            ("-n", 0),
            ("-S", 0),
            ("-u", 1),
            ("--user", 1),
            ("-g", 1),
            ("--group", 1),
            ("-D", 1),
            ("--chdir", 1),
        ],
        "builtin" => &[],
        "command" => &[("-p", 0), ("-v", 0), ("-V", 0)],
        "time" => &[("-p", 0)],
        "timeout" => &[
            ("--foreground", 0),
            ("--preserve-status", 0),
            ("--verbose", 0),
            ("-k", 1),
            ("--kill-after", 1),
            ("-s", 1),
            ("--signal", 1),
        ],
        "exec" => &[("-a", 1), ("-c", 0), ("-l", 0)],
        "nice" => &[("-n", 1), ("--adjustment", 1)],
        "nohup" => &[],
        "chroot" => &[("--userspec", 1), ("--groups", 1), ("--skip-chdir", 0)],
        "busybox" => &[],
        "toybox" => &[],
        "setsid" => &[
            ("-f", 0),
            ("--fork", 0),
            ("-c", 0),
            ("--ctty", 0),
            ("-w", 0),
            ("--wait", 0),
        ],
        "stdbuf" => &[
            ("-i", 1),
            ("--input", 1),
            ("-o", 1),
            ("--output", 1),
            ("-e", 1),
            ("--error", 1),
        ],
        "strace" => &[("-f", 0), ("-o", 1), ("-e", 1), ("-p", 1), ("-s", 1)],
        "prlimit" => &[
            ("-p", 1),
            ("--pid", 1),
            ("-o", 1),
            ("--output", 1),
            ("--nproc", 1),
            ("--nofile", 1),
            ("--as", 1),
            ("--core", 1),
            ("--cpu", 1),
            ("--data", 1),
            ("--fsize", 1),
            ("--locks", 1),
            ("--memlock", 1),
            ("--msgqueue", 1),
            ("--nice", 1),
            ("--rss", 1),
            ("--rtprio", 1),
            ("--rttime", 1),
            ("--sigpending", 1),
            ("--stack", 1),
            ("--help", 0),
            ("--version", 0),
        ],
        "flock" => &[
            ("-w", 1),
            ("--wait", 1),
            ("-E", 1),
            ("--timeout", 1),
            ("--conflict-exit-code", 1),
            ("-s", 0),
            ("-x", 0),
            ("-n", 0),
            ("-u", 0),
            ("-e", 0),
            ("-o", 0),
            ("--shared", 0),
            ("--exclusive", 0),
            ("--nonblock", 0),
            ("--unlock", 0),
            ("--close", 0),
            ("--no-fork", 0),
            ("--verbose", 0),
        ],
        "unbuffer" => &[("-p", 0)],
        "screen" => &[
            ("-S", 1),
            ("--session-name", 1),
            ("-c", 1),
            ("-t", 1),
            ("-s", 1),
            ("-p", 1),
            ("-d", 0),
            ("-m", 0),
            ("-r", 0),
            ("-x", 0),
            ("-D", 0),
            ("-R", 0),
            ("-q", 0),
            ("-X", 1),
            ("--help", 0),
            ("--version", 0),
        ],
        _ => return None,
    })
}

fn is_assignment_wrapper(base: &str) -> bool {
    matches!(base, "env" | "sudo")
}

fn prefix_operands(base: &str) -> usize {
    match base {
        "timeout" | "chroot" | "flock" => 1,
        _ => 0,
    }
}

fn is_query_option(base: &str, literal: &str) -> bool {
    base == "command" && (literal == "-v" || literal == "-V")
}

pub const SHELL_RUNNERS: &[&str] = &[
    "sh", "bash", "zsh", "dash", "ksh", "ash", "mksh", "yash", "fish", "csh",
    "tcsh",
];

pub fn inline_code_flags(base: &str) -> Option<&'static [&'static str]> {
    Some(match base {
        "python" | "python2" | "python3" => &["-c"],
        "node" => &["-e", "--eval", "-p", "--print"],
        "perl" => &["-e", "-E"],
        "ruby" => &["-e"],
        "php" => &["-r"],
        "lua" => &["-e"],
        "deno" => &["eval"],
        _ => return None,
    })
}

pub fn is_inline_code_interpreter(base: &str) -> bool {
    inline_code_flags(base).is_some()
}

pub const COMMAND_RUNNERS: &[&str] = &["xargs", "parallel", "watch", "envsubst"];

#[derive(Clone, Debug)]
pub struct Resolved {
    pub basename: Option<String>,
    pub args: Vec<Option<String>>,
    pub words: Vec<Word>,
    pub uncertain: bool,
    pub chain: Vec<String>,
}

impl Resolved {
    pub fn literal_args(&self) -> Vec<String> {
        self.args.iter().filter_map(|a| a.clone()).collect()
    }

    pub fn has_dynamic_args(&self) -> bool {
        self.words.iter().any(|w| w.dynamic)
    }
}

fn basename_of(name: Option<&Word>) -> Option<String> {
    let literal = name.and_then(|w| w.literal())?;
    let base = crate::pathutil::basename(&literal);
    if base.is_empty() {
        None
    } else {
        Some(base)
    }
}

fn skip_wrapper(base: &str, words: &[Word]) -> Option<usize> {
    let options = wrapper_options(base)?;
    let mut i = 0usize;
    let mut seen_prefix = 0usize;
    let mut ended = false;
    while i < words.len() {
        let word = &words[i];
        let Some(literal) = word.literal() else {
            return None;
        };
        if is_query_option(base, &literal) {
            return Some(words.len());
        }
        if !ended && literal == "--" {
            ended = true;
            i += 1;
            continue;
        }
        if !ended && literal.starts_with('-') && literal != "-" {
            if is_assignment_wrapper(base)
                && literal.contains('=')
                && !literal.starts_with("--")
            {
                i += 1;
                continue;
            }
            if let Some((_, n)) = options.iter().find(|(k, _)| *k == literal) {
                i += 1 + *n;
                continue;
            }
            let chars: Vec<char> = literal.chars().collect();
            if chars.len() > 2 && !literal.starts_with("--") {
                let grouped = format!("-{}", chars[chars.len() - 1]);
                if let Some((_, n)) = options.iter().find(|(k, _)| *k == grouped) {
                    if *n > 0 {
                        i += 1 + *n;
                        continue;
                    }
                }
            }
            i += 1;
            continue;
        }
        if literal.contains('=') && is_assignment_wrapper(base) && !literal.starts_with('=') {
            i += 1;
            continue;
        }
        if seen_prefix < prefix_operands(base) {
            seen_prefix += 1;
            i += 1;
            continue;
        }
        break;
    }
    if i < words.len() {
        Some(i)
    } else {
        None
    }
}

fn expand_env_split(words: &[Word]) -> Vec<Word> {
    let mut out: Vec<Word> = Vec::new();
    let mut i = 0usize;
    while i < words.len() {
        let word = &words[i];
        let literal = word.literal();
        let mut value: Option<String> = None;
        let mut consumed = 1usize;
        match literal.as_deref() {
            Some("-S") | Some("--split-string") if i + 1 < words.len() => {
                value = words[i + 1].literal();
                consumed = 2;
            }
            Some(lit) if lit.starts_with("-S") && !lit.starts_with("--") => {
                value = Some(lit[2..].to_string());
            }
            Some(lit) if lit.starts_with("--split-string=") => {
                value = lit.split_once('=').map(|(_, v)| v.to_string());
            }
            _ => {}
        }
        match value {
            None => {
                out.push(word.clone());
                i += 1;
            }
            Some(v) => {
                let parts = match shlexutil::split(&v) {
                    Ok(parts) => parts,
                    Err(_) => v.split_whitespace().map(|s| s.to_string()).collect(),
                };
                for part in parts {
                    out.push(plain_word(&part));
                }
                i += consumed;
            }
        }
    }
    out
}

fn resolve_depth(command: &Command, depth: usize) -> Resolved {
    let Some(base) = basename_of(command.name.as_ref()) else {
        return Resolved {
            basename: None,
            args: command.args.iter().map(|w| w.literal()).collect(),
            words: command.args.clone(),
            uncertain: true,
            chain: Vec::new(),
        };
    };
    if depth >= MAX_WRAPPER_DEPTH {
        return Resolved {
            basename: Some(base.clone()),
            args: command.args.iter().map(|w| w.literal()).collect(),
            words: command.args.clone(),
            uncertain: true,
            chain: vec![base],
        };
    }
    if wrapper_options(&base).is_some() {
        let mut args = command.args.clone();
        if base == "env" {
            args = expand_env_split(&args);
        }
        let index = skip_wrapper(&base, &args);
        if index.is_none() || index.unwrap() >= args.len() {
            return Resolved {
                basename: Some(base.clone()),
                args: command.args.iter().map(|w| w.literal()).collect(),
                words: command.args.clone(),
                uncertain: true,
                chain: vec![base],
            };
        }
        let idx = index.unwrap();
        let inner = &args[idx..];
        let inner_command = Command {
            name: Some(inner[0].clone()),
            args: inner[1..].to_vec(),
            redirects: command.redirects.clone(),
            text: command.text.clone(),
            cwd: command.cwd.clone(),
            substitutions: command.substitutions.clone(),
        };
        let resolved = resolve_depth(&inner_command, depth + 1);
        let mut chain = vec![base];
        chain.extend(resolved.chain);
        return Resolved {
            basename: resolved.basename,
            args: resolved.args,
            words: resolved.words,
            uncertain: resolved.uncertain,
            chain,
        };
    }
    Resolved {
        basename: Some(base.clone()),
        args: command.args.iter().map(|w| w.literal()).collect(),
        words: command.args.clone(),
        uncertain: false,
        chain: vec![base],
    }
}

pub fn resolve(command: Command) -> Resolved {
    resolve_depth(&command, 0)
}

pub fn resolve_ref(command: &Command) -> Resolved {
    resolve_depth(command, 0)
}
