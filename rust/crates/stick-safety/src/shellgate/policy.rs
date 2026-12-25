//! The decision the shell tool asks for.
//! Ported from `backend/stick/shellgate/policy.py`.

use std::collections::BTreeSet;
use std::sync::Arc;

use crate::pathutil;

use super::allowlist::is_known_safe;
use super::ast_view::{iter_commands, parse, Command, Word};
use super::rails::{classify_program, decision, Context, Decision, ALLOW, ASK};
use super::resolve::{
    inline_code_flags, resolve_ref, Resolved, COMMAND_RUNNERS, SHELL_RUNNERS,
};
use super::substitute::static_script_text;

pub const MAX_SCRIPT_DEPTH: usize = 3;

pub const BLIND_SPOTS: &[&str] = &[
    "Code passed as a literal string to an interpreter (python -c, node -e) is not read: the sandbox holds it and the path gate sees the paths it names. Code built at run time is asked about, because even the text is unknown.",
    "A command substitution that prints a fixed string (echo or printf with literal arguments) is resolved and read as the script it becomes; one that prints anything else is asked about, not guessed.",
    "A literal pipeline source (echo '...' | bash) is not resolved into the script; only the substitution form is.",
    "A program whose name comes from a variable ($CMD, eval \"$X\") is asked about, never judged.",
    "Only commands inside the same pipeline or substitution are linked. curl -o f https://x && bash f is two commands and is not refused.",
    "Network traffic is not inspected: a command that reads a file and sends it somewhere is not caught by this layer.",
    "Symlinks and races are not followed: containment is the sandbox's job (bubblewrap), not this classifier's.",
    "A script run as a file (bash setup.sh) is only inspected when a loader is supplied and the file is inside the workspace.",
];

pub type ScriptLoader = Arc<dyn Fn(&str) -> Option<String> + Send + Sync>;

#[derive(Clone)]
pub struct Config {
    pub ask_on_inline_code: bool,
    pub script_loader: Option<ScriptLoader>,
    pub max_script_depth: usize,
    pub private_tmp: bool,
    pub resolve_substitutions: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            ask_on_inline_code: true,
            script_loader: None,
            max_script_depth: MAX_SCRIPT_DEPTH,
            private_tmp: true,
            resolve_substitutions: true,
        }
    }
}

fn clip120(s: &str) -> String {
    s.chars().take(120).collect()
}

pub fn classify(command: &str, workspace: &str, home: Option<&str>, config: Option<&Config>) -> Decision {
    let default_cfg = Config::default();
    let cfg = config.unwrap_or(&default_cfg);
    let resolved_home = match home {
        Some(h) if !h.is_empty() => h.to_string(),
        _ => pathutil::expanduser("~"),
    };
    let ctx = Context::new(workspace, &resolved_home, cfg.private_tmp);
    classify_source(command, &ctx, cfg, 0)
}

fn classify_source(source: &str, ctx: &Context, config: &Config, depth: usize) -> Decision {
    let program = parse(source);
    let commands = iter_commands(&program, Some(&ctx.workspace));
    let resolved: Vec<(Command, Resolved)> = commands
        .into_iter()
        .map(|c| {
            let r = resolve_ref(&c);
            (c, r)
        })
        .collect();

    if let Some(found) = classify_program(&program, ctx, &resolved) {
        return found;
    }

    for (command, res) in &resolved {
        if let Some(nested) = nested_script(command, res, ctx, config, depth) {
            return nested;
        }
    }

    for (command, res) in &resolved {
        let Some(base) = res.basename.as_deref() else {
            return decision(
                ASK,
                "dynamic-command",
                "The program to run comes from a variable, so I cannot tell what would run.",
                clip120(&command.text),
            );
        };
        if config.ask_on_inline_code {
            if let Some(flags) = inline_code_flags(base) {
                for (index, arg) in res.args.iter().enumerate() {
                    let Some(arg_s) = arg.as_deref() else {
                        continue;
                    };
                    let head = arg_s.split_once('=').map(|(k, _)| k).unwrap_or(arg_s);
                    if !flags.contains(&head) {
                        continue;
                    }
                    if arg_s.contains('=') {
                        break;
                    }
                    let following = res.words.get(index + 1);
                    if following.map(|w| w.dynamic).unwrap_or(true) {
                        return decision(
                            ASK,
                            "opaque-code",
                            format!(
                                "This runs {base} code that is built at run time, so I cannot tell what it does."
                            ),
                            clip120(&command.text),
                        );
                    }
                    break;
                }
            }
        }
        if COMMAND_RUNNERS.contains(&base) {
            return decision(
                ASK,
                "command-runner",
                "This builds and runs other commands from its input, so I cannot tell what it would run.",
                base,
            );
        }
        if matches!(base, "awk" | "gawk" | "mawk") && awk_can_exec(res) {
            return decision(
                ASK,
                "opaque-code",
                "This awk program can start other programs, so I cannot tell what it would run.",
                clip120(&command.text),
            );
        }
    }

    if program.has_error {
        return decision(
            ASK,
            "parse-error",
            "I could not fully read this command, so I cannot tell what it does.",
            clip120(source),
        );
    }

    let names: BTreeSet<&str> = resolved
        .iter()
        .map(|(_, r)| r.basename.as_deref().unwrap_or("?"))
        .collect();
    let detail = names.into_iter().collect::<Vec<_>>().join(", ");

    if is_known_safe(&program, &resolved) {
        return decision(ALLOW, "known-safe", "Read-only command.", detail);
    }

    decision(ALLOW, "sandbox", "Runs inside the sandbox.", detail)
}

