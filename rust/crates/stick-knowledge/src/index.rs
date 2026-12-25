//! Local chunk index and search, ported from `backend/stick/index.py`.
//! The Gemini network embedder is skipped; a deterministic hashed-trigram
//! embedder (same 768-dim cosine space and interface) covers the owner's
//! documents with no network calls.

use crate::open_db;
use regex::Regex;
use stick_core::Store;
use stick_safety::crypto::sha256;

pub const DIM: usize = 768;
pub const DEFAULT_MODEL: &str = "local-hash-trigram-v1";

pub fn ensure_schema(conn: &rusqlite::Connection) -> Result<(), String> {
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS document_vectors (\n\
           chunk_id INTEGER PRIMARY KEY,\n\
           document TEXT NOT NULL,\n\
           path TEXT NOT NULL,\n\
           dim INTEGER NOT NULL,\n\
           vec TEXT NOT NULL,\n\
           model TEXT NOT NULL,\n\
           ts REAL NOT NULL\n\
         );\n\
         CREATE INDEX IF NOT EXISTS idx_docvec_doc ON document_vectors(document);",
    )
    .map_err(|e| e.to_string())
}

fn hash_trigram(bytes: &[u8]) -> usize {
    let h = sha256(bytes);
    let n = u32::from_le_bytes([h[0], h[1], h[2], h[3]]) as usize;
    n % DIM
}

/// Deterministic bag-of-trigrams embedding, L2-normalised.
pub fn hashed_embedder(text: &str) -> Vec<f32> {
    let mut v = vec![0.0f32; DIM];
    let lower = text.to_lowercase();
    let chars: Vec<char> = lower.chars().collect();
    if chars.is_empty() {
        return v;
    }
    for i in 0..chars.len() {
        let end = (i + 3).min(chars.len());
        let mut buf = [0u8; 12];
        let mut n = 0usize;
        for c in &chars[i..end] {
            let mut b = [0u8; 4];
            let s = c.encode_utf8(&mut b);
            for byte in s.as_bytes() {
                if n < buf.len() {
                    buf[n] = *byte;
                    n += 1;
                }
            }
        }
        let idx = hash_trigram(&buf[..n]);
        v[idx] += 1.0;
    }
    let norm: f32 = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    if norm > 0.0 {
        for x in v.iter_mut() {
            *x /= norm;
        }
    }
    v
}

pub fn encode_vec(v: &[f32]) -> String {
    let mut out = String::with_capacity(v.len() * 10);
    for (i, x) in v.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push_str(&format!("{x:.6}"));
    }
    out
}

pub fn decode_vec(s: &str) -> Vec<f32> {
    s.split(',')
        .filter_map(|x| x.trim().parse::<f32>().ok())
        .collect()
}

pub fn cosine(a: &[f32], b: &[f32]) -> f32 {
    let n = a.len().min(b.len());
    if n == 0 {
        return 0.0;
    }
    let dot: f32 = (0..n).map(|i| a[i] * b[i]).sum();
    let na: f32 = (0..n).map(|i| a[i] * a[i]).sum::<f32>().sqrt();
    let nb: f32 = (0..n).map(|i| b[i] * b[i]).sum::<f32>().sqrt();
    if na == 0.0 || nb == 0.0 {
        0.0
    } else {
        dot / (na * nb)
    }
}

