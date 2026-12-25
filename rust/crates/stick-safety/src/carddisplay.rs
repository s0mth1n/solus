//! Approval-prompt display: make hidden content in a command visible.
//! Ported from `backend/stick/carddisplay.py` (originally from Hermes
//! `agent/redact_approval_display.py`, MIT; path-safety list from pylint
//! `checkers/unicode.py`).

fn is_bidi_control(ch: char) -> bool {
    matches!(
        ch as u32,
        0x202a..=0x202e | 0x2066..=0x2069
    )
}

fn is_line_or_para_sep(ch: char) -> bool {
    matches!(ch as u32, 0x2028 | 0x2029)
}

fn is_approval_blank_glyph(ch: char) -> bool {
    let c = ch as u32;
    matches!(
        c,
        0x034f
            | 0x115f
            | 0x1160
            | 0x17b4
            | 0x17b5
            | 0x180b..=0x180d
            | 0x180f
            | 0x2800
            | 0x3164
            | 0xffa0
            | 0xfe00..=0xfe0f
            | 0xe0100..=0xe01ef
    )
}

/// Approximation of Unicode general category `Cf` (Format) without external
/// Unicode data crates; covers the invisible/format ranges used to hide text.
fn is_format_char(ch: char) -> bool {
    let c = ch as u32;
    matches!(
        c,
        0x00ad
            | 0x0600..=0x0605
            | 0x061c
            | 0x06dd
            | 0x070f
            | 0x0890..=0x0891
            | 0x08e2
            | 0x180e
            | 0x200b..=0x200f
            | 0x202a..=0x202e
            | 0x2060..=0x2064
            | 0x2066..=0x206f
            | 0xfeff
            | 0xfff9..=0xfffb
            | 0x110bd
            | 0x110cd
            | 0x13430..=0x1343f
            | 0x1bca0..=0x1bca3
            | 0x1d173..=0x1d17a
            | 0xe0001
            | 0xe0020..=0xe007f
    )
}

fn is_private_use(ch: char) -> bool {
    let c = ch as u32;
    matches!(c, 0xe000..=0xf8ff | 0xf0000..=0xffffd | 0x100000..=0x10fffd)
}

fn is_nonchar_or_control(ch: char) -> bool {
    ch.is_control()
        || is_format_char(ch)
        || is_private_use(ch)
        || is_line_or_para_sep(ch)
        || matches!(ch as u32, 0xfdd0..=0xfdef | 0xfffe..=0xffff)
}

fn is_approval_space(ch: char) -> bool {
    matches!(
        ch as u32,
        0x20 | 0x09 | 0x00a0 | 0x1680 | 0x2000..=0x200a | 0x202f | 0x205f | 0x3000
    )
}

fn unicode_escape(ch: char) -> String {
    let c = ch as u32;
    if c <= 0xff {
        format!("\\x{c:02x}")
    } else if c <= 0xffff {
        format!("\\u{c:04x}")
    } else {
        format!("\\U{c:08x}")
    }
}

fn is_hidden(ch: char, prose: bool) -> bool {
    if prose {
        ch.is_control() || is_line_or_para_sep(ch) || is_bidi_control(ch)
    } else {
        is_approval_blank_glyph(ch) || is_nonchar_or_control(ch)
    }
}

fn is_plain_ascii_visible(ch: char) -> bool {
    matches!(ch as u32, 0x20..=0x7e | 0x09 | 0x0a)
}

fn escape_non_ascii_runs(text: &str, prose: bool) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        if is_plain_ascii_visible(ch) {
            out.push(ch);
            i += 1;
            continue;
        }
        let mut j = i + 1;
        while j < chars.len() && chars[j] == ch {
            j += 1;
        }
        let n = j - i;
        if is_hidden(ch, prose) {
            let esc = unicode_escape(ch);
            if n >= 4 {
                out.push_str(&format!("⟨{esc} ×{n}⟩"));
            } else {
                for _ in 0..n {
                    out.push_str(&esc);
                }
            }
        } else {
            for _ in 0..n {
                out.push(ch);
            }
        }
        i = j;
    }
    out
}

fn collapse_blank_lines(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '\n' {
            let mut j = i + 1;
            let mut newlines = 0usize;
            while j < chars.len() {
                let mut k = j;
                while k < chars.len() && is_approval_space(chars[k]) {
                    k += 1;
                }
                if k < chars.len() && chars[k] == '\n' {
                    newlines += 1;
                    j = k + 1;
                } else {
                    break;
                }
            }
            if newlines >= 3 {
                out.push_str(&format!("\n⟨+{newlines} blank lines⟩\n"));
                i = j;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn collapse_padding(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    let mut at_line_start = true;
    while i < chars.len() {
        if is_approval_space(chars[i]) {
            let mut j = i;
            while j < chars.len() && is_approval_space(chars[j]) {
                j += 1;
            }
            let len = j - i;
            let threshold = if at_line_start { 65 } else { 21 };
            if len >= threshold {
                out.push_str(&format!(" ⟨+{len} whitespace chars⟩ "));
            } else {
                for &c in &chars[i..j] {
                    out.push(c);
                }
            }
            at_line_start = false;
            i = j;
            continue;
        }
        at_line_start = chars[i] == '\n';
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// Make hidden content in an approval-prompt string visible; clean text passes unchanged.
pub fn sanitize_command_for_display(text: &str, prose: bool) -> String {
    if text.is_empty() {
        return String::new();
    }
    let out = escape_non_ascii_runs(text, prose);
    let out = collapse_blank_lines(&out);
    collapse_padding(&out)
}

/// Escape only bidirectional embeddings, overrides, and isolates (for tool output).
pub fn escape_bidi(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        if is_bidi_control(ch) {
            out.push_str(&unicode_escape(ch));
        } else {
            out.push(ch);
        }
    }
    out
}

fn is_unsafe_in_sentence(ch: char) -> bool {
    if ch == '\t' || ch == '\n' {
        return false;
    }
    if ch == '\u{200c}' || ch == '\u{200d}' {
        // ZWNJ / ZWJ are legitimate in Persian, Devanagari, and Indic paths.
        return false;
    }
    ch.is_control()
        || is_format_char(ch)
        || is_line_or_para_sep(ch)
        || matches!(ch, '\u{200f}' | '\u{200e}' | '\u{200b}' | '\u{feff}' | '\u{00ad}' | '\u{2060}')
}

/// Escape invisible/reordering code points in paths shown inside a sentence.
pub fn escape_unsafe(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        if is_unsafe_in_sentence(ch) {
            out.push_str(&unicode_escape(ch));
        } else {
            out.push(ch);
        }
    }
    out
}
