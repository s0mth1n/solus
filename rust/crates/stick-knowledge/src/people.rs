//! People he mentions and what he promised them, ported from
//! `backend/stick/people.py` over the existing `people`, `person_facts` and
//! `commitments` tables.

use crate::open_db;
use regex::Regex;
use stick_core::Store;

pub fn clean_name(name: &str) -> String {
    let re = Regex::new(r"\s+").unwrap();
    let s = re.replace_all(name.trim(), " ");
    s.chars().take(80).collect::<String>().trim().to_string()
}

pub fn ensure(store: &dyn Store, name: &str, relation: Option<&str>, now: f64) -> Result<i64, String> {
    let name = clean_name(name);
    if name.is_empty() {
        return Err("empty name".to_string());
    }
    let conn = open_db(store)?;
    if let Ok(id) = conn.query_row(
        "SELECT id FROM people WHERE name = ? COLLATE NOCASE AND merged_into IS NULL",
        rusqlite::params![name],
        |r| r.get::<_, i64>(0),
    ) {
        if let Some(rel) = relation {
            if !rel.trim().is_empty() {
                let _ = conn.execute(
                    "UPDATE people SET relation=?, updated=? WHERE id=?",
                    rusqlite::params![rel.trim(), now, id],
                );
            }
        }
        return Ok(id);
    }
    conn.execute(
        "INSERT INTO people(name, relation, source, created, updated) VALUES (?,?,?,?,?)",
        rusqlite::params![name, relation.map(str::trim), "chat", now, now],
    )
    .map_err(|e| e.to_string())?;
    Ok(conn.last_insert_rowid())
}

pub fn find(store: &dyn Store, name: &str) -> Option<i64> {
    let conn = open_db(store).ok()?;
    conn.query_row(
        "SELECT id FROM people WHERE name = ? COLLATE NOCASE AND merged_into IS NULL",
        rusqlite::params![clean_name(name)],
        |r| r.get(0),
    )
    .ok()
}

pub fn merge(store: &dyn Store, keep: i64, drop: i64, now: f64) -> Result<(), String> {
    if keep == drop {
        return Ok(());
    }
    let conn = open_db(store)?;
    conn.execute(
        "UPDATE person_facts SET person_id=? WHERE person_id=?",
        rusqlite::params![keep, drop],
    )
    .map_err(|e| e.to_string())?;
    conn.execute(
        "UPDATE people SET merged_into=?, merged_at=?, updated=? WHERE id=?",
        rusqlite::params![keep, now, now, drop],
    )
    .map_err(|e| e.to_string())?;
    conn.execute(
        "UPDATE people SET updated=? WHERE id=?",
        rusqlite::params![now, keep],
    )
    .map_err(|e| e.to_string())?;
    Ok(())
}

