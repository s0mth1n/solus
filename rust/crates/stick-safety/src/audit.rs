//! Secret audit, read-only inventory (counts only), and two-phase purge with
//! FTS repair. Ported from `backend/stick/audit.py`.

use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use rusqlite::{params, Connection};

use crate::redact::{luhn_ok, redact};

const REDACTED: &str = "[redacted]";

const AUDIT_TABLES: &[(&str, &str, bool)] = &[
    ("memory", "text", true),
    ("daily_notes", "text", true),
    ("constraints", "text", true),
    ("commitments", "text", true),
    ("summary_versions", "text", true),
    ("messages", "content", false),
    ("history_archive", "content", false),
    ("app_history", "text", false),
    ("task_notes", "text", false),
    ("tasks", "result", false),
];

fn kind_patterns() -> &'static Vec<(&'static str, Regex)> {
    static V: OnceLock<Vec<(&'static str, Regex)>> = OnceLock::new();
    V.get_or_init(|| {
        vec![
            (
                "pem",
                Regex::new(r"-----BEGIN [A-Z ]*PRIVATE KEY-----").unwrap(),
            ),
            (
                "jwt",
                Regex::new(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")
                    .unwrap(),
            ),
            (
                "provider_key",
                Regex::new(
                    r"\b(?:sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|glpat-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{20,}|(?:sk|rk)_live_[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{20,}|nvapi-[A-Za-z0-9_-]{20,})\b",
                )
                .unwrap(),
            ),
            (
                "connection_string",
                Regex::new(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@[^\s/]+").unwrap(),
            ),
            (
                "ssn",
                Regex::new(r"(\d{3})-(\d{2})-(\d{4})").unwrap(),
            ),
            (
                "card",
                Regex::new(r"(?:\d[ -]?){12,18}\d").unwrap(),
            ),
        ]
    })
}

fn digit_boundary_ok(text: &str, start: usize, end: usize) -> bool {
    let left_ok = text[..start]
        .chars()
        .next_back()
        .map(|c| !c.is_ascii_digit())
        .unwrap_or(true);
    let right_ok = text[end..]
        .chars()
        .next()
        .map(|c| !c.is_ascii_digit())
        .unwrap_or(true);
    left_ok && right_ok
}

fn ssn_ok(area: &str, group: &str, serial: &str) -> bool {
    if area == "000" || area == "666" || area.starts_with('9') {
        return false;
    }
    group != "00" && serial != "0000"
}

fn card_ok(raw: &str) -> bool {
    let digits: String = raw.chars().filter(|c| c.is_ascii_digit()).collect();
    if !(13..=19).contains(&digits.len()) {
        return false;
    }
    let unique: HashSet<char> = digits.chars().collect();
    if unique.len() == 1 {
        return false;
    }
    luhn_ok(&digits)
}

/// Counts per kind for one piece of text. Never returns matched values.
pub fn kinds_in(text: &str) -> BTreeMap<&'static str, usize> {
    let mut out = BTreeMap::new();
    if text.is_empty() {
        return out;
    }
    for (kind, pat) in kind_patterns() {
        let mut n = 0usize;
        for caps in pat.captures_iter(text) {
            let m = caps.get(0).unwrap();
            if *kind == "card" {
                if !digit_boundary_ok(text, m.start(), m.end()) || !card_ok(m.as_str()) {
                    continue;
                }
            } else if *kind == "ssn" {
                if !digit_boundary_ok(text, m.start(), m.end()) {
                    continue;
                }
                let area = caps.get(1).map(|c| c.as_str()).unwrap_or("");
                let group = caps.get(2).map(|c| c.as_str()).unwrap_or("");
                let serial = caps.get(3).map(|c| c.as_str()).unwrap_or("");
                if !ssn_ok(area, group, serial) {
                    continue;
                }
            }
            n += 1;
        }
        if n > 0 {
            out.insert(*kind, n);
        }
    }
    out
}

fn mask_text(text: &str) -> String {
    let mut out = text.to_string();
    for (kind, pat) in kind_patterns() {
        let mut rebuilt = String::with_capacity(out.len());
        let mut last = 0usize;
        for caps in pat.captures_iter(&out) {
            let m = caps.get(0).unwrap();
            rebuilt.push_str(&out[last..m.start()]);
            let replace = match *kind {
                "card" => digit_boundary_ok(&out, m.start(), m.end()) && card_ok(m.as_str()),
                "ssn" => {
                    let area = caps.get(1).map(|c| c.as_str()).unwrap_or("");
                    let group = caps.get(2).map(|c| c.as_str()).unwrap_or("");
                    let serial = caps.get(3).map(|c| c.as_str()).unwrap_or("");
                    digit_boundary_ok(&out, m.start(), m.end()) && ssn_ok(area, group, serial)
                }
                _ => true,
            };
            if replace {
                rebuilt.push_str(REDACTED);
            } else {
                rebuilt.push_str(m.as_str());
            }
            last = m.end();
        }
        rebuilt.push_str(&out[last..]);
        out = rebuilt;
    }
    redact(&out)
}

#[derive(Clone, Debug, Default)]
pub struct AuditReport {
    pub clean: bool,
    pub found: BTreeMap<String, usize>,
    pub scrubbed: usize,
}

#[derive(Clone, Debug, Default)]
pub struct InventoryReport {
    pub clean: bool,
    pub total: usize,
    pub by_kind: BTreeMap<String, usize>,
    pub places: BTreeMap<String, BTreeMap<String, usize>>,
    pub columns_scanned: usize,
    pub rows_scanned: usize,
}

#[derive(Clone, Debug, Default)]
pub struct PurgeReport {
    pub dry_run: bool,
    pub plan: BTreeMap<String, usize>,
    pub changed: BTreeMap<String, usize>,
    pub unmaskable: BTreeMap<String, usize>,
    pub rows: usize,
    pub rows_scanned: usize,
    pub committed: bool,
    pub after_total: usize,
}

fn quote_ident(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}

fn text_columns(conn: &Connection) -> Vec<(String, String)> {
    let mut out = Vec::new();
    let Ok(mut stmt) = conn.prepare(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name",
    ) else {
        return out;
    };
    let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) else {
        return out;
    };
    let tables: Vec<String> = rows.filter_map(Result::ok).collect();
    for tbl in tables {
        let sql = format!("PRAGMA table_info({})", quote_ident(&tbl));
        let Ok(mut p) = conn.prepare(&sql) else {
            continue;
        };
        let Ok(cols) = p.query_map([], |r| {
            Ok((r.get::<_, String>(1)?, r.get::<_, String>(2)?))
        }) else {
            continue;
        };
        for col in cols.filter_map(Result::ok) {
            let ty = col.1.to_uppercase();
            if ty == "TEXT" || ty == "CLOB" || ty.is_empty() {
                out.push((tbl.clone(), col.0));
            }
        }
    }
    out
}

fn fts_repair(conn: &Connection, table: &str, col: &str, rowid: i64, old: &str, new: &str) -> bool {
    let t = quote_ident(table);
    let c = quote_ident(col);
    let del_sql = format!("INSERT INTO {t}({t}, rowid, {c}) VALUES('delete', ?1, ?2)");
    let ins_sql = format!("INSERT INTO {t}(rowid, {c}) VALUES(?1, ?2)");
    conn.execute(&del_sql, params![rowid, old]).is_ok()
        && conn.execute(&ins_sql, params![rowid, new]).is_ok()
}

pub fn secret_audit(conn: &Connection, scrub: bool) -> AuditReport {
    let mut found: BTreeMap<String, usize> = BTreeMap::new();
    let mut fixed = 0usize;

    for (tbl, col, can_scrub) in AUDIT_TABLES {
        let sql = format!(
            "SELECT rowid, {} FROM {} WHERE {} IS NOT NULL",
            quote_ident(col),
            quote_ident(tbl),
            quote_ident(col)
        );
        let Ok(mut stmt) = conn.prepare(&sql) else {
            continue;
        };
        let Ok(rows) = stmt.query_map([], |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
        }) else {
            continue;
        };
        let items: Vec<(i64, String)> = rows.filter_map(Result::ok).collect();
        drop(stmt);

        let mut n = 0usize;
        for (rid, text) in items {
            if text.is_empty() {
                continue;
            }
            let red = redact(&text);
            if red == text {
                continue;
            }
            n += 1;
            if scrub && *can_scrub {
                if *tbl == "memory" {
                    let _ = fts_repair(conn, "memory_fts", "text", rid, &text, &red);
                }
                let upd = format!(
                    "UPDATE {} SET {}=?1 WHERE rowid=?2",
                    quote_ident(tbl),
                    quote_ident(col)
                );
                if conn.execute(&upd, params![red, rid]).is_ok() {
                    fixed += 1;
                }
            }
        }
        if n > 0 {
            found.insert((*tbl).to_string(), n);
        }
    }

    // Check chat summary KV entries.
    if let Ok(mut stmt) = conn.prepare(
        "SELECT k, v FROM kv WHERE k='chat_summary' OR k LIKE 'chat_summary:%'",
    ) {
        let entries: Vec<(String, String)> = stmt
            .query_map([], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
            })
            .map(|rows| rows.filter_map(Result::ok).collect())
            .unwrap_or_default();
        drop(stmt);
        for (k, raw) in entries {
            let Ok(mut val) = serde_json::from_str::<serde_json::Value>(&raw) else {
                continue;
            };
            if let Some(t) = val.get("text").and_then(|v| v.as_str()).map(str::to_string) {
                let red = redact(&t);
                if red != t {
                    *found.entry("summary".to_string()).or_insert(0) += 1;
                    if scrub {
                        val["text"] = serde_json::Value::String(red);
                        if let Ok(enc) = serde_json::to_string(&val) {
                            if conn
                                .execute("UPDATE kv SET v=?1 WHERE k=?2", params![enc, k])
                                .is_ok()
                            {
                                fixed += 1;
                            }
                        }
                    }
                }
            }
        }
    }

    AuditReport {
        clean: found.is_empty(),
        found,
        scrubbed: if scrub { fixed } else { 0 },
    }
}

