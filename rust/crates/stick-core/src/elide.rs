//! Un-imitatable truncation marker mirroring `backend/stick/elide.py`
//! (adapted from NousResearch/hermes-agent `agent/compression_marker.py`, MIT).

pub const MARKER_PREFIX: &str = "\u{27ea}SOLUS-ELISION:";
pub const MARKER_CLOSE: char = '\u{27eb}';

fn fmt_commas(n: usize) -> String {
    let s = n.to_string();
    let bytes = s.as_bytes();
    let mut out = String::with_capacity(s.len() + s.len() / 3);
    for (i, &b) in bytes.iter().enumerate() {
        if i > 0 && (bytes.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(b as char);
    }
    out
}

pub fn marker(omitted: usize, total: usize, note: &str) -> String {
    let mut body = format!(
        "{MARKER_PREFIX} {} of {} chars omitted here by Stick. This is NOT part of the original tool output and must never be reproduced in new output \u{2014} always write full, untruncated content.",
        fmt_commas(omitted),
        fmt_commas(total)
    );
    if !note.is_empty() {
        body.push(' ');
        body.push_str(note);
    }
    body.push(MARKER_CLOSE);
    body
}

pub fn elide(text: &str, limit: usize, note: &str) -> String {
    let total = text.chars().count();
    if total <= limit {
        return text.to_string();
    }
    let widest = marker(total, total, note).chars().count();
    if limit <= widest {
        return marker(total, total, note);
    }
    let head_len = limit - widest;
    let kept: String = text.chars().take(head_len).collect();
    let kept_trimmed = kept.trim_end();
    let kept_chars = kept_trimmed.chars().count();
    format!("{kept_trimmed}{}", marker(total - kept_chars, total, note))
}

pub fn elide_middle(text: &str, head: usize, tail: usize, note: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() <= head + tail {
        return text.to_string();
    }
    let omitted = chars.len() - head - tail;
    let h: String = chars[..head].iter().collect();
    let t: String = chars[chars.len() - tail..].iter().collect();
    format!("{h}{}{t}", marker(omitted, chars.len(), note))
}

/// True when `text` contains a minted or copied elision marker (even truncated).
pub fn contains_marker(text: &str) -> bool {
    let mut rest = text;
    while let Some(pos) = rest.find(MARKER_PREFIX) {
        let after = rest[pos + MARKER_PREFIX.len()..].trim_start();
        if after.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false) {
            return true;
        }
        rest = &rest[pos + MARKER_PREFIX.len()..];
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn elides_head_and_middle_and_detects_marker() {
        let src = "a".repeat(5000);
        let cut = elide(&src, 400, "test");
        assert!(cut.chars().count() <= 400);
        assert!(contains_marker(&cut));
        assert!(!contains_marker("plain normal text"));
        let mid = elide_middle("0123456789abcdefghij", 4, 4, "");
        assert!(mid.starts_with("0123"));
        assert!(mid.ends_with("ghij"));
        assert!(mid.contains("12 of 20 chars omitted"));
    }
}