fn awk_can_exec(res: &Resolved) -> bool {
    res.args.iter().filter_map(|a| a.as_deref()).any(|arg| {
        arg.contains("system(") || arg.contains("| \"") || arg.contains("| getline")
    })
}

enum ScriptKind<'a> {
    CFlag(String),
    Heredoc(String),
    Stdin,
    Dynamic(Option<&'a Word>),
    File(String),
}

fn script_from_runner<'a>(command: &'a Command, res: &'a Resolved) -> ScriptKind<'a> {
    for redirect in &command.redirects {
        if let Some(body) = redirect.heredoc.as_ref() {
            if matches!(redirect.op.as_str(), "<<" | "<<<") {
                return ScriptKind::Heredoc(body.clone());
            }
        }
    }
    let args = &res.args;
    let words = &res.words;
    let mut i = 0usize;
    while i < args.len() {
        let Some(arg) = args[i].as_deref() else {
            return ScriptKind::Dynamic(words.get(i));
        };
        if arg == "--" || arg.starts_with("--") {
            i += 1;
            continue;
        }
        if arg.starts_with('-') && arg[1..].contains('c') {
            if i + 1 >= args.len() {
                return ScriptKind::Stdin;
            }
            return match args[i + 1].as_deref() {
                Some(script) => ScriptKind::CFlag(script.to_string()),
                None => ScriptKind::Dynamic(words.get(i + 1)),
            };
        }
        if arg.starts_with('-') {
            i += 1;
            continue;
        }
        return ScriptKind::File(arg.to_string());
    }
    ScriptKind::Stdin
}

fn script_path(text: &str, command: &Command, ctx: &Context) -> Option<String> {
    if text == "$HOME" || text == "${HOME}" {
        return Some(ctx.home.clone());
    }
    if text.starts_with('~') {
        return None;
    }
    if text.starts_with('/') {
        return Some(pathutil::normpath(text));
    }
    let base = command.cwd.as_deref().unwrap_or(&ctx.workspace);
    Some(pathutil::normpath(&pathutil::join(base, text)))
}

fn recurse(source: &str, ctx: &Context, config: &Config, depth: usize) -> Option<Decision> {
    let inner = classify_source(source, ctx, config, depth + 1);
    if inner.verdict == ALLOW || matches!(inner.rule, "known-safe" | "sandbox") {
        return None;
    }
    Some(Decision {
        verdict: inner.verdict,
        rule: inner.rule,
        reason: format!("Inside the script it runs: {}", inner.reason),
        detail: inner.detail,
    })
}

fn nested_script(
    command: &Command,
    res: &Resolved,
    ctx: &Context,
    config: &Config,
    depth: usize,
) -> Option<Decision> {
    let base = res.basename.as_deref()?;
    if base == "eval" {
        let mut parts = Vec::new();
        for word in &res.words {
            if let Some(lit) = word.literal() {
                parts.push(lit);
                continue;
            }
            let resolved = if config.resolve_substitutions {
                static_script_text(Some(word), depth)
            } else {
                None
            };
            let Some(text) = resolved else {
                return Some(decision(
                    ASK,
                    "opaque-code",
                    "This evaluates text built at run time, so I cannot tell what it runs.",
                    clip120(&command.text),
                ));
            };
            parts.push(text);
        }
        if parts.is_empty() {
            return Some(decision(
                ASK,
                "opaque-code",
                "This evaluates text built at run time, so I cannot tell what it runs.",
                clip120(&command.text),
            ));
        }
        if depth >= config.max_script_depth {
            return Some(decision(
                ASK,
                "parse-error",
                "This nests scripts deeper than I follow, so I cannot tell what it does.",
                "",
            ));
        }
        return recurse(&parts.join(" "), ctx, config, depth);
    }

    if !SHELL_RUNNERS.contains(&base) {
        return None;
    }

    let script = match script_from_runner(command, res) {
        ScriptKind::Stdin => return None,
        ScriptKind::CFlag(s) | ScriptKind::Heredoc(s) => s,
        ScriptKind::Dynamic(word) => {
            let resolved = if config.resolve_substitutions {
                static_script_text(word, depth)
            } else {
                None
            };
            match resolved {
                Some(s) => s,
                None => {
                    return Some(decision(
                        ASK,
                        "opaque-code",
                        format!(
                            "This runs {base} code built at run time, so I cannot tell what it does."
                        ),
                        clip120(&command.text),
                    ));
                }
            }
        }
        ScriptKind::File(arg) => {
            let Some(path) = script_path(&arg, command, ctx) else {
                return Some(decision(
                    ASK,
                    "opaque-code",
                    "This runs a script whose path I cannot resolve, so I cannot tell what it does.",
                    clip120(&command.text),
                ));
            };
            if !ctx.inside(&path) {
                return Some(decision(
                    ASK,
                    "outside-script",
                    format!(
                        "This runs the script {path}, which is outside your workspace folder."
                    ),
                    clip120(&command.text),
                ));
            }
            let loader = config.script_loader.as_ref()?;
            let text = loader(&path)?;
            if depth >= config.max_script_depth {
                return None;
            }
            return recurse(&text, ctx, config, depth);
        }
    };

    if depth >= config.max_script_depth {
        return Some(decision(
            ASK,
            "parse-error",
            "This nests scripts deeper than I follow, so I cannot tell what it does.",
            "",
        ));
    }
    recurse(&script, ctx, config, depth)
}
