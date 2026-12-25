//! Outbound text sanitization and UTF-16 message splitting matching
//! `backend/stick/telegram.py` (`outgoing_text`) and `backend/stick/msgshape.py`.

pub const TG_SAFE_CHUNK_UTF16: usize = 4000;

/// Length counted in UTF-16 code units (Telegram's 4096 cap uses UTF-16 units,
/// so astral emoji cost 2 units rather than 1).
pub fn utf16_len(s: &str) -> usize {
    s.encode_utf16().count()
}

/// Strip NUL bytes, internal bookkeeping marker lines (`STATUS:`, `Need_access:`,
/// `BLOCKED:`), and tidy spacing before sending prose to the owner.
pub fn outgoing_text(text: &str) -> String {
    let cleaned = text.replace('\0', "");
    let mut kept_lines = Vec::new();
    for line in cleaned.lines() {
        if has_internal_marker(line) {
            continue;
        }
        kept_lines.push(line);
    }
    let joined = kept_lines.join("\n");
    let mut out = joined.trim().to_string();
    if let Some(first) = out.chars().next() {
        if first.is_ascii_lowercase() && !looks_like_url(&out) {
            let mut chars = out.chars();
            let upper = chars.next().unwrap().to_ascii_uppercase();
            out = format!("{upper}{}", chars.as_str());
        }
    }
    out
}

fn has_internal_marker(line: &str) -> bool {
    let low = line.to_ascii_lowercase();
    for marker in ["status:", "need_access:", "blocked:"] {
        if let Some(idx) = low.find(marker) {
            let before_ok = idx == 0
                || !low[..idx]
                    .chars()
                    .next_back()
                    .map(|c| c.is_alphanumeric() || c == '_')
                    .unwrap_or(false);
            if before_ok {
                return true;
            }
        }
    }
    false
}

fn looks_like_url(s: &str) -> bool {
    let low = s.to_ascii_lowercase();
    low.starts_with("http://")
        || low.starts_with("https://")
        || low.starts_with("ftp://")
        || low.starts_with("mailto:")
        || low.starts_with("www.")
}

/// Escape `<`, `>`, `&` for Telegram HTML parse mode.
pub fn escape_html(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            _ => out.push(ch),
        }
    }
    out
}

/// Split `text` into chunks each fitting within `limit_utf16` UTF-16 code units,
/// preferring paragraph breaks, then newlines, then whitespace.
pub fn split_utf16(text: &str, limit_utf16: usize) -> Vec<String> {
    let text = text.replace('\0', "");
    if text.trim().is_empty() {
        return Vec::new();
    }
    let limit = limit_utf16.max(1);
    if utf16_len(&text) <= limit {
        return vec![text];
    }

    let mut chunks = Vec::new();
    let mut remaining = text.as_str();
    while !remaining.is_empty() {
        if utf16_len(remaining) <= limit {
            let tail = remaining.trim();
            if !tail.is_empty() {
                chunks.push(tail.to_string());
            }
            break;
        }
        let max_byte = byte_index_for_utf16(remaining, limit);
        let prefix = &remaining[..max_byte];
        let cut = prefix
            .rfind("\n\n")
            .filter(|&i| i >= max_byte / 3)
            .or_else(|| prefix.rfind('\n').filter(|&i| i >= max_byte / 3))
            .or_else(|| prefix.rfind(' ').filter(|&i| i >= max_byte / 3))
            .unwrap_or(max_byte);
        let cut = if cut == 0 { max_byte } else { cut };
        let piece = remaining[..cut].trim_end();
        if !piece.is_empty() {
            chunks.push(piece.to_string());
        }
        remaining = remaining[cut..].trim_start();
    }
    chunks
}

fn byte_index_for_utf16(s: &str, budget: usize) -> usize {
    let mut used = 0usize;
    let mut last_idx = 0usize;
    for (idx, ch) in s.char_indices() {
        let cost = ch.len_utf16();
        if used + cost > budget {
            return if last_idx == 0 { idx + ch.len_utf8() } else { last_idx };
        }
        used += cost;
        last_idx = idx + ch.len_utf8();
    }
    s.len()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_astral_emoji_by_utf16_units() {
        // Each 😀 is 2 UTF-16 units; 10 emoji = 20 units.
        let s = "😀".repeat(10);
        assert_eq!(utf16_len(&s), 20);
        let parts = split_utf16(&s, 6);
        assert!(parts.len() >= 4);
        for p in &parts {
            assert!(utf16_len(p) <= 6, "chunk exceeded utf16 cap: {}", utf16_len(p));
        }
        assert_eq!(parts.concat(), s);
    }

    #[test]
    fn outgoing_text_strips_internal_markers_and_escapes_html() {
        let cleaned = outgoing_text("STATUS: DONE\nhello <world> & friends");
        assert_eq!(cleaned, "Hello <world> & friends");
        assert_eq!(escape_html(&cleaned), "Hello &lt;world&gt; &amp; friends");
        assert_eq!(outgoing_text("https://example.com/a"), "https://example.com/a");
    }
}
