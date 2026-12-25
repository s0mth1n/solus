//! Domain allow/deny for everything the agent fetches or opens.
//! Ported from `backend/stick/netpolicy.py`.

use std::sync::{OnceLock, RwLock};

#[derive(Default)]
struct State {
    allow: Vec<String>,
    deny: Vec<String>,
}

fn state() -> &'static RwLock<State> {
    static S: OnceLock<RwLock<State>> = OnceLock::new();
    S.get_or_init(|| RwLock::new(State::default()))
}

fn norm(rules: &[String]) -> Vec<String> {
    rules
        .iter()
        .map(|r| {
            r.trim()
                .to_lowercase()
                .trim_start_matches(['*', '.'])
                .trim_end_matches('.')
                .to_string()
        })
        .filter(|r| !r.is_empty())
        .collect()
}

pub fn configure(allow: &[String], deny: &[String]) {
    let mut a = allow.to_vec();
    let mut d = deny.to_vec();
    if let Ok(env_a) = std::env::var("STICK_NET_ALLOW") {
        a.extend(env_a.split(',').filter(|x| !x.is_empty()).map(str::to_string));
    }
    if let Ok(env_d) = std::env::var("STICK_NET_DENY") {
        d.extend(env_d.split(',').filter(|x| !x.is_empty()).map(str::to_string));
    }
    let mut guard = state().write().unwrap_or_else(|e| e.into_inner());
    guard.allow = norm(&a);
    guard.deny = norm(&d);
}

fn matches_rule(host: &str, rules: &[String]) -> bool {
    rules
        .iter()
        .any(|r| host == r || host.ends_with(&format!(".{r}")))
}

pub fn host_of(url: &str) -> String {
    let s = url.trim();
    let after = match s.split_once("://") {
        Some((_, rest)) => rest,
        None => {
            if s.starts_with("//") {
                &s[2..]
            } else {
                return String::new();
            }
        }
    };
    let authority = after
        .split(['/', '?', '#'])
        .next()
        .unwrap_or("");
    let host_port = authority.rsplit('@').next().unwrap_or("");
    let host = if let Some(stripped) = host_port.strip_prefix('[') {
        stripped.split(']').next().unwrap_or("")
    } else {
        host_port.split(':').next().unwrap_or("")
    };
    host.to_lowercase().trim_end_matches('.').to_string()
}

/// Empty string when the URL may be used, else a short plain reason.
pub fn blocked(url: &str) -> String {
    let host = host_of(url);
    if host.is_empty() {
        return String::new();
    }
    let guard = state().read().unwrap_or_else(|e| e.into_inner());
    if matches_rule(&host, &guard.deny) {
        return format!("{host} is on the blocked list");
    }
    if !guard.allow.is_empty() && !matches_rule(&host, &guard.allow) {
        return format!("{host} is not on the allowed list");
    }
    String::new()
}
