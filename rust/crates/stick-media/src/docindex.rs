//! Recursive document chunking, indexing, citation formatting, backfill state,
//! and near-duplicate supersede detection mirroring `backend/stick/docindex.py`.

use crate::docread::read_pages;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::time::UNIX_EPOCH;
use stick_core::{DocumentChunk, Store};

pub const CHUNK_CHARS: usize = 500;
pub const CHUNK_OVERLAP: usize = 100;
pub const KV_BACKFILL: &str = "doc_backfill";

const SEPARATORS: &[&str] = &["\n\n", "\n", ". ", " "];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PageChunk {
    pub page: i64,
    pub idx: i64,
    pub text: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct BackfillEntry {
    pub mtime: f64,
    pub size: u64,
}

/// Split `text` recursively along the separator ladder (`\n\n`, `\n`, `. `, ` `),
/// capping chunks at `max_chars` with trailing `overlap` characters carried over.
pub fn chunk_text(text: &str, max_chars: usize, overlap: usize) -> Vec<String> {
    let limit = max_chars.max(40);
    let ov = overlap.min(limit / 2);
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return Vec::new();
    }
    if trimmed.chars().count() <= limit {
        return vec![trimmed.to_string()];
    }
    let pieces = split_recursive(trimmed, limit, 0);
    let mut out = Vec::new();
    let mut cur = String::new();
    for piece in pieces {
        if cur.is_empty() {
            cur = piece;
        } else if cur.chars().count() + 1 + piece.chars().count() <= limit {
            cur.push(' ');
            cur.push_str(&piece);
        } else {
            let emitted = cur.trim().to_string();
            if !emitted.is_empty() {
                out.push(emitted.clone());
            }
            let chars: Vec<char> = emitted.chars().collect();
            let tail_start = chars.len().saturating_sub(ov);
            let carry: String = chars[tail_start..].iter().collect();
            cur = if carry.trim().is_empty() {
                piece
            } else {
                format!("{} {piece}", carry.trim())
            };
            if cur.chars().count() > limit {
                let cchars: Vec<char> = cur.chars().collect();
                let mut p = 0usize;
                while p < cchars.len() {
                    let end = (p + limit).min(cchars.len());
                    let seg: String = cchars[p..end].iter().collect();
                    if !seg.trim().is_empty() {
                        out.push(seg.trim().to_string());
                    }
                    if end == cchars.len() {
                        break;
                    }
                    p = end.saturating_sub(ov).max(p + 1);
                }
                cur.clear();
            }
        }
    }
    if !cur.trim().is_empty() {
        out.push(cur.trim().to_string());
    }
    out
}

fn split_recursive(text: &str, limit: usize, sep_idx: usize) -> Vec<String> {
    if text.chars().count() <= limit {
        return vec![text.to_string()];
    }
    if sep_idx >= SEPARATORS.len() {
        let chars: Vec<char> = text.chars().collect();
        let mut out = Vec::new();
        let mut pos = 0usize;
        while pos < chars.len() {
            let end = (pos + limit).min(chars.len());
            out.push(chars[pos..end].iter().collect());
            pos = end;
        }
        return out;
    }
    let sep = SEPARATORS[sep_idx];
    let parts: Vec<&str> = text.split(sep).collect();
    if parts.len() <= 1 {
        return split_recursive(text, limit, sep_idx + 1);
    }
    let mut out = Vec::new();
    for p in parts {
        let pt = p.trim();
        if pt.is_empty() {
            continue;
        }
        if pt.chars().count() <= limit {
            out.push(pt.to_string());
        } else {
            out.extend(split_recursive(pt, limit, sep_idx + 1));
        }
    }
    out
}

pub fn chunk_pages(pages: &[String], max_chars: usize, overlap: usize) -> Vec<PageChunk> {
    let mut out = Vec::new();
    let mut idx = 0i64;
    for (p_i, page_text) in pages.iter().enumerate() {
        for piece in chunk_text(page_text, max_chars, overlap) {
            out.push(PageChunk {
                page: (p_i + 1) as i64,
                idx,
                text: piece,
            });
            idx += 1;
        }
    }
    out
}