pub fn secret_inventory(conn: &Connection, scan_cap: usize) -> InventoryReport {
    let columns = text_columns(conn);
    let mut places: BTreeMap<String, BTreeMap<String, usize>> = BTreeMap::new();
    let mut by_kind: BTreeMap<String, usize> = BTreeMap::new();
    let mut scanned = 0usize;

    for (tbl, col) in &columns {
        if scanned >= scan_cap {
            break;
        }
        let limit = (scan_cap - scanned).max(1) as i64;
        let sql = format!(
            "SELECT {} FROM {} WHERE {} IS NOT NULL LIMIT ?1",
            quote_ident(col),
            quote_ident(tbl),
            quote_ident(col)
        );
        let Ok(mut stmt) = conn.prepare(&sql) else {
            continue;
        };
        let Ok(rows) = stmt.query_map(params![limit], |r| r.get::<_, String>(0)) else {
            continue;
        };
        let mut hit: BTreeMap<String, usize> = BTreeMap::new();
        for text in rows.filter_map(Result::ok) {
            scanned += 1;
            for (kind, n) in kinds_in(&text) {
                *hit.entry(kind.to_string()).or_insert(0) += n;
            }
        }
        if !hit.is_empty() {
            for (k, n) in &hit {
                *by_kind.entry(k.clone()).or_insert(0) += *n;
            }
            places.insert(format!("{tbl}.{col}"), hit);
        }
    }

    let total: usize = by_kind.values().sum();
    InventoryReport {
        clean: by_kind.is_empty(),
        total,
        by_kind,
        places,
        columns_scanned: columns.len(),
        rows_scanned: scanned,
    }
}

