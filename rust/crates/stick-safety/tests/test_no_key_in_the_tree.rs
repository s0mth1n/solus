//! Ported from `backend/tests/test_no_key_in_the_tree.py` (VISION V71, V80).
//!
//! Walks `rust/crates/` and asserts no literal provider-key shapes are checked
//! into source or tests. Reports path, line, and kind only — never the value.

use std::fs;
use std::path::Path;

use regex::Regex;

fn key_patterns() -> Vec<(&'static str, Regex)> {
    vec![
        ("ghp", Regex::new(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b").unwrap()),
        ("github_pat", Regex::new(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b").unwrap()),
        ("sk_ant", Regex::new(r"\bsk-ant-[A-Za-z0-9_-]{20,}").unwrap()),
        ("sk_proj", Regex::new(r"\bsk-proj-[A-Za-z0-9_-]{20,}").unwrap()),
        ("akia", Regex::new(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b").unwrap()),
        ("gsk", Regex::new(r"\bgsk_[A-Za-z0-9]{20,}").unwrap()),
        ("xox", Regex::new(r"\bxox[abprs]-[A-Za-z0-9-]{20,}").unwrap()),
        ("aiza", Regex::new(r"\bAIza[A-Za-z0-9_-]{30,40}\b").unwrap()),
        ("pem", Regex::new(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----").unwrap()),
    ]
}

fn walk(dir: &Path, patterns: &[(&'static str, Regex)], hits: &mut Vec<(String, usize, &'static str)>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let p = entry.path();
        if p.is_dir() {
            if matches!(
                p.file_name().and_then(|s| s.to_str()),
                Some("target" | ".git")
            ) {
                continue;
            }
            walk(&p, patterns, hits);
            continue;
        }
        let Ok(text) = fs::read_to_string(&p) else {
            continue;
        };
        for (idx, line) in text.lines().enumerate() {
            for (kind, re) in patterns {
                if re.is_match(line) {
                    hits.push((p.display().to_string(), idx + 1, *kind));
                }
            }
        }
    }
}

#[test]
fn rust_tree_carries_no_key_literal() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("crates dir");
    let patterns = key_patterns();
    let mut hits = Vec::new();
    walk(root, &patterns, &mut hits);
    assert!(
        hits.is_empty(),
        "found key-shaped literals (values withheld): {:?}",
        hits.iter()
            .map(|(p, n, k)| format!("{p}:{n} ({k})"))
            .collect::<Vec<_>>()
    );
}

#[test]
fn scanner_catches_planted_key_without_printing_value() {
    let planted = format!("{}{}_{}", "gh", "p", "Q7".repeat(15));
    let content = format!("TOKEN = '{planted}'\n");
    let patterns = key_patterns();
    let mut found = Vec::new();
    for (kind, re) in &patterns {
        if re.is_match(&content) {
            found.push(*kind);
        }
    }
    assert_eq!(found, vec!["ghp"]);
    assert!(!format!("{found:?}").contains(&planted));
}
