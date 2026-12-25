//! Standing-rule keys and plain-word revocation helpers (VISION V64, V75).
//!
//! Destructive, chained, redirected, force-push, device, money, and secret
//! actions never yield a saveable standing key: they always ask with a card.

use std::sync::OnceLock;

use regex::Regex;

use crate::pathutil;
use crate::shlexutil;

pub const TOOL_NEVER_SAVE_WORDS: &[&str] = &[
    "pay",
    "payment",
    "buy",
    "purchase",
    "order",
    "checkout",
    "send",
    "transfer",
    "donate",
    "delete",
    "remove",
    "drop",
    "wipe",
    "format",
    "destroy",
    "publish",
    "post",
    "submit",
    "password",
    "secret",
    "token",
    "credential",
    "restore",
    "overwrite",
    "reset",
    "force",
    "update",
];

pub const TOOL_DEVICE_WORDS: &[&str] = &[
    "call",
    "sms",
    "text",
    "dial",
    "camera",
    "mic",
    "microphone",
    "location",
    "gps",
    "contacts",
    "bluetooth",
    "wifi",
    "alarm",
];

const NEVER_ALWAYS_VERBS: &[&str] = &[
    "rm", "rmdir", "unlink", "shred", "truncate", "sudo", "doas", "su",
    "pkexec", "runuser", "dd", "mkfs", "fdisk", "parted", "wipefs", "chmod",
    "chown", "chgrp", "kill", "killall", "pkill", "reboot", "shutdown",
    "poweroff", "halt", "mount", "umount", "eval", "exec", "sh", "bash",
    "zsh", "dash", "ksh", "curl", "wget", "nc", "ncat", "netcat", "socat",
    "ssh", "scp", "sftp", "rsync", "crontab", "systemctl", "service",
];

fn has_shell_metachar(cmd: &str) -> bool {
    let mut quote = '\0';
    let chars: Vec<char> = cmd.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        let c = chars[i];
        if quote == '\'' {
            if c == '\'' {
                quote = '\0';
            }
            i += 1;
            continue;
        }
        if quote == '"' {
            if c == '\\' && i + 1 < chars.len() {
                i += 2;
                continue;
            }
            if c == '"' {
                quote = '\0';
            } else if c == '`' || (c == '$' && chars.get(i + 1) == Some(&'(')) {
                return true;
            }
            i += 1;
            continue;
        }
        if c == '\\' && i + 1 < chars.len() {
            i += 2;
            continue;
        }
        if c == '\'' || c == '"' {
            quote = c;
            i += 1;
            continue;
        }
        if matches!(c, ';' | '|' | '&' | '>' | '<' | '`' | '\n' | '\r') {
            return true;
        }
        if c == '$' && chars.get(i + 1) == Some(&'(') {
            return true;
        }
        i += 1;
    }
    quote != '\0'
}

/// A saveable standing-rule key for a shell command, or `""` when the command
/// must never be remembered across runs.
pub fn shell_action_key(cmd: &str) -> String {
    let trimmed = cmd.trim();
    if trimmed.is_empty() || has_shell_metachar(trimmed) {
        return String::new();
    }
    let Ok(toks) = shlexutil::split(trimmed) else {
        return String::new();
    };
    if toks.is_empty() {
        return String::new();
    }
    let verb = pathutil::basename(&toks[0]).to_lowercase();
    if verb.is_empty() || NEVER_ALWAYS_VERBS.contains(&verb.as_str()) {
        return String::new();
    }
    if verb.starts_with("mkfs") {
        return String::new();
    }
    if verb == "git" {
        let rest = &toks[1..];
        let mut i = 0usize;
        while i < rest.len() {
            match rest[i].as_str() {
                "-C" | "-c" | "--git-dir" | "--work-tree" => i += 2,
                s if s.starts_with('-') => i += 1,
                _ => break,
            }
        }
        let Some(sub) = rest.get(i) else {
            return String::new();
        };
        let sub_low = sub.to_lowercase();
        let sub_args = &rest[i + 1..];
        if sub_low == "push" {
            let force = sub_args.iter().any(|a| {
                matches!(
                    a.as_str(),
                    "-f" | "--force" | "--force-with-lease" | "--force-if-includes" | "--mirror" | "--delete" | "-d"
                ) || a.starts_with("--force-with-lease=")
            });
            if force {
                return String::new();
            }
            let targets: Vec<String> = sub_args
                .iter()
                .filter(|a| !a.starts_with('-'))
                .cloned()
                .collect();
            if targets.is_empty() {
                return String::new();
            }
            return format!("git:push:{}", targets.join(":"));
        }
        if matches!(sub_low.as_str(), "reset" | "clean" | "filter-branch" | "rebase") {
            return String::new();
        }
        return format!("git:{sub_low}");
    }
    if matches!(
        verb.as_str(),
        "pip" | "pip3" | "npm" | "yarn" | "pnpm" | "cargo" | "apt" | "apt-get" | "brew" | "uv" | "go"
    ) {
        let args: Vec<&str> = toks[1..].iter().map(|s| s.as_str()).collect();
        if args.is_empty() {
            return String::new();
        }
        let sub = args[0].to_lowercase();
        if matches!(sub.as_str(), "uninstall" | "remove" | "purge" | "erase" | "publish") {
            return String::new();
        }
        return format!("pkg:{verb}:{sub}");
    }
    format!("shell:{verb}")
}