/// Embed and store every chunk of one document. Returns chunks indexed.
pub fn index_chunks(store: &dyn Store, document: &str, now: f64) -> Result<usize, String> {
    let conn = open_db(store)?;
    ensure_schema(&conn)?;
    let mut stmt = conn
        .prepare("SELECT id, path, text FROM document_chunks WHERE document=? ORDER BY idx")
        .map_err(|e| e.to_string())?;
    let rows: Vec<(i64, String, String)> = stmt
        .query_map(rusqlite::params![document], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?))
        })
        .map_err(|e| e.to_string())?
        .filter_map(Result::ok)
        .collect();
    drop(stmt);
    let mut n = 0;
    for (id, path, text) in rows {
        let vec = hashed_embedder(&text);
        conn.execute(
            "INSERT INTO document_vectors(chunk_id, document, path, dim, vec, model, ts) \
             VALUES (?,?,?,?,?,?,?) ON CONFLICT(chunk_id) DO UPDATE SET \
             document=excluded.document, path=excluded.path, dim=excluded.dim, \
             vec=excluded.vec, model=excluded.model, ts=excluded.ts",
            rusqlite::params![id, document, path, DIM as i64, encode_vec(&vec), DEFAULT_MODEL, now],
        )
        .map_err(|e| e.to_string())?;
        n += 1;
    }
    Ok(n)
}

#[derive(Debug, Clone)]
pub struct Hit {
    pub chunk_id: i64,
    pub document: String,
    pub path: String,
    pub page: i64,
    pub idx: i64,
    pub text: String,
    pub score: f32,
}

fn keyword_hits(conn: &rusqlite::Connection, query: &str, limit: usize) -> Vec<Hit> {
    let terms: Vec<String> = Regex::new(r"[A-Za-z0-9]{2,}")
        .unwrap()
        .find_iter(query)
        .map(|m| format!("\"{}\"*", m.as_str().replace('"', "")))
        .collect();
    if terms.is_empty() {
        return Vec::new();
    }
    let q = terms.join(" OR ");
    let sql = "SELECT c.id, c.document, c.path, c.page, c.idx, c.text, bm25(document_fts) \
               FROM document_fts JOIN document_chunks c ON c.id = document_fts.rowid \
               WHERE document_fts MATCH ? ORDER BY bm25(document_fts) LIMIT ?";
    let Ok(mut stmt) = conn.prepare(sql) else { return Vec::new() };
    stmt.query_map(rusqlite::params![q, limit as i64], |r| {
        Ok(Hit {
            chunk_id: r.get(0)?,
            document: r.get(1)?,
            path: r.get(2)?,
            page: r.get(3)?,
            idx: r.get(4)?,
            text: r.get(5)?,
            score: -(r.get::<_, f64>(6)? as f32),
        })
    })
    .map(|rows| rows.filter_map(Result::ok).collect())
    .unwrap_or_default()
}

pub fn vector_hits(conn: &rusqlite::Connection, query: &str, limit: usize) -> Vec<Hit> {
    let qv = hashed_embedder(query);
    let Ok(mut stmt) = conn.prepare(
        "SELECT v.chunk_id, c.document, c.path, c.page, c.idx, c.text, v.vec \
         FROM document_vectors v JOIN document_chunks c ON c.id = v.chunk_id",
    ) else {
        return Vec::new();
    };
    let rows = stmt.query_map([], |r| {
        Ok((
            r.get::<_, i64>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, i64>(3)?,
            r.get::<_, i64>(4)?,
            r.get::<_, String>(5)?,
            r.get::<_, String>(6)?,
        ))
    });
    let mut hits: Vec<Hit> = rows
        .into_iter()
        .flatten()
        .filter_map(Result::ok)
        .map(|(id, doc, path, page, idx, text, vec)| {
            let v = decode_vec(&vec);
            Hit {
                chunk_id: id,
                document: doc,
                path,
                page,
                idx,
                text,
                score: cosine(&qv, &v),
            }
        })
        .filter(|h| h.score > 0.0)
        .collect();
    hits.sort_by(|a, b| b.score.partial_cmp(&a.score).unwrap_or(std::cmp::Ordering::Equal));
    hits.truncate(limit);
    hits
}

pub fn search(store: &dyn Store, query: &str, limit: usize) -> Result<Vec<serde_json::Value>, String> {
    let conn = open_db(store)?;
    ensure_schema(&conn)?;
    let hits = keyword_hits(&conn, query, limit);
    Ok(hits
        .into_iter()
        .map(|h| {
            serde_json::json!({
                "chunk_id": h.chunk_id, "document": h.document, "path": h.path,
                "page": h.page, "idx": h.idx, "text": h.text, "score": h.score,
            })
        })
        .collect())
}

