//! WhatsApp formatting and code-fence-aware UTF-16 splitting ported from
//! `backend/stick/msgshape.py`.

use stick_telegram::msgshape::utf16_len;

/// True when `line` is strictly an opening/closing code fence (```` ``` ```` or ```` ```lang ````).
pub fn is_fence(line: &str) -> bool {
    let trimmed = line.trim();
    let Some(rest) = trimmed.strip_prefix("```") else {
        return false;
    };
    rest.bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'+' | b'.' | b'#' | b'-'))
}

fn fence_lang(line: &str) -> &str {
    line.trim().strip_prefix("```").unwrap_or("").trim()
}

fn is_list_item(line: &str) -> bool {
    let trimmed = line.trim_start();
    for marker in ["- ", "* ", "+ ", "• "] {
        if trimmed.starts_with(marker) {
            return true;
        }
    }
    let bytes = trimmed.as_bytes();
    let mut digits = 0usize;
    while digits < bytes.len() && digits < 3 && bytes[digits].is_ascii_digit() {
        digits += 1;
    }
    if digits > 0 && digits < bytes.len() && matches!(bytes[digits], b'.' | b')') {
        return bytes
            .get(digits + 1)
            .map(|b| b.is_ascii_whitespace())
            .unwrap_or(false);
    }
    false
}

fn is_heading_line(line: &str) -> bool {
    let bytes = line.as_bytes();
    let mut hashes = 0usize;
    while hashes < bytes.len() && hashes < 6 && bytes[hashes] == b'#' {
        hashes += 1;
    }
    if hashes == 0 || hashes >= bytes.len() || !matches!(bytes[hashes], b' ' | b'\t') {
        return false;
    }
    let mut idx = hashes;
    while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
        idx += 1;
    }
    idx < bytes.len()
}

fn is_word_or_underscore(ch: Option<char>) -> bool {
    ch.map(|c| c.is_alphanumeric() || c == '_').unwrap_or(false)
}

/// Convert markdown prose to WhatsApp's markup (`*bold*`, `_italic_`, plain
/// headings, `label: url`), leaving fenced code blocks and inline backtick
/// spans untouched so `__init__` and `**kwargs` are never corrupted.
pub fn for_whatsapp(text: &str) -> String {
    let lines: Vec<&str> = text.split('\n').collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < lines.len() {
        if i > 0 {
            out.push('\n');
        }
        let line = lines[i];
        if is_fence(line) {
            if let Some(close_rel) = lines[i + 1..].iter().position(|l| is_fence(l)) {
                let close = i + 1 + close_rel;
                for (offset, code_line) in lines[i..=close].iter().enumerate() {
                    if offset > 0 {
                        out.push('\n');
                    }
                    out.push_str(code_line);
                }
                i = close + 1;
                continue;
            }
        }
        out.push_str(&format_line_outside_backticks(line));
        i += 1;
    }
    out
}

fn format_line_outside_backticks(line: &str) -> String {
    let bytes = line.as_bytes();
    let mut out = String::with_capacity(line.len());
    let mut seg_start = 0usize;
    let mut at_line_start = true;
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] != b'`' {
            i += 1;
            continue;
        }
        let mut run = i;
        while run < bytes.len() && bytes[run] == b'`' {
            run += 1;
        }
        let width = run - i;
        let ticks = "`".repeat(width);
        let mut search = run;
        let mut found = None;
        while let Some(rel) = line[search..].find(&ticks) {
            let pos = search + rel;
            let before_ok = pos == run || bytes[pos - 1] != b'`';
            let after_ok = pos + width >= bytes.len() || bytes[pos + width] != b'`';
            if before_ok && after_ok {
                found = Some(pos);
                break;
            }
            search = pos + 1;
        }
        let Some(close) = found else {
            i = run;
            continue;
        };
        if i > seg_start {
            out.push_str(&format_inline(&line[seg_start..i], at_line_start));
            at_line_start = false;
        } else {
            at_line_start = false;
        }
        out.push_str(&line[i..close + width]);
        seg_start = close + width;
        i = seg_start;
    }
    if seg_start < bytes.len() {
        out.push_str(&format_inline(&line[seg_start..], at_line_start));
    }
    out
}

fn format_inline(input: &str, strip_heading: bool) -> String {
    let mut work = if strip_heading {
        strip_heading_prefix(input).to_string()
    } else {
        input.to_string()
    };
    work = rewrite_links(&work);
    work = rewrite_double_delim(&work, "**", '*', false);
    work = rewrite_double_delim(&work, "__", '_', true);
    work
}

