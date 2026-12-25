//! Where the parse-tree gate meets the tiers `risk.rs` already uses.
//! Ported from `backend/stick/shellgate/tiers.py`.
//!
//! One rule: this layer may RAISE a tier, never lower one (unless
//! `allow_downgrade` is explicitly true).

use super::policy::{classify, Config};
use super::rails::{Decision, ALLOW, ASK, REFUSE};

pub const BLOCK_RULES: &[&str] = &[
    "catastrophic-delete",
    "raw-disk-op",
    "fork-bomb",
    "permission-change",
];

pub const CONSENT_RULES: &[&str] = &[
    "opaque-code",
    "dynamic-command",
    "parse-error",
    "command-runner",
    "outside-script",
    "unknown-target",
    "find-delete",
    "sensitive-read",
];

fn severity(tier: &str) -> u8 {
    match tier {
        "low" => 0,
        "medium" => 1,
        "high" | "consent" => 2,
        "block" => 3,
        _ => 2,
    }
}

pub fn decide(command: &str, workspace: &str, home: Option<&str>, private_tmp: bool) -> Decision {
    let cfg = Config {
        private_tmp,
        ..Config::default()
    };
    classify(command, workspace, home, Some(&cfg))
}

pub fn tier_for(decision: &Decision) -> &'static str {
    if decision.verdict == REFUSE {
        return if BLOCK_RULES.contains(&decision.rule) {
            "block"
        } else {
            "high"
        };
    }
    if decision.verdict == ASK {
        return if CONSENT_RULES.contains(&decision.rule) {
            "consent"
        } else {
            "high"
        };
    }
    ""
}

pub fn raise_tier(command: &str, old: &'static str, data_dir: &str, projected: &str) -> &'static str {
    raise_tier_opts(command, old, data_dir, projected, None, true, false)
}

pub fn raise_tier_opts(
    command: &str,
    old: &'static str,
    data_dir: &str,
    projected: &str,
    home: Option<&str>,
    private_tmp: bool,
    allow_downgrade: bool,
) -> &'static str {
    let mut best = if old.is_empty() { "medium" } else { old };
    let mut seen = Vec::with_capacity(2);
    if !command.is_empty() {
        seen.push(command);
    }
    if !projected.is_empty() && projected != command {
        seen.push(projected);
    }
    for text in seen {
        let decision = decide(text, data_dir, home, private_tmp);
        if allow_downgrade
            && decision.verdict == ALLOW
            && decision.rule == "known-safe"
            && matches!(best, "high" | "consent")
        {
            best = "low";
            continue;
        }
        let new = tier_for(&decision);
        if new.is_empty() {
            continue;
        }
        if severity(new) > severity(best) {
            best = new;
        }
    }
    best
}

pub fn explain(command: &str, data_dir: &str, home: Option<&str>, private_tmp: bool) -> String {
    let decision = decide(command, data_dir, home, private_tmp);
    if decision.verdict == ALLOW {
        String::new()
    } else {
        decision.reason
    }
}