/// Keyword + vector results fused by reciprocal rank.
pub fn hybrid(
    store: &dyn Store,
    query: &str,
    limit: usize,
    k: f32,
) -> Result<Vec<serde_json::Value>, String> {
    let conn = open_db(store)?;
    ensure_schema(&conn)?;
    let kw = keyword_hits(&conn, query, limit * 2);
    let vec = vector_hits(&conn, query, limit * 2);
    let mut fused: std::collections::HashMap<i64, (f32, Hit)> = std::collections::HashMap::new();
    for (rank, h) in kw.into_iter().enumerate() {
        fused
            .entry(h.chunk_id)
            .and_modify(|(s, _)| *s += 1.0 / (k + rank as f32 + 1.0))
            .or_insert((1.0 / (k + rank as f32 + 1.0), h));
    }
    for (rank, h) in vec.into_iter().enumerate() {
        fused
            .entry(h.chunk_id)
            .and_modify(|(s, _)| *s += 1.0 / (k + rank as f32 + 1.0))
            .or_insert((1.0 / (k + rank as f32 + 1.0), h));
    }
    let mut items: Vec<(f32, Hit)> = fused.into_values().collect();
    items.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    items.truncate(limit);
    Ok(items
        .into_iter()
        .map(|(s, h)| {
            serde_json::json!({
                "chunk_id": h.chunk_id, "document": h.document, "path": h.path,
                "page": h.page, "idx": h.idx, "text": h.text, "score": s,
            })
        })
        .collect())
}

/// Top passages for a query, bounded by chars, like the Python retrieve.
pub fn retrieve(
    store: &dyn Store,
    query: &str,
    limit: usize,
    max_chars: usize,
) -> Result<(String, Vec<serde_json::Value>), String> {
    let hits = hybrid(store, query, limit, 60.0)?;
    let mut out = String::new();
    let mut used = Vec::new();
    for h in hits {
        let text = h["text"].as_str().unwrap_or("");
        if out.chars().count() + text.chars().count() > max_chars && !out.is_empty() {
            break;
        }
        let path = h["path"].as_str().unwrap_or("document");
        let page = h["page"].as_i64().unwrap_or(0);
        out.push_str(&format!("\n[{path} p.{page}]\n{text}\n"));
        used.push(h);
    }
    Ok((out.trim().to_string(), used))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hashed_embedder_is_deterministic_and_close_texts_rank_higher() {
        let a = hashed_embedder("flight to goa on friday");
        let b = hashed_embedder("flight to goa on friday");
        let c = hashed_embedder("invoice for office chairs");
        assert_eq!(a, b);
        assert!((a.iter().map(|x| x * x).sum::<f32>() - 1.0).abs() < 1e-4);
        assert!(cosine(&a, &b) > cosine(&a, &c));
        assert_eq!(decode_vec(&encode_vec(&a)).len(), DIM);

        let dir = std::env::temp_dir().join(format!("stick-knowledge-idx-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let s = stick_store::SqliteStore::open(&dir).unwrap();
        s.add_document_chunk("doc1", "/data/doc1.txt", 1, 0, "flight to goa on friday", 1.0)
            .unwrap();
        s.add_document_chunk("doc1", "/data/doc1.txt", 2, 1, "invoice for office chairs", 1.0)
            .unwrap();
        assert_eq!(index_chunks(&s, "doc1", 1.0).unwrap(), 2);
        let hits = hybrid(&s, "flight goa", 3, 60.0).unwrap();
        assert!(!hits.is_empty());
        assert!(hits[0]["text"].as_str().unwrap().contains("goa"));
        let (text, _) = retrieve(&s, "office chairs", 2, 2000).unwrap();
        assert!(text.contains("invoice"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
