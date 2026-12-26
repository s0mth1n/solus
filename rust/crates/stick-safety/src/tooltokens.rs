//! Recognizer for reserved `<|tool_call|>` control-token envelopes that some
//! OpenAI-compatible providers emit into message text instead of `tool_calls`.
//! Shared by `stick-core::threatscan`, `stick-safety::leakguard`, `stick-llm`,
//! and `stick-agent`.

#![deny(unsafe_code)]

use regex::Regex;
use std::sync::OnceLock;

pub const TOKENS: &[&str] = &["<|tool_call|>", "<|tool_call_arg|>", "<|tool_call_close|>"];
const MAX_CALLS: usize = 8;
const MAX_BODY: usize = 4000;

fn mark_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)<\|\s{0,4}(?:tool_call_arg|tool_call_close|tool_call)\s{0,4}\|>").unwrap()
    })
}

fn arg_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)<\|\s{0,4}tool_call_arg\s{0,4}\|>").unwrap())
}

fn close_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)<\|\s{0,4}tool_call_close\s{0,4}\|>").unwrap())
}

fn envelope_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)<\|\s{0,4}(?:tool_call_arg|tool_call_close|tool_call)\s{0,4}\|>[\s\S]{0,2000}?<\|\s{0,4}(?:tool_call_arg|tool_call_close)\s{0,4}\|>",
        )
        .unwrap()
    })
}

/// The other spelling in the wild: `<|tool_call>name: ...<tool_call|>`. A name
/// and an opening bracket or colon must follow, so prose that only quotes the
/// token is left alone.
fn piped_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)<\|tool_call>\s*(?:call:\s*)?([A-Za-z_][\w.-]{0,63})\s*[:{(][\s\S]{0,4000}?(?:<tool_call\|>|$)",
        )
        .unwrap()
    })
}

fn name_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"^[A-Za-z_][\w.:-]{0,63}$").unwrap())
}

/// True when `text` contains any token from the `<|tool_call|>` family.
pub fn has(text: &str) -> bool {
    !text.is_empty() && (mark_re().is_match(text) || piped_re().is_match(text))
}

/// True when `text` contains a structured call envelope (a token followed within
/// 2000 bytes by an argument or close token, across lines).
pub fn has_envelope(text: &str) -> bool {
    !text.is_empty() && envelope_re().is_match(text)
}

fn first_body_name(body: &str) -> Option<String> {
    let end = body
        .char_indices()
        .take_while(|&(idx, _)| idx < MAX_BODY)
        .last()
        .map(|(idx, ch)| idx + ch.len_utf8())
        .unwrap_or(0);
    let bounded = &body[..end];
    let first_seg = arg_re()
        .split(bounded)
        .map(str::trim)
        .find(|s| !s.is_empty())?;
    let cleaned = mark_re().replace_all(first_seg, "");
    let name = cleaned.split_whitespace().next()?;
    if name_re().is_match(name) {
        Some(name.to_string())
    } else {
        None
    }
}

fn envelopes(text: &str) -> Vec<(usize, usize, String, bool)> {
    let mut out = Vec::new();
    let mut i = 0usize;
    let mut n = 0usize;
    while n < MAX_CALLS && i <= text.len() {
        let Some(m) = mark_re().find(&text[i..]) else {
            break;
        };
        let start = i + m.start();
        let after = i + m.end();
        let rest = &text[after..];
        let (end, body) = match close_re().find(rest) {
            Some(c) => (after + c.end(), &rest[..c.start()]),
            None => (text.len(), rest),
        };
        let region = &text[start..end];
        let is_call = arg_re().is_match(region) || close_re().is_match(region);
        out.push((start, end, body.to_string(), is_call));
        n += 1;
        i = end;
    }
    out
}

/// True when `text` contains a call-shaped envelope (carries an arg or close
/// token). A bare `<|tool_call|>` quoted in prose returns `false`.
pub fn structured(text: &str) -> bool {
    envelopes(text).iter().any(|(_, _, _, is_call)| *is_call) || piped_re().is_match(text)
}