fn strip_heading_prefix(line: &str) -> &str {
    let bytes = line.as_bytes();
    let mut hashes = 0usize;
    while hashes < bytes.len() && hashes < 6 && bytes[hashes] == b'#' {
        hashes += 1;
    }
    if hashes > 0 && hashes < bytes.len() && matches!(bytes[hashes], b' ' | b'\t') {
        let mut idx = hashes;
        while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
            idx += 1;
        }
        return &line[idx..];
    }
    line
}

fn rewrite_links(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut i = 0usize;
    while i < input.len() {
        if !input[i..].starts_with('[') {
            let ch = input[i..].chars().next().unwrap();
            out.push(ch);
            i += ch.len_utf8();
            continue;
        }
        let rest = &input[i + 1..];
        let Some(mid) = rest.find("](") else {
            out.push('[');
            i += 1;
            continue;
        };
        let label = &rest[..mid];
        let after_open = &rest[mid + 2..];
        if label.is_empty() || label.contains('\n') || label.contains(']') {
            out.push('[');
            i += 1;
            continue;
        }
        let Some(end_paren) = after_open.find(')') else {
            out.push('[');
            i += 1;
            continue;
        };
        let url = &after_open[..end_paren];
        let valid_url = (url.starts_with("http://") || url.starts_with("https://"))
            && !url.chars().any(char::is_whitespace);
        if valid_url {
            out.push_str(label);
            out.push_str(": ");
            out.push_str(url);
            i += 1 + mid + 2 + end_paren + 1;
        } else {
            out.push('[');
            i += 1;
        }
    }
    out
}

fn rewrite_double_delim(input: &str, delim: &str, single: char, word_bounded: bool) -> String {
    let mut out = String::with_capacity(input.len());
    let mut i = 0usize;
    while i < input.len() {
        if !input[i..].starts_with(delim) {
            let ch = input[i..].chars().next().unwrap();
            out.push(ch);
            i += ch.len_utf8();
            continue;
        }
        if word_bounded && is_word_or_underscore(input[..i].chars().next_back()) {
            out.push_str(delim);
            i += delim.len();
            continue;
        }
        let inner_start = i + delim.len();
        let mut search = inner_start;
        let mut matched_close = None;
        while let Some(rel) = input[search..].find(delim) {
            let pos = search + rel;
            if pos > inner_start {
                if !word_bounded
                    || !is_word_or_underscore(input[pos + delim.len()..].chars().next())
                {
                    matched_close = Some(pos);
                    break;
                }
            }
            search = pos + delim.len();
        }
        if let Some(close) = matched_close {
            out.push(single);
            out.push_str(&input[inner_start..close]);
            out.push(single);
            i = close + delim.len();
        } else {
            out.push_str(delim);
            i += delim.len();
        }
    }
    out
}

enum Unit {
    Fence { lang: String, lines: Vec<String> },
    Blank { line: String },
    Text { lines: Vec<String> },
}

impl Unit {
    fn render(&self) -> String {
        match self {
            Unit::Fence { lang, lines } => format!("```{lang}\n{}\n```", lines.join("\n")),
            Unit::Blank { line } => line.clone(),
            Unit::Text { lines } => lines.join("\n"),
        }
    }
}

fn build_units(lines: &[&str]) -> Vec<Unit> {
    let mut out = Vec::new();
    let mut i = 0usize;
    let n = lines.len();
    while i < n {
        let line = lines[i];
        if is_fence(line) {
            if let Some(rel) = lines[i + 1..].iter().position(|l| is_fence(l)) {
                let close = i + 1 + rel;
                out.push(Unit::Fence {
                    lang: fence_lang(line).to_string(),
                    lines: lines[i + 1..close].iter().map(|s| (*s).to_string()).collect(),
                });
                i = close + 1;
                continue;
            }
            out.push(Unit::Text {
                lines: vec![line.to_string()],
            });
            i += 1;
            continue;
        }
        if line.trim().is_empty() {
            out.push(Unit::Blank {
                line: line.to_string(),
            });
            i += 1;
            continue;
        }
        let mut item = vec![line.to_string()];
        i += 1;
        if is_list_item(line) {
            while i < n && !lines[i].trim().is_empty() && !is_list_item(lines[i]) && !is_fence(lines[i]) {
                item.push(lines[i].to_string());
                i += 1;
            }
        }
        out.push(Unit::Text { lines: item });
    }
    bind_headings(out)
}