pub fn cite(chunk: &DocumentChunk) -> String {
    format!("[{} page {}]", chunk.document, chunk.page.max(1))
}

pub fn cite_with_other(chunk: &DocumentChunk, other_file: bool) -> String {
    if other_file {
        format!("[{} page {}] [another file]", chunk.document, chunk.page.max(1))
    } else {
        cite(chunk)
    }
}

/// Where `word` stands as its own word: "rent.pdf" is not named by "current".
fn find_word(text: &str, word: &str) -> Option<usize> {
    text.match_indices(word).map(|(i, _)| i).find(|&i| {
        !text[..i].chars().next_back().is_some_and(char::is_alphanumeric)
            && !text[i + word.len()..].chars().next().is_some_and(char::is_alphanumeric)
    })
}

/// Indexed documents named in `question`, in the order they appear.
pub fn named_documents(store: &dyn Store, question: &str) -> Vec<String> {
    let q = question
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_ascii_lowercase();
    if q.is_empty() {
        return Vec::new();
    }
    let Ok(rows) = store.document_all_names() else {
        return Vec::new();
    };
    let mut found: Vec<(usize, String)> = Vec::new();
    let mut seen: std::collections::HashSet<String> = std::collections::HashSet::new();
    for (name, _, _) in rows {
        if name.is_empty() || !seen.insert(name.clone()) {
            continue;
        }
        let low = name.to_ascii_lowercase();
        let stem = low.rsplit_once('.').map(|(s, _)| s).unwrap_or(&low);
        if let Some(pos) = q.find(&low) {
            found.push((pos, name));
        } else if stem.len() >= 4 {
            if let Some(pos) = find_word(&q, stem) {
                found.push((pos, name));
            }
        }
    }
    found.sort_by_key(|(pos, _)| *pos);
    found.into_iter().map(|(_, n)| n).collect()
}

/// Read passages directly from `names` so a named file is never called silent
/// just because global FTS ranked it outside the top results.
pub fn passages_in<F>(
    store: &dyn Store,
    names: &[String],
    want_empty: bool,
    limit: usize,
    score: F,
) -> Vec<DocumentChunk>
where
    F: Fn(&str) -> usize,
{
    if names.is_empty() {
        return Vec::new();
    }
    let mut scored = Vec::new();
    for name in names {
        for chunk in store.recent_document_chunks(name, 200).unwrap_or_default() {
            let sc = if want_empty { 0 } else { score(&chunk.text) };
            scored.push((sc, chunk));
        }
    }
    scored.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.idx.cmp(&b.1.idx)));
    scored.into_iter().take(limit).map(|(_, c)| c).collect()
}

/// Move passages from files named in `question` to the front, keeping others
/// as fallback. Returns `(reordered, named_docs)`.
pub fn prefer_named(
    store: &dyn Store,
    question: &str,
    rows: Vec<DocumentChunk>,
) -> (Vec<DocumentChunk>, Vec<String>) {
    let named = named_documents(store, question);
    if named.is_empty() || rows.is_empty() {
        return (rows, named);
    }
    let mut first = Vec::new();
    let mut rest = Vec::new();
    for r in rows {
        if named.iter().any(|n| n == &r.document) {
            first.push(r);
        } else {
            rest.push(r);
        }
    }
    first.extend(rest);
    (first, named)
}

/// Index a document file into `document_chunks` + `document_fts`, replacing
/// any earlier chunks with the same logical `document` name.
pub fn index_document(store: &dyn Store, document: &str, path: &Path, now: f64) -> Result<usize, String> {
    let pages = read_pages(path).map_err(|e| e.to_string())?;
    let chunks = chunk_pages(&pages, CHUNK_CHARS, CHUNK_OVERLAP);
    let _ = store.delete_document_chunks(document);
    let path_str = path.to_string_lossy().into_owned();
    let mut count = 0usize;
    for ch in chunks {
        store
            .add_document_chunk(document, &path_str, ch.page, ch.idx, &ch.text, now)
            .map_err(|e| e.to_string())?;
        count += 1;
    }
    Ok(count)
}

