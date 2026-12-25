//! Registered-secret literal redaction shared across config, LLM error bodies,
//! logs, and outbound messages. Full issuer/entropy/Luhn/PEM scanning lands in
//! `stick-safety` (Phase 1).

use std::sync::{Mutex, OnceLock};

static SECRETS: OnceLock<Mutex<Vec<String>>> = OnceLock::new();

fn registry() -> &'static Mutex<Vec<String>> {
    SECRETS.get_or_init(|| Mutex::new(Vec::new()))
}

/// Register a secret literal so outbound paths scrub it by exact value.
/// Very short values (< 6 chars) are ignored to avoid mangling prose.
pub fn register_secret(secret: &str) {
    let s = secret.trim();
    if s.len() < 6 {
        return;
    }
    let mut g = registry().lock().unwrap_or_else(|e| e.into_inner());
    if !g.iter().any(|existing| existing == s) {
        g.push(s.to_string());
        // Scrub longest literals first so prefixes cannot leave tails behind.
        g.sort_by(|a, b| b.len().cmp(&a.len()));
    }
}

/// Replace all registered secret literals in `text` with `[redacted]`.
pub fn redact_literals(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let g = registry().lock().unwrap_or_else(|e| e.into_inner());
    if g.is_empty() {
        return text.to_string();
    }
    let mut out = text.to_string();
    for secret in g.iter() {
        if out.contains(secret.as_str()) {
            out = out.replace(secret.as_str(), "[redacted]");
        }
    }
    out
}

/// Scrub a specific key literal (when non-empty) plus all registered literals.
pub fn redact_with_key(text: &str, key: &str) -> String {
    let mut out = if !key.is_empty() && text.contains(key) {
        text.replace(key, "[key]")
    } else {
        text.to_string()
    };
    out = redact_literals(&out);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scrubs_registered_and_explicit_keys() {
        let fake = "sk-test-secret-literal-987654";
        register_secret(fake);
        assert_eq!(
            redact_literals(&format!("leak: {fake}")),
            "leak: [redacted]"
        );
        assert_eq!(
            redact_with_key("bad key: abcdef123456", "abcdef123456"),
            "bad key: [key]"
        );
    }
}