/// A saveable standing-rule key for a non-shell tool action, or `""` when it
/// must always ask (destructive hint, money/messaging/delete words, device ops).
pub fn tool_standing_key(tool_name: &str, label: &str, destructive_hint: bool) -> String {
    if destructive_hint {
        return String::new();
    }
    let hay = format!("{} {}", tool_name.to_lowercase(), label.to_lowercase());
    let words: Vec<&str> = hay
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .collect();
    if words
        .iter()
        .any(|w| TOOL_NEVER_SAVE_WORDS.contains(w) || TOOL_DEVICE_WORDS.contains(w))
    {
        return String::new();
    }
    if tool_name.is_empty() {
        String::new()
    } else {
        format!("tool:{tool_name}")
    }
}

/// True when a description names a destructive/irreversible action (VISION V75).
pub fn is_destructive_op(summary: &str) -> bool {
    static DESTR_RE: OnceLock<Regex> = OnceLock::new();
    DESTR_RE
        .get_or_init(|| {
            Regex::new(
                r"(?i)\b(delete|remove|drop|wipe|format|destroy|restore|overwrite|reset|purge|force[- ]push|send\s+(?:email|mail|message|sms|text)|pay|purchase|buy|transfer|donate|place\s+order|submit)\b",
            )
            .unwrap()
        })
        .is_match(summary)
}

/// Parse plain-word standing-rule revocation (e.g. "stop allowing git push",
/// "revoke all rules", "forget always allow npm install"). Returns `Some("*")`
/// for all rules or `Some(needle)` for a specific match.
pub fn parse_revoke_plain(text: &str) -> Option<String> {
    static REVOKE_RE: OnceLock<Regex> = OnceLock::new();
    let t = text.trim();
    if t.is_empty() {
        return None;
    }
    let caps = REVOKE_RE
        .get_or_init(|| {
            Regex::new(
                r"(?i)^(?:please\s+)?(?:stop\s+(?:auto[- ]?approving|allowing)|don'?t\s+(?:auto[- ]?approve|always\s+allow)|revoke|forget|remove|clear|cancel)\s+(?:(?:my|the)\s+)?(?:standing\s+rule|always[- ]allow(?:\s+rule)?|approval\s+rule|rule)?\s*(?:for\s+|to\s+)?(.+?)[.!?]*$",
            )
            .unwrap()
        })
        .captures(t)?;
    let target = caps.get(1)?.as_str().trim().to_lowercase();
    if target.is_empty() {
        return None;
    }
    if matches!(
        target.as_str(),
        "all" | "all rules" | "everything" | "all standing rules" | "all approvals"
    ) {
        return Some("*".to_string());
    }
    Some(target)
}

pub fn rule_words(key: &str) -> String {
    if let Some(rest) = key.strip_prefix("git:push:") {
        let target = rest.replace(':', " ");
        return format!("git push {target}");
    }
    if let Some(rest) = key.strip_prefix("git:") {
        return format!("git {rest}");
    }
    if let Some(rest) = key.strip_prefix("pkg:") {
        return rest.replace(':', " ");
    }
    if let Some(rest) = key.strip_prefix("shell:") {
        return rest.to_string();
    }
    if let Some(rest) = key.strip_prefix("tool:") {
        return format!("tool {rest}");
    }
    key.to_string()
}
