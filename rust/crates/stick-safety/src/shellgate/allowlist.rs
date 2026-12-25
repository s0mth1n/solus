//! The provably boring side: commands that cannot write, delete, or execute.
//!
//! Ported from `backend/stick/shellgate/allowlist.py` (originally from OpenAI
//! Codex `codex-rs/shell-command/src/command_safety/is_safe_command.rs`,
//! Apache-2.0).
//!
//! `env`, `printenv`, and `ps` are deliberately NOT here: each prints text the
//! owner did not write (provider keys in env, command-line secrets in ps).

use super::ast_view::{Command, Program};
use super::resolve::Resolved;

pub const KNOWN_SAFE: &[&str] = &[
    "basename", "cal", "cat", "cd", "cmp", "column", "cut", "date", "df",
    "diff", "dirname", "du", "echo", "expr", "false", "file", "grep", "head",
    "id", "jq", "ls", "md5sum", "nl", "paste", "printf", "pwd", "readlink",
    "realpath", "rev", "seq", "sha1sum", "sha256sum", "sort", "stat", "tail",
    "tree", "tr", "true", "uname", "uniq", "wc", "which", "whoami", "xxd",
];

pub const SAFE_GIT_SUBCOMMANDS: &[&str] = &[
    "status", "log", "diff", "show", "blame", "rev-parse", "describe",
    "shortlog", "ls-files", "ls-tree", "cat-file", "grep", "remote", "config",
    "branch", "tag", "stash", "worktree",
];

const UNSAFE_FIND_OPTIONS: &[&str] = &[
    "-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls", "-fprint",
    "-fprint0", "-fprintf",
];

const UNSAFE_RG_OPTIONS: &[&str] = &["--pre", "--hostname-bin", "--pre-glob"];

const UNSAFE_BASE64_OPTIONS: &[&str] = &["-o", "--output"];

const UNSAFE_GIT_FLAGS: &[&str] = &[
    "--force", "-f", "--hard", "--delete", "-D", "-d", "--prune", "--mirror",
    "--bare", "--exec", "--upload-pack", "--receive-pack",
];

fn arg_texts(res: &Resolved) -> Vec<&str> {
    res.args.iter().filter_map(|a| a.as_deref()).collect()
}

fn safe_git(args: &[&str]) -> bool {
    if args.is_empty() {
        return false;
    }
    let mut sub: Option<&str> = None;
    let mut rest: &[&str] = &[];
    let mut i = 0usize;
    while i < args.len() {
        let arg = args[i];
        if arg == "-C" {
            i += 2;
            continue;
        }
        if arg.starts_with("-c") {
            i += if arg == "-c" { 2 } else { 1 };
            continue;
        }
        if arg.starts_with('-') {
            i += 1;
            continue;
        }
        sub = Some(arg);
        rest = &args[i + 1..];
        break;
    }
    let Some(sub) = sub else {
        return false;
    };
    if !SAFE_GIT_SUBCOMMANDS.contains(&sub) {
        return false;
    }
    if matches!(sub, "branch" | "tag" | "stash" | "worktree" | "remote" | "config") {
        if rest.iter().any(|f| UNSAFE_GIT_FLAGS.contains(f)) {
            return false;
        }
        if sub == "config"
            && rest
                .iter()
                .any(|a| matches!(*a, "--unset" | "--add" | "--replace-all"))
        {
            return false;
        }
        if sub == "stash" {
            if let Some(first) = rest.first() {
                if !matches!(*first, "list" | "show") {
                    return false;
                }
            }
        }
        if sub == "branch"
            && rest
                .iter()
                .any(|a| matches!(*a, "-m" | "-M" | "-c" | "-C"))
        {
            return false;
        }
        if sub == "tag" && rest.iter().any(|a| matches!(*a, "-a" | "-s" | "-d")) {
            return false;
        }
        if sub == "worktree" {
            if let Some(first) = rest.first() {
                if *first != "list" {
                    return false;
                }
            }
        }
        if sub == "remote" {
            if let Some(first) = rest.first() {
                if !matches!(*first, "-v" | "show" | "get-url") {
                    return false;
                }
            }
        }
    }
    true
}

fn safe_single(res: &Resolved) -> bool {
    let Some(base) = res.basename.as_deref() else {
        return false;
    };
    if res.uncertain {
        return false;
    }
    let args = arg_texts(res);
    if res.has_dynamic_args()
        && matches!(
            base,
            "find" | "rg" | "base64" | "sort" | "sed" | "git" | "xargs"
        )
    {
        return false;
    }
    match base {
        "find" => !args.iter().any(|o| UNSAFE_FIND_OPTIONS.contains(o)),
        "rg" => !args
            .iter()
            .any(|o| UNSAFE_RG_OPTIONS.contains(o) || o.starts_with("--pre=")),
        "base64" => !args.iter().any(|o| {
            UNSAFE_BASE64_OPTIONS.contains(o)
                || o.starts_with("--output=")
                || (o.starts_with("-o") && *o != "-o")
        }),
        "sort" => !args
            .iter()
            .any(|o| matches!(*o, "-o" | "--output") || o.starts_with("--output=")),
        "sed" => !args.iter().any(|o| {
            o.starts_with("-i") || o.starts_with("--in-place") || *o == "-s"
        }),
        "git" => safe_git(&args),
        "cd" => true,
        _ => KNOWN_SAFE.contains(&base),
    }
}

/// True only when every command and every redirect is provably boring.
pub fn is_known_safe(program: &Program, resolved: &[(Command, Resolved)]) -> bool {
    if program.has_error || resolved.is_empty() {
        return false;
    }
    for (command, res) in resolved {
        for redirect in &command.redirects {
            if matches!(
                redirect.op.as_str(),
                ">" | ">>" | "&>" | "&>>" | ">&" | ">|" | "<>"
            ) {
                return false;
            }
        }
        if !safe_single(res) {
            return false;
        }
    }
    true
}