/// Names carried by structured envelopes in `text`.
pub fn names(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for (_, _, body, is_call) in envelopes(text) {
        if is_call {
            if let Some(name) = first_body_name(&body) {
                out.push(name);
            }
        }
    }
    out
}

/// Remove structured envelopes while keeping surrounding prose and bare token
/// quotations intact. Returns `(clean_text, tool_names)`.
pub fn strip(text: &str) -> (String, Vec<String>) {
    if !has(text) {
        return (text.to_string(), Vec::new());
    }
    let mut found_names: Vec<String> = piped_re().captures_iter(text).map(|c| c[1].to_string()).collect();
    let cut = piped_re().replace_all(text, "");
    let was_piped = !found_names.is_empty();
    let text = cut.as_ref();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    for (start, end, body, is_call) in envelopes(text) {
        if !is_call {
            continue;
        }
        out.push_str(&text[i..start]);
        i = end;
        if let Some(name) = first_body_name(&body) {
            found_names.push(name);
        }
    }
    out.push_str(&text[i..]);
    if out == text && !was_piped {
        return (text.to_string(), Vec::new());
    }
    (out.trim().to_string(), found_names)
}

/// Split a streaming buffer into `(safe_to_emit, kept_tail, token_seen)` so
/// partial or full reserved tokens never reach a live UI stream.
pub fn hold(buf: &str) -> (&str, &str, bool) {
    if buf.is_empty() {
        return ("", "", false);
    }
    if let Some(m) = mark_re().find(buf) {
        return (&buf[..m.start()], &buf[m.start()..], true);
    }
    let mut keep = 0usize;
    for tok in TOKENS {
        let max_k = tok.len().saturating_sub(1).min(buf.len());
        for k in (1..=max_k).rev() {
            if buf.ends_with(&tok[..k]) {
                if k > keep {
                    keep = k;
                }
                break;
            }
        }
    }
    if keep == 0 {
        (buf, "", false)
    } else {
        let cut = buf.len() - keep;
        (&buf[..cut], &buf[cut..], false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_structured_envelopes_and_keeps_quotations() {
        let call = "<|tool_call|>calendar_list<|tool_call|><|tool_call_arg|>start_date<|tool_call_arg|>2026-12-22<|tool_call_close|>";
        assert!(has(call));
        assert!(structured(call));
        assert!(has_envelope(call));
        let (clean, got) = strip(call);
        assert_eq!(clean, "");
        assert_eq!(got, vec!["calendar_list".to_string()]);

        let split_call = "Before\n<|tool_call|>\ncalendar_list\n<|tool_call_arg|>\nstart\n<|tool_call_close|>\nAfter";
        assert!(has_envelope(split_call));
        let (clean2, got2) = strip(split_call);
        assert!(clean2.contains("Before") && clean2.contains("After"));
        assert!(!clean2.contains("tool_call"));
        assert_eq!(got2, vec!["calendar_list".to_string()]);

        let quote = "The literal token <|tool_call|> is explained here.";
        assert!(has(quote));
        assert!(!structured(quote));
        assert!(!has_envelope(quote));
        let (qclean, qnames) = strip(quote);
        assert_eq!(qclean, quote);
        assert!(qnames.is_empty());

        let other = "<|tool_call>remember: she moved to Mumbai<tool_call|>\n\nDone.";
        assert_eq!(strip(other), ("Done.".to_string(), vec!["remember".to_string()]));
        assert_eq!(strip("<|tool_call>call:recall{q:1}").1, vec!["recall".to_string()]);
        assert!(!has("The model prints <|tool_call> before a call."));

        let (emit, kept, seen) = hold("hello <|tool_ca");
        assert_eq!(emit, "hello ");
        assert_eq!(kept, "<|tool_ca");
        assert!(!seen);
        let (emit2, kept2, seen2) = hold("hi <|tool_call|>x");
        assert_eq!(emit2, "hi ");
        assert_eq!(kept2, "<|tool_call|>x");
        assert!(seen2);
    }
}
