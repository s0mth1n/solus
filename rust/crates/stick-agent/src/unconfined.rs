//! Default-deny floor when no proven sandbox wraps a shell command.
//! Ported from `backend/stick/unconfined.py`.

use std::sync::OnceLock;

use regex::Regex;
use stick_safety::deny::{self, DenyConfig};
use stick_safety::risk;

use crate::shellrun;

fn env_dump_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?:^|[^\w.-])(env|printenv|set)\b|\$\{?[A-Z_][A-Z0-9_]*\}?").unwrap()
    })
}

fn proc_environ_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"/proc/\S*environ\b").unwrap())
}

fn line(why: &str) -> String {
    let w = why.trim().trim_end_matches('.');
    format!(
        "I didn't run that. Nothing on this box confines a shell command, so it would run as me with my keys: {w}. Nothing was run."
    )
}

pub fn will_be_confined(shell_sandbox: bool) -> bool {
    if !shell_sandbox {
        return false;
    }
    shellrun::sandbox_state().state == "passed"
}

/// Refusal sentence when `cmd` may not run unconfined, or empty string.
#[allow(clippy::too_many_arguments)]
pub fn refusal(
    cmd: &str,
    deny_cfg: Option<&DenyConfig>,
    unconfined_refuse: bool,
    confined: bool,
    network_allowed: bool,
    parse: bool,
    filesystem: bool,
) -> String {
    if confined || !unconfined_refuse || cmd.trim().is_empty() {
        return String::new();
    }
    if parse && filesystem {
        let why = risk::cannot_see(cmd, 0);
        if !why.is_empty() {
            return line(&format!("this command cannot be read: {why}"));
        }
    }
    if filesystem {
        if let Some(denied) = deny::refuse_command(cmd, deny_cfg) {
            return line(&denied);
        }
    }
    if shellrun::wants_network(cmd) && !network_allowed {
        return line("this one could reach the network as me and carry anything it can read");
    }
    if proc_environ_re().is_match(cmd) {
        return line("this one reads a process's environment, which is where my keys are kept");
    }
    if env_dump_re().is_match(cmd) && (cmd.contains('|') || cmd.contains('>')) {
        return line("this one passes my own environment somewhere");
    }
    String::new()
}