/// Index every supported file under `dir`, skipping unchanged entries tracked
/// in `kv["doc_backfill"]` (keyed by path, value `{mtime, size}`).
pub fn backfill(store: &dyn Store, dir: &Path, now: f64) -> usize {
    let mut state: HashMap<String, BackfillEntry> = store
        .kv_get(KV_BACKFILL)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let Ok(entries) = fs::read_dir(dir) else {
        return 0;
    };
    let mut indexed = 0usize;
    for ent in entries.flatten() {
        let p = ent.path();
        if !p.is_file() {
            continue;
        }
        let ext = p
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if !matches!(ext.as_str(), "txt" | "md" | "csv" | "pdf" | "docx" | "pptx" | "xlsx") {
            continue;
        }
        let Ok(meta) = fs::metadata(&p) else {
            continue;
        };
        let mtime = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);
        let size = meta.len();
        let key = p.to_string_lossy().into_owned();
        if let Some(prev) = state.get(&key) {
            if (prev.mtime - mtime).abs() < 0.001 && prev.size == size {
                continue;
            }
        }
        let doc_name = p
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("document")
            .to_string();
        if index_document(store, &doc_name, &p, now).is_ok() {
            state.insert(key, BackfillEntry { mtime, size });
            indexed += 1;
        }
    }
    if indexed > 0 {
        if let Ok(json) = serde_json::to_string(&state) {
            let _ = store.kv_set(KV_BACKFILL, &json);
        }
    }
    indexed
}

fn is_identifier_line(line: &str) -> bool {
    let t = line.trim();
    if t.is_empty() || t.chars().count() > 40 {
        return false;
    }
    let low = t.to_ascii_lowercase();
    for pfx in ["invoice", "inv#", "order", "ref", "po#", "bill", "receipt"] {
        if low.starts_with(pfx) {
            return true;
        }
    }
    false
}

/// Detect whether `doc_b` is a minor revision of `doc_a` (<= 2 non-equal line
/// edits, ignoring letterhead identifiers like `Invoice #101` vs `Invoice #102`).
/// Returns `Some(winner_is_b)` based on newer mtime (`mtime_b >= mtime_a`), or
/// `None` if the two texts are genuinely different documents.
pub fn supersedes(text_a: &str, mtime_a: f64, text_b: &str, mtime_b: f64) -> Option<bool> {
    let lines_a: Vec<&str> = text_a
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect();
    let lines_b: Vec<&str> = text_b
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect();
    if lines_a.is_empty() || lines_b.is_empty() {
        return None;
    }
    let max_len = lines_a.len().max(lines_b.len());
    if max_len.abs_diff(lines_a.len().min(lines_b.len())) > 2 {
        return None;
    }
    let mut diffs = 0usize;
    let mut non_id_diffs = 0usize;
    let mut only_id_diffs = true;
    for i in 0..max_len {
        let a = lines_a.get(i).copied().unwrap_or("");
        let b = lines_b.get(i).copied().unwrap_or("");
        if a != b {
            diffs += 1;
            if is_identifier_line(a) && is_identifier_line(b) {
                // Letterhead invoice/order IDs alone do not mean a revision.
            } else {
                only_id_diffs = false;
                non_id_diffs += 1;
            }
        }
    }
    if diffs == 0 {
        return Some(mtime_b >= mtime_a);
    }
    if only_id_diffs || non_id_diffs > 2 {
        return None;
    }
    // Require substantial shared body (at least half the lines unchanged).
    if max_len.saturating_sub(diffs) * 2 < max_len {
        return None;
    }
    Some(mtime_b >= mtime_a)
}