pub fn split(store: &dyn Store, person_id: i64, fact_id: i64, new_name: &str, now: f64) -> Result<i64, String> {
    let conn = open_db(store)?;
    let (text, kind, source): (String, String, String) = conn
        .query_row(
            "SELECT text, kind, source FROM person_facts WHERE id=? AND person_id=?",
            rusqlite::params![fact_id, person_id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .map_err(|_| "fact not found for that person".to_string())?;
    drop(conn);
    let new_id = ensure(store, new_name, None, now)?;
    if new_id == person_id {
        return Err("new name is the same person".to_string());
    }
    let conn = open_db(store)?;
    conn.execute(
        "UPDATE person_facts SET person_id=? WHERE id=?",
        rusqlite::params![new_id, fact_id],
    )
    .map_err(|e| e.to_string())?;
    let _ = (text, kind, source);
    Ok(new_id)
}

pub fn set_phone(store: &dyn Store, person_id: i64, digits: &str) -> Result<bool, String> {
    let conn = open_db(store)?;
    let n = conn
        .execute(
            "UPDATE people SET wa_phone=? WHERE id=?",
            rusqlite::params![digits, person_id],
        )
        .map_err(|e| e.to_string())?;
    Ok(n > 0)
}

pub fn add_fact_with_source(
    store: &dyn Store,
    person_id: i64,
    text: &str,
    kind: &str,
    source: &str,
    due: Option<f64>,
    now: f64,
) -> Result<i64, String> {
    let text = text.trim();
    if text.is_empty() {
        return Err("empty fact".to_string());
    }
    if crate::looks_secret(text) {
        return Err("never store secrets".to_string());
    }
    let kind = match kind {
        "about" | "owes_me" | "i_owe" | "discussed" | "sent" | "follow_up" | "promise" => kind,
        _ => "about",
    };
    let conn = open_db(store)?;
    conn.execute(
        "INSERT INTO person_facts(person_id, kind, text, source, ts, due, done) VALUES (?,?,?,?,?,?,0)",
        rusqlite::params![person_id, kind, text, source, now, due.unwrap_or(0.0)],
    )
    .map_err(|e| e.to_string())?;
    let id = conn.last_insert_rowid();
    let _ = conn.execute(
        "UPDATE people SET updated=?, last_spoke=? WHERE id=?",
        rusqlite::params![now, now, person_id],
    );
    Ok(id)
}

pub fn add_fact(
    store: &dyn Store,
    person_id: i64,
    text: &str,
    kind: &str,
    due: Option<f64>,
    now: f64,
) -> Result<i64, String> {
    add_fact_with_source(store, person_id, text, kind, "chat", due, now)
}

pub fn facts(store: &dyn Store, person_id: i64) -> Vec<serde_json::Value> {
    let Ok(conn) = open_db(store) else { return Vec::new() };
    let Ok(mut stmt) = conn.prepare(
        "SELECT id, kind, text, ts, due, done, source FROM person_facts WHERE person_id=? ORDER BY ts DESC, id DESC",
    ) else {
        return Vec::new();
    };
    stmt.query_map(rusqlite::params![person_id], |r| {
        Ok(serde_json::json!({
            "id": r.get::<_, i64>(0)?,
            "kind": r.get::<_, String>(1)?,
            "text": r.get::<_, String>(2)?,
            "ts": r.get::<_, f64>(3)?,
            "due": r.get::<_, f64>(4)?,
            "done": r.get::<_, f64>(5)?,
            "source": r.get::<_, String>(6)?,
        }))
    })
    .map(|rows| rows.filter_map(Result::ok).collect())
    .unwrap_or_default()
}

pub fn group_mentions(
    store: &dyn Store,
    chat_id: i64,
    name: &str,
    limit: usize,
) -> Vec<(String, String, f64)> {
    let Ok(conn) = open_db(store) else { return Vec::new() };
    let pat = format!("%{}%", name.trim().to_ascii_lowercase());
    let Ok(mut stmt) = conn.prepare(
        "SELECT from_name, text, ts FROM group_log \
         WHERE chat_id=? AND (lower(from_name) LIKE ? OR lower(text) LIKE ?) \
         ORDER BY ts DESC, id DESC LIMIT ?",
    ) else {
        return Vec::new();
    };
    stmt.query_map(rusqlite::params![chat_id, pat, pat, limit as i64], |r| {
        Ok((r.get(0)?, r.get(1)?, r.get(2)?))
    })
    .map(|rows| rows.filter_map(Result::ok).collect())
    .unwrap_or_default()
}

pub fn summary(store: &dyn Store, name: &str) -> Option<String> {
    let id = find(store, name)?;
    let conn = open_db(store).ok()?;
    let (n, relation): (String, Option<String>) = conn
        .query_row(
            "SELECT name, relation FROM people WHERE id=?",
            rusqlite::params![id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .ok()?;
    let fs = facts(store, id);
    if fs.is_empty() {
        return Some(format!(
            "{n}{}",
            relation.map(|r| format!(" ({r})")).unwrap_or_default()
        ));
    }
    let mut corrected_kinds: std::collections::HashSet<String> = std::collections::HashSet::new();
    let mut lines: Vec<String> = Vec::new();
    for f in &fs {
        let kind = f["kind"].as_str().unwrap_or("about");
        if matches!(kind, "promise" | "follow_up") {
            continue;
        }
        let src = f["source"].as_str().unwrap_or("");
        if src == "correction" {
            corrected_kinds.insert(kind.to_string());
        } else if corrected_kinds.contains(kind) {
            continue;
        }
        lines.push(format!("- {}", f["text"].as_str().unwrap_or("")));
        if lines.len() >= 8 {
            break;
        }
    }
    let promises: Vec<String> = fs
        .iter()
        .filter(|f| {
            matches!(f["kind"].as_str(), Some("promise") | Some("follow_up"))
                && f["done"].as_f64().unwrap_or(0.0) == 0.0
        })
        .take(5)
        .map(|f| format!("- {}", f["text"].as_str().unwrap_or("")))
        .collect();
    let mut out = format!(
        "{n}{}",
        relation.map(|r| format!(" ({r})")).unwrap_or_default()
    );
    if !lines.is_empty() {
        out.push('\n');
        out.push_str(&lines.join("\n"));
    }
    if !promises.is_empty() {
        out.push_str("\nOpen promises:\n");
        out.push_str(&promises.join("\n"));
    }
    Some(out)
}

/// Names of known people mentioned in text, longest name first.
pub fn mentions_in(store: &dyn Store, text: &str) -> Vec<(i64, String)> {
    let Ok(conn) = open_db(store) else { return Vec::new() };
    let Ok(mut stmt) = conn.prepare(
        "SELECT id, name FROM people WHERE merged_into IS NULL ORDER BY length(name) DESC",
    ) else {
        return Vec::new();
    };
    let people: Vec<(i64, String)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))
        .map(|r| r.filter_map(Result::ok).collect())
        .unwrap_or_default();
    let low = text.to_lowercase();
    let mut out = Vec::new();
    for (id, name) in people {
        let re = Regex::new(&format!(r"(?i)\b{}\b", regex::escape(&name))).unwrap();
        if re.is_match(&low) {
            out.push((id, name));
        }
    }
    out
}

/// Recognize a promise to a named person: "I promised Asha ...", "tell Ravi ...".
pub fn promises_in(text: &str) -> Vec<(String, String)> {
    let re = Regex::new(
        r"(?i)\b(?:i\s+promised|i\s+owe|promised|tell|remind|call|message|ask)\s+([A-Z][a-zA-Z]+)(?:\s+that)?\s+(.+)",
    )
    .unwrap();
    let mut out = Vec::new();
    for c in re.captures_iter(text) {
        let name = clean_name(&c[1]);
        let what = c[2].trim().trim_end_matches(['.', '!']).to_string();
        if !name.is_empty() && what.chars().count() >= 3 {
            out.push((name, what));
        }
    }
    out
}

/// Record an open promise for a person; returns the fact id.
pub fn follow_up(store: &dyn Store, name: &str, what: &str, due: Option<f64>, now: f64) -> Result<i64, String> {
    let id = ensure(store, name, None, now)?;
    for f in facts(store, id) {
        if f["kind"].as_str() == Some("promise")
            && f["done"].as_f64().unwrap_or(0.0) == 0.0
            && f["text"].as_str().unwrap_or("").to_lowercase() == what.trim().to_lowercase()
        {
            return Ok(f["id"].as_i64().unwrap_or(0));
        }
    }
    add_fact(store, id, what, "promise", due, now)
}

pub fn close(store: &dyn Store, fact_id: i64, now: f64) -> bool {
    let Ok(conn) = open_db(store) else { return false };
    conn.execute(
        "UPDATE person_facts SET done=? WHERE id=? AND done=0",
        rusqlite::params![now, fact_id],
    )
    .map(|n| n > 0)
    .unwrap_or(false)
}

/// Open promises due by `before` (or with no due time).
pub fn due(store: &dyn Store, before: f64) -> Vec<serde_json::Value> {
    let Ok(conn) = open_db(store) else { return Vec::new() };
    let Ok(mut stmt) = conn.prepare(
        "SELECT f.id, p.name, f.text, f.due, f.ts, f.person_id \
         FROM person_facts f JOIN people p ON p.id=f.person_id \
         WHERE f.kind IN ('promise', 'follow_up') AND f.done=0 AND p.merged_into IS NULL \
           AND (f.due=0 OR f.due<=?) ORDER BY f.due, f.ts",
    ) else {
        return Vec::new();
    };
    stmt.query_map(rusqlite::params![before], |r| {
        Ok(serde_json::json!({
            "id": r.get::<_, i64>(0)?,
            "name": r.get::<_, String>(1)?,
            "text": r.get::<_, String>(2)?,
            "due": r.get::<_, f64>(3)?,
            "ts": r.get::<_, f64>(4)?,
            "person_id": r.get::<_, i64>(5)?,
        }))
    })
    .map(|rows| rows.filter_map(Result::ok).collect())
    .unwrap_or_default()
}

/// One line for what he promised over a week ago and has not closed, or "".
pub fn stale_owed(store: &dyn Store, now: f64) -> String {
    let Ok(conn) = open_db(store) else { return String::new() };
    let Ok(mut stmt) = conn.prepare(
        "SELECT p.name, f.text, f.ts FROM person_facts f JOIN people p ON p.id=f.person_id \
         WHERE f.kind IN ('i_owe', 'promise') AND f.done=0 AND p.merged_into IS NULL AND f.ts<=? ORDER BY f.ts",
    ) else {
        return String::new();
    };
    let rows: Vec<(String, String, f64)> = stmt
        .query_map(rusqlite::params![now - 7.0 * 86400.0], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
        .map(|rows| rows.filter_map(Result::ok).collect())
        .unwrap_or_default();
    if rows.is_empty() {
        return String::new();
    }
    let named: Vec<String> = rows
        .iter()
        .take(3)
        .map(|(name, text, ts)| {
            let text: String = text.trim().chars().take(80).collect();
            format!("{name} - {text} ({} days)", ((now - ts) / 86400.0) as i64)
        })
        .collect();
    let head = if rows.len() == 1 {
        "One thing you owe someone is over a week old: ".to_string()
    } else {
        format!("{} things you owe people are over a week old: ", rows.len())
    };
    let more = if rows.len() > 3 { format!(", and {} more", rows.len() - 3) } else { String::new() };
    format!("{head}{}{more}.", named.join("; "))
}

pub fn render_due(items: &[serde_json::Value]) -> String {
    if items.is_empty() {
        return String::new();
    }
    let lines: Vec<String> = items
        .iter()
        .map(|i| {
            format!(
                "- {}: {}",
                i["name"].as_str().unwrap_or("Someone"),
                i["text"].as_str().unwrap_or("")
            )
        })
        .collect();
    format!("Promises you made:\n{}", lines.join("\n"))
}

/// A direct answer about a person: summary, or a clear "no record".
pub fn answer(store: &dyn Store, name: &str) -> String {
    match summary(store, name) {
        Some(s) => s,
        None => format!("No record for {name} yet."),
    }
}

/// The people table against the chat he actually wrote: names he uses that
/// the table does not know, and entries that do not look like a person.
pub fn audit(store: &dyn Store, limit: usize) -> serde_json::Value {
    let conn = match open_db(store) {
        Ok(c) => c,
        Err(_) => {
            return serde_json::json!({
                "unknown": [], "suspect": [], "known": 0, "messages": 0
            });
        }
    };
    let texts: Vec<String> = conn
        .prepare(
            "SELECT content FROM messages WHERE role='user' ORDER BY id DESC LIMIT ?",
        )
        .ok()
        .and_then(|mut stmt| {
            stmt.query_map(rusqlite::params![limit as i64], |r| r.get::<_, String>(0))
                .map(|rows| rows.filter_map(Result::ok).collect::<Vec<_>>())
                .ok()
        })
        .unwrap_or_default();
    let known: std::collections::HashSet<String> = conn
        .prepare("SELECT name FROM people WHERE merged_into IS NULL")
        .ok()
        .and_then(|mut stmt| {
            stmt.query_map([], |r| r.get::<_, String>(0))
                .map(|rows| rows.filter_map(Result::ok).collect::<Vec<_>>())
                .ok()
        })
        .unwrap_or_default()
        .into_iter()
        .map(|n| n.trim().to_ascii_lowercase())
        .filter(|n| !n.is_empty())
        .collect();
    let not_a_name = [
        "i", "okay", "ok", "yes", "no", "yeah", "bro", "dude", "just", "and",
        "but", "the", "why", "what", "how", "when", "where", "who", "give",
        "put", "add", "cant", "can", "do", "is", "it", "that", "this", "now",
        "please", "thanks", "hey", "hi", "hello", "so", "then", "if", "make",
        "sure", "also", "actually", "telegram", "whatsapp", "github", "gmail",
        "slack", "instinct", "stick", "iphone", "android", "chrome", "linux",
        "windows", "mac", "api", "pr", "app",
    ];
    let name_before = [
        "to", "with", "from", "for", "told", "about", "called", "ask", "asked",
        "message", "messaged", "call", "meet", "ping", "text", "texted", "msg",
        "hey", "hi", "dear", "thanks", "thank",
    ];
    let name_after = [
        "said", "says", "told", "called", "asked", "wants", "messaged",
        "texted", "replied", "pinged", "works", "lives", "sent", "gave",
        "needs", "knows", "thinks", "wrote", "came", "went",
    ];
    let date_words: std::collections::HashSet<&str> = [
        "january", "february", "march", "april", "may", "june", "july",
        "august", "september", "october", "november", "december",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
        "sunday",
    ]
    .into_iter()
    .collect();
    let re_word = regex::Regex::new(r"[A-Za-z']+").unwrap();
    let re_cap = regex::Regex::new(r"^[A-Z][a-z]{2,}$").unwrap();
    let mut lowercase: std::collections::HashSet<String> = std::collections::HashSet::new();
    let mut seen: std::collections::HashMap<String, u32> = std::collections::HashMap::new();
    let mut names: std::collections::HashSet<String> = std::collections::HashSet::new();
    for text in &texts {
        for w in re_word.find_iter(text).map(|m| m.as_str()) {
            if w.to_ascii_lowercase() == w {
                lowercase.insert(w.to_ascii_lowercase());
            }
        }
        let words: Vec<&str> = re_word.find_iter(text).map(|m| m.as_str()).collect();
        for (i, w) in words.iter().enumerate() {
            if !re_cap.is_match(w) {
                continue;
            }
            let prev = if i > 0 { words[i - 1].to_ascii_lowercase() } else { String::new() };
            let nxt = if i + 1 < words.len() { words[i + 1].to_ascii_lowercase() } else { String::new() };
            if name_before.iter().any(|b| *b == prev.as_str())
                || name_after.iter().any(|a| *a == nxt.as_str())
            {
                names.insert(w.to_string());
            }
            *seen.entry(w.to_ascii_lowercase()).or_insert(0) += 1;
        }
    }
    let mut unknown: Vec<String> = names
        .into_iter()
        .filter(|w| {
            let lw = w.to_ascii_lowercase();
            !known.contains(&lw)
                && !not_a_name.iter().any(|n| *n == lw.as_str())
                && !lowercase.contains(&lw)
                && !date_words.contains(lw.as_str())
        })
        .collect();
    unknown.sort();
    let mut suspect: Vec<serde_json::Value> = Vec::new();
    let mut known_sorted: Vec<String> = known.iter().cloned().collect();
    known_sorted.sort();
    for n in known_sorted {
        let mut why = String::new();
        if date_words.contains(n.as_str()) {
            why = "a date word, not a person".to_string();
        } else if not_a_name.iter().any(|x| *x == n.as_str()) {
            why = "a word that is not a person".to_string();
        } else if !seen.contains_key(n.as_str()) {
            why = "never appears in his messages".to_string();
        }
        if !why.is_empty() {
            suspect.push(serde_json::json!({"name": n, "why": why}));
        }
    }
    serde_json::json!({
        "unknown": unknown,
        "suspect": suspect,
        "known": known.len(),
        "messages": texts.len(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn people_ensure_facts_promises_due_merge_split() {
        let dir = std::env::temp_dir().join(format!("stick-knowledge-ppl-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let s = stick_store::SqliteStore::open(&dir).unwrap();
        let id = ensure(&s, "Asha", Some("friend"), 1.0).unwrap();
        assert_eq!(id, ensure(&s, " asha ", None, 2.0).unwrap());
        add_fact(&s, id, "works at Infosys", "about", None, 2.0).unwrap();
        assert!(summary(&s, "Asha").unwrap().contains("Infosys"));
        let ps = promises_in("I promised Ravi to send the deck tomorrow");
        assert_eq!(ps[0].0, "Ravi");
        let fid = follow_up(&s, "Ravi", "send the deck", Some(100.0), 3.0).unwrap();
        let d = due(&s, 150.0);
        assert_eq!(d.len(), 1);
        assert!(render_due(&d).contains("Ravi"));
        assert!(close(&s, fid, 4.0));
        assert!(due(&s, 150.0).is_empty());
        let rid = find(&s, "Ravi").unwrap();
        let about = add_fact(&s, rid, "lives in Delhi", "about", None, 5.0).unwrap();
        let sid = split(&s, rid, about, "Ravi Kumar", 6.0).unwrap();
        assert!(summary(&s, "Ravi Kumar").unwrap().contains("Delhi"));
        merge(&s, id, sid, 7.0).unwrap();
        assert!(find(&s, "Ravi Kumar").is_none());
        assert!(summary(&s, "Asha").unwrap().contains("Delhi"));
        assert!(answer(&s, "Nobody").contains("No record"));
        let m = mentions_in(&s, "I met Asha yesterday");
        assert!(m.iter().any(|(_, n)| n == "Asha"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}

/// (id, name, telegram chat) of the people a name points at: the exact one,
/// or else everyone whose name has that word in it.
pub fn matches(store: &dyn Store, name: &str) -> Vec<(i64, String, Option<i64>)> {
    let Ok(conn) = open_db(store) else {
        return Vec::new();
    };
    let wanted = clean_name(name).to_lowercase();
    let Ok(mut stmt) = conn.prepare("SELECT id, name, tg_chat_id FROM people WHERE merged_into IS NULL")
    else {
        return Vec::new();
    };
    let all: Vec<(i64, String, Option<i64>)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
        .map(|rows| rows.filter_map(Result::ok).collect())
        .unwrap_or_default();
    let exact: Vec<_> = all.iter().filter(|p| p.1.to_lowercase() == wanted).cloned().collect();
    if !exact.is_empty() {
        return exact;
    }
    all.into_iter()
        .filter(|p| p.1.to_lowercase().split_whitespace().any(|w| w == wanted))
        .collect()
}

/// One attempt to reach someone, whatever happened to it.
#[allow(clippy::too_many_arguments)]
pub fn ledger_add(
    store: &dyn Store,
    person_id: i64,
    name: &str,
    address: &str,
    words: &str,
    added: &str,
    status: &str,
    error: &str,
    now: f64,
) -> Result<(), String> {
    open_db(store)?
        .execute(
            "INSERT INTO outbound(person_id, name, channel, address, words, added, status, error, ts) VALUES (?,?,'telegram',?,?,?,?,?,?)",
            rusqlite::params![person_id, name, address, words, added, status, error, now],
        )
        .map(|_| ())
        .map_err(|e| e.to_string())
}

/// The Telegram chat he can be sent to at, once that person has started the bot.
pub fn set_telegram(store: &dyn Store, person_id: i64, chat_id: i64) -> Result<bool, String> {
    let conn = open_db(store)?;
    let n = conn
        .execute(
            "UPDATE people SET tg_chat_id=? WHERE id=?",
            rusqlite::params![chat_id, person_id],
        )
        .map_err(|e| e.to_string())?;
    Ok(n > 0)
}