pub fn secret_purge(conn: &Connection, dry_run: bool, scan_cap: usize) -> PurgeReport {
    let mut plan: BTreeMap<String, usize> = BTreeMap::new();
    let mut changed: BTreeMap<String, usize> = BTreeMap::new();
    let mut unmaskable: BTreeMap<String, usize> = BTreeMap::new();
    let mut scanned = 0usize;

    for (tbl, col) in text_columns(conn) {
        if scanned >= scan_cap {
            break;
        }
        let limit = (scan_cap - scanned).max(1) as i64;
        let sql = format!(
            "SELECT rowid, {} FROM {} WHERE {} IS NOT NULL LIMIT ?1",
            quote_ident(&col),
            quote_ident(&tbl),
            quote_ident(&col)
        );
        let Ok(mut stmt) = conn.prepare(&sql) else {
            continue;
        };
        let Ok(rows) = stmt.query_map(params![limit], |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
        }) else {
            continue;
        };
        let items: Vec<(i64, String)> = rows.filter_map(Result::ok).collect();
        drop(stmt);

        let is_fts = tbl.ends_with("_fts") || tbl.contains("_fts_");
        let place = format!("{tbl}.{col}");
        for (rid, text) in items {
            scanned += 1;
            if text.is_empty() || kinds_in(&text).is_empty() {
                continue;
            }
            let new = mask_text(&text);
            if new == text {
                continue;
            }
            *plan.entry(place.clone()).or_insert(0) += 1;
            if !kinds_in(&new).is_empty() {
                *unmaskable.entry(place.clone()).or_insert(0) += 1;
            }
            if dry_run {
                continue;
            }
            let upd = format!(
                "UPDATE {} SET {}=?1 WHERE rowid=?2",
                quote_ident(&tbl),
                quote_ident(&col)
            );
            if conn.execute(&upd, params![new, rid]).is_ok() {
                *changed.entry(place.clone()).or_insert(0) += 1;
                if is_fts {
                    let _ = fts_repair(conn, &tbl, &col, rid, &text, &new);
                }
            }
        }
    }

    if dry_run {
        let rows = plan.values().sum();
        return PurgeReport {
            dry_run: true,
            plan,
            changed,
            unmaskable,
            rows,
            rows_scanned: scanned,
            committed: false,
            after_total: 0,
        };
    }

    let after = secret_inventory(conn, scan_cap);
    let rows = changed.values().sum();
    PurgeReport {
        dry_run: false,
        plan,
        changed,
        unmaskable,
        rows,
        rows_scanned: scanned,
        committed: true,
        after_total: after.total,
    }
}
