//! Per-turn `Sources:` footer builder mirroring `backend/stick/sources.py`.
//!
//! Records only pages whose text actually reached this turn. Idempotent: strips
//! any trailing `Sources:` block before writing a fresh one (max 8 lines).

use std::collections::HashSet;
use stick_core::SourceEntry;

pub const MAX_LINES: usize = 8;

const TRACKING_PARAMS: &[&str] = &[
    "gclid", "fbclid", "msclkid", "ref", "ref_src", "spm", "igshid", "mc_cid", "mc_eid", "yclid",
    "si",
];

/// Normalize URL so one page is one key: lower scheme/host, drop fragment,
/// tracking query parameters, and trailing slash.
pub fn norm_url(url: &str) -> String {
    let s = url.trim();
    let without_frag = s.split('#').next().unwrap_or(s);
    let (scheme, rest) = match without_frag.split_once("://") {
        Some((sc, r)) => (sc.to_ascii_lowercase(), r),
        None => return without_frag.trim_end_matches('/').to_string(),
    };
    let (host_part, path_and_q) = match rest.find('/') {
        Some(idx) => (&rest[..idx], &rest[idx..]),
        None => (rest, "/"),
    };
    let (path_raw, query_raw) = match path_and_q.split_once('?') {
        Some((p, q)) => (p, Some(q)),
        None => (path_and_q, None),
    };
    let path = {
        let p = path_raw.trim_end_matches('/');
        if p.is_empty() { "/" } else { p }
    };
    let kept_q: Vec<&str> = query_raw
        .map(|q| {
            q.split('&')
                .filter(|kv| {
                    let k = kv.split('=').next().unwrap_or("").to_ascii_lowercase();
                    !k.is_empty()
                        && !k.starts_with("utm_")
                        && !TRACKING_PARAMS.contains(&k.as_str())
                })
                .collect()
        })
        .unwrap_or_default();
    if kept_q.is_empty() {
        format!("{scheme}://{}{path}", host_part.to_ascii_lowercase())
    } else {
        format!(
            "{scheme}://{}{path}?{}",
            host_part.to_ascii_lowercase(),
            kept_q.join("&")
        )
    }
}

#[derive(Debug, Clone, Default)]
pub struct SourceLedger {
    pub pages: Vec<SourceEntry>,
}

impl SourceLedger {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn note(&mut self, url: &str, title: &str, route: &str) {
        let u = url.trim();
        if u.is_empty() {
            return;
        }
        let k = norm_url(u);
        for e in &mut self.pages {
            if norm_url(&e.url) == k {
                if !title.is_empty() && e.title.is_empty() {
                    e.title = title.chars().take(200).collect();
                }
                return;
            }
        }
        self.pages.push(SourceEntry {
            url: u.to_string(),
            title: title.chars().take(200).collect(),
            route: route.to_string(),
        });
    }

    pub fn is_empty(&self) -> bool {
        self.pages.is_empty()
    }
}

fn is_sources_header(line: &str) -> bool {
    let t = line
        .trim()
        .trim_matches(|c: char| matches!(c, '*' | '_' | '#'))
        .trim()
        .to_ascii_lowercase();
    t == "sources" || t.starts_with("sources:") || t.starts_with("sources :")
}

fn is_sources_item(line: &str) -> bool {
    let t = line.trim();
    if t.is_empty() {
        return true;
    }
    let low = t.to_ascii_lowercase();
    if low.contains("http://") || low.contains("https://") {
        return true;
    }
    if t.starts_with("- ") || t.starts_with("* ") || t.starts_with("• ") {
        return true;
    }
    let digits_len = t.chars().take_while(|c| c.is_ascii_digit()).count();
    if digits_len > 0 {
        let rest = &t[digits_len..];
        if rest.starts_with(". ") || rest.starts_with(") ") {
            return true;
        }
    }
    false
}

pub fn extract_urls(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut i = 0;
    while i < text.len() {
        let slice = &text[i..];
        let found = slice
            .find("https://")
            .into_iter()
            .chain(slice.find("http://"))
            .min();
        let Some(rel) = found else {
            break;
        };
        let start = i + rel;
        let tail = &text[start..];
        let mut end = start;
        for ch in tail.chars() {
            if ch.is_whitespace() || matches!(ch, '<' | '>' | '"' | '\'' | ')' | ']') {
                break;
            }
            end += ch.len_utf8();
        }
        let u = text[start..end]
            .trim_end_matches(|c: char| matches!(c, '.' | ',' | ';' | ':' | ')'))
            .to_string();
        if !u.is_empty() && !out.contains(&u) {
            out.push(u);
        }
        i = end.max(start + 1);
    }
    out
}

/// Split trailing `Sources:` block from the reply body, returning `(body, urls)`.
pub fn split_sources_block(text: &str) -> (String, Vec<String>) {
    let lines: Vec<&str> = text.split('\n').collect();
    let mut start = None;
    for i in (0..lines.len()).rev() {
        if !is_sources_header(lines[i]) {
            continue;
        }
        if lines[i + 1..].iter().all(|ln| is_sources_item(ln)) {
            start = Some(i);
            break;
        }
    }
    let Some(idx) = start else {
        return (text.to_string(), Vec::new());
    };
    let mut named = Vec::new();
    for ln in &lines[idx..] {
        for u in extract_urls(ln) {
            if !named.contains(&u) {
                named.push(u);
            }
        }
    }
    let out = lines[..idx].join("\n").trim_end().to_string();
    if out.trim().is_empty() {
        return (text.to_string(), named);
    }
    (out, named)
}

pub fn footer(pages: &[SourceEntry]) -> String {
    let mut seen = HashSet::new();
    let mut lines = Vec::new();
    for e in pages {
        let k = norm_url(&e.url);
        if k.is_empty() || !seen.insert(k) {
            continue;
        }
        lines.push(format!("- {}", e.url));
    }
    if lines.is_empty() {
        return String::new();
    }
    let mut out = vec!["Sources:".to_string()];
    out.extend(lines.iter().take(MAX_LINES).cloned());
    if lines.len() > MAX_LINES {
        out.push(format!("- and {} more pages read", lines.len() - MAX_LINES));
    }
    out.join("\n")
}

/// Idempotently apply the turn's `SourceLedger` as a trailing `Sources:` block.
/// Model-named URLs that were not actually read this turn are dropped.
pub fn apply(answer: &str, ledger: &SourceLedger) -> String {
    if answer.trim().is_empty() {
        return answer.to_string();
    }
    let (body, named) = split_sources_block(answer);
    if ledger.pages.is_empty() {
        return if body.trim().is_empty() {
            answer.to_string()
        } else {
            body
        };
    }
    let prior_tail = answer.get(body.len()..).unwrap_or("");
    let was_truncated_footer =
        prior_tail.contains("- and ") && prior_tail.contains(" more pages read");
    let keep: Vec<SourceEntry> = if !named.is_empty() && !was_truncated_footer {
        let want: HashSet<String> = named.iter().map(|u| norm_url(u)).collect();
        let filtered: Vec<SourceEntry> = ledger
            .pages
            .iter()
            .filter(|e| want.contains(&norm_url(&e.url)))
            .cloned()
            .collect();
        if filtered.is_empty() {
            ledger.pages.clone()
        } else {
            filtered
        }
    } else {
        ledger.pages.clone()
    };
    let block = footer(&keep);
    if block.is_empty() {
        return if body.trim().is_empty() {
            answer.to_string()
        } else {
            body
        };
    }
    let head = body.trim_end();
    if head.is_empty() {
        block
    } else {
        format!("{head}\n\n{block}")
    }
}