fn bind_headings(units: Vec<Unit>) -> Vec<Unit> {
    let mut bound = Vec::new();
    let mut i = 0usize;
    while i < units.len() {
        let is_heading = match &units[i] {
            Unit::Text { lines } => lines.len() == 1 && is_heading_line(lines[0].trim()),
            _ => false,
        };
        if is_heading {
            let mut j = i + 1;
            let mut blanks = Vec::new();
            while j < units.len() {
                if let Unit::Blank { ref line } = units[j] {
                    blanks = vec![line.clone()];
                    j += 1;
                } else {
                    break;
                }
            }
            if j < units.len() {
                if let Unit::Text { lines: ref next_lines } = units[j] {
                    if let Unit::Text { lines: ref head_lines } = units[i] {
                        let mut merged = head_lines.clone();
                        merged.extend(blanks);
                        merged.extend(next_lines.clone());
                        bound.push(Unit::Text { lines: merged });
                        i = j + 1;
                        continue;
                    }
                }
            }
        }
        match &units[i] {
            Unit::Fence { lang, lines } => bound.push(Unit::Fence {
                lang: lang.clone(),
                lines: lines.clone(),
            }),
            Unit::Blank { line } => bound.push(Unit::Blank { line: line.clone() }),
            Unit::Text { lines } => bound.push(Unit::Text {
                lines: lines.clone(),
            }),
        }
        i += 1;
    }
    bound
}

fn cut_to_utf16(s: &str, budget: usize) -> usize {
    if utf16_len(s) <= budget {
        return s.len();
    }
    let mut used = 0usize;
    let mut last = 0usize;
    for (idx, ch) in s.char_indices() {
        let cost = ch.len_utf16();
        if used + cost > budget {
            return if last == 0 { idx + ch.len_utf8() } else { last };
        }
        used += cost;
        last = idx + ch.len_utf8();
    }
    s.len()
}

fn cut_over(parts: &mut Vec<String>, mut cur: String, limit: usize) -> String {
    while utf16_len(&cur) > limit {
        let at = cut_to_utf16(&cur, limit);
        parts.push(cur[..at].to_string());
        cur = cur[at..].to_string();
    }
    cur
}

fn take_part(parts: &mut Vec<String>, cur: String, sep: &str, next: &str, limit: usize) -> String {
    let prefix = if !cur.is_empty() && utf16_len(&cur) + utf16_len(sep) <= limit {
        parts.push(format!("{cur}{sep}"));
        ""
    } else {
        parts.push(cur);
        sep
    };
    cut_over(parts, format!("{prefix}{next}"), limit)
}

fn is_url_word(word: &str) -> bool {
    (word.starts_with("http://") || word.starts_with("https://"))
        && !word.chars().any(|c| c.is_whitespace() || matches!(c, '<' | '>' | '[' | ']' | '"' | '\''))
}

