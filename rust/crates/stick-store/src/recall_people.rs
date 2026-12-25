//! The people side of recall: a question that names a relation only the people
//! table holds, and the other facts about a person a result already reached.

use crate::memory::{map_memory_row, MEM_COLS};
use crate::memory_rules as mr;
use rusqlite::{params, Connection};
use std::collections::HashSet;
use stick_core::MemoryRow;

/// Capitalised words that are not somebody's name.
const NOT_NAMES: &[&str] = &[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january",
    "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "today", "tomorrow", "yesterday", "cell", "club", "society",
    "committee", "council", "team", "department", "road", "street", "college", "school",
];

fn singular(w: &str) -> String {
    let w = w.to_lowercase();
    if w.len() > 3 && w.ends_with('s') && !w.ends_with("ss") {
        w[..w.len() - 1].to_string()
    } else {
        w
    }
}

fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|c: char| !c.is_alphanumeric() && c != '\'')
        .filter(|w| !w.is_empty())
}

/// Up to three people whose relation or notes carry a word of the question.
pub(crate) fn by_relation(c: &Connection, asked: &[String]) -> Vec<String> {
    let want: HashSet<String> = asked.iter().map(|w| singular(w)).collect();
    let mut out = Vec::new();
    for (name, about) in people(c) {
        if words(&about).any(|w| want.contains(&singular(w))) {
            out.push(name);
            if out.len() == 3 {
                break;
            }
        }
    }
    out
}

fn people(c: &Connection) -> Vec<(String, String)> {
    let Ok(mut stmt) = c.prepare(
        "SELECT name, COALESCE(relation,'') || ' ' || COALESCE(notes,'') FROM people \
         WHERE merged_into IS NULL ORDER BY id",
    ) else {
        return Vec::new();
    };
    stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
        .map(|rows| rows.flatten().filter(|(n, _)| !n.is_empty()).collect())
        .unwrap_or_default()
}

/// Live facts that name `name` as a whole word, newest first.
pub(crate) fn facts_about(c: &Connection, name: &str, limit: usize) -> Vec<MemoryRow> {
    let sql = format!(
        "SELECT {MEM_COLS} FROM memory WHERE superseded_by IS NULL AND text LIKE ?1 \
         ORDER BY ts DESC LIMIT 40"
    );
    let Ok(mut stmt) = c.prepare(&sql) else {
        return Vec::new();
    };
    let low = name.to_lowercase();
    stmt.query_map(params![format!("%{name}%")], map_memory_row)
        .map(|rows| {
            rows.flatten()
                .filter(|r| words(&r.text).any(|w| w.to_lowercase() == low))
                .take(limit)
                .collect()
        })
        .unwrap_or_default()
}

/// Who the question or the facts found for it are about: known people, and the
/// capitalised words of those facts that can be a name.
pub(crate) fn reached(c: &Connection, query: &str, found: &[MemoryRow]) -> Vec<String> {
    let asked: HashSet<String> = words(query).map(str::to_lowercase).collect();
    let mut out: Vec<String> = people(c)
        .into_iter()
        .map(|(name, _)| name)
        .filter(|n| asked.contains(&n.to_lowercase()))
        .collect();
    for row in found {
        for w in words(&row.text) {
            let mut chars = w.chars();
            let name_like = chars.next().is_some_and(char::is_uppercase)
                && w.chars().count() >= 3
                && chars.all(char::is_lowercase)
                && !mr::is_stopword(w)
                && !NOT_NAMES.contains(&w.to_lowercase().as_str());
            if name_like && !out.iter().any(|n| n == w) {
                out.push(w.to_string());
            }
        }
    }
    out
}