fn split_words(text: &str, limit: usize) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for word in text.split(' ') {
        if is_url_word(word) && utf16_len(word) > limit {
            if !cur.is_empty() {
                out.push(std::mem::take(&mut cur));
            }
            out.push(word.to_string());
            continue;
        }
        if !cur.is_empty() && utf16_len(&cur) + 1 + utf16_len(word) > limit {
            cur = take_part(&mut out, cur, " ", word, limit);
        } else {
            if !cur.is_empty() {
                cur.push(' ');
            }
            cur.push_str(word);
            cur = cut_over(&mut out, cur, limit);
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn split_sentences(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let bytes = text.as_bytes();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < bytes.len() {
        if matches!(bytes[i], b'.' | b'!' | b'?') && i + 1 < bytes.len() && bytes[i + 1].is_ascii_whitespace() {
            let end = i + 1;
            let piece = &text[start..end];
            if !piece.is_empty() {
                out.push(piece);
            }
            let mut next = end;
            while next < bytes.len() && bytes[next].is_ascii_whitespace() {
                next += 1;
            }
            start = next;
            i = next;
            continue;
        }
        i += 1;
    }
    if start < bytes.len() {
        out.push(&text[start..]);
    }
    out
}

fn split_long(text: &str, limit: usize) -> Vec<String> {
    let mut parts = Vec::new();
    let mut cur = String::new();
    for sentence in split_sentences(text) {
        if utf16_len(sentence) > limit {
            let prefix = if !cur.is_empty() {
                let c = std::mem::take(&mut cur);
                if utf16_len(&c) + 1 <= limit {
                    parts.push(format!("{c} "));
                    ""
                } else {
                    parts.push(c);
                    " "
                }
            } else {
                ""
            };
            let mut words = split_words(sentence, limit);
            if !prefix.is_empty() && !words.is_empty() {
                let mut extra = Vec::new();
                let head = cut_over(&mut extra, format!("{prefix}{}", words[0]), limit);
                extra.push(head);
                extra.extend(words.drain(1..));
                words = extra;
            }
            parts.extend(words);
            continue;
        }
        if !cur.is_empty() && utf16_len(&cur) + 1 + utf16_len(sentence) > limit {
            cur = take_part(&mut parts, cur, " ", sentence, limit);
        } else {
            if !cur.is_empty() {
                cur.push(' ');
            }
            cur.push_str(sentence);
        }
    }
    if !cur.is_empty() {
        parts.push(cur);
    }
    parts
}

fn split_fence(lang: &str, lines: &[String], limit: usize) -> Vec<String> {
    let render = |ls: &[String]| format!("```{lang}\n{}\n```", ls.join("\n"));
    let mut parts: Vec<Vec<String>> = Vec::new();
    let mut cur: Vec<String> = Vec::new();
    for orig in lines {
        let mut line = orig.as_str();
        loop {
            if !cur.is_empty() {
                let mut candidate = cur.clone();
                candidate.push(line.to_string());
                if utf16_len(&render(&candidate)) > limit {
                    parts.push(std::mem::take(&mut cur));
                    continue;
                }
            }
            if cur.is_empty() && utf16_len(&render(&[line.to_string()])) > limit {
                let chars: Vec<(usize, char)> = line.char_indices().collect();
                if chars.is_empty() {
                    cur.push(String::new());
                    break;
                }
                let mut lo = 1usize;
                let mut hi = chars.len();
                let mut best = 1usize;
                while lo <= hi {
                    let mid = (lo + hi) / 2;
                    let byte_end = if mid == chars.len() {
                        line.len()
                    } else {
                        chars[mid].0
                    };
                    if utf16_len(&render(&[line[..byte_end].to_string()])) <= limit {
                        best = mid;
                        lo = mid + 1;
                    } else if mid == 0 {
                        break;
                    } else {
                        hi = mid - 1;
                    }
                }
                let split_byte = if best >= chars.len() {
                    line.len()
                } else {
                    chars[best].0
                };
                parts.push(vec![line[..split_byte].to_string()]);
                line = &line[split_byte..];
                if line.is_empty() {
                    break;
                }
                continue;
            }
            cur.push(line.to_string());
            break;
        }
    }
    if !cur.is_empty() || parts.is_empty() {
        parts.push(cur);
    }
    parts.into_iter().map(|p| render(&p)).collect()
}

/// Split an outbound WhatsApp message into chunks fitting within `limit`
/// UTF-16 code units while keeping code fences balanced and URLs intact.
pub fn split_whatsapp(text: &str, limit: usize) -> Vec<String> {
    if text.trim().is_empty() {
        return Vec::new();
    }
    let limit = limit.max(1);
    if utf16_len(text) <= limit {
        return vec![text.to_string()];
    }
    let raw_lines: Vec<&str> = text.split('\n').collect();
    let units = build_units(&raw_lines);
    let mut out = Vec::new();
    let mut cur = String::new();
    for unit in units {
        match unit {
            Unit::Blank { .. } => {
                if !cur.is_empty() {
                    if utf16_len(&cur) + 1 > limit {
                        out.push(std::mem::take(&mut cur));
                        cur.push('\n');
                    } else {
                        cur.push('\n');
                    }
                }
            }
            Unit::Fence { lang, lines } => {
                let rendered = format!("```{lang}\n{}\n```", lines.join("\n"));
                if utf16_len(&rendered) > limit {
                    if !cur.trim().is_empty() {
                        out.push(cur.trim_end_matches('\n').to_string());
                        cur.clear();
                    }
                    out.extend(split_fence(&lang, &lines, limit));
                    continue;
                }
                let joined = if cur.is_empty() {
                    rendered.clone()
                } else {
                    format!("{cur}\n{rendered}")
                };
                if utf16_len(&joined) > limit {
                    if !cur.trim().is_empty() {
                        cur = take_part(&mut out, cur, "\n", &rendered, limit);
                    } else {
                        cur = rendered;
                    }
                } else {
                    cur = joined;
                }
            }
            Unit::Text { .. } => {
                let rendered = unit.render();
                if utf16_len(&rendered) > limit {
                    if !cur.trim().is_empty() {
                        out.push(cur.trim_end_matches('\n').to_string());
                        cur.clear();
                    }
                    out.extend(split_long(&rendered, limit));
                    continue;
                }
                let joined = if cur.is_empty() {
                    rendered.clone()
                } else {
                    format!("{cur}\n{rendered}")
                };
                if utf16_len(&joined) > limit {
                    if !cur.trim().is_empty() {
                        cur = take_part(&mut out, cur, "\n", &rendered, limit);
                    } else {
                        cur = rendered;
                    }
                } else {
                    cur = joined;
                }
            }
        }
    }
    if !cur.trim().is_empty() {
        out.push(cur);
    }
    out.into_iter().filter(|p| !p.trim().is_empty()).collect()
}
