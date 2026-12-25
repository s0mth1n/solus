//! Nightly memory upkeep, step fold, and post-compaction recovery, ported
//! from `backend/stick/dream.py`.

use crate::open_db;
use regex::Regex;
use std::future::Future;
use stick_core::{Message, MemoryWriteRequest, Role, Store};

pub const KV_DAY: &str = "dream_last_day";
pub const KV_CURSOR: &str = "dream_cursor";
pub const MAX_ADD: usize = 5;
pub const MAX_DROP: usize = 5;
pub const MAX_RETIRE: usize = 5;
pub const MAX_PEOPLE: usize = 5;
pub const MAX_FACT: usize = 240;
pub const KINDS: [&str; 5] = ["fact", "preference", "project", "note", "lesson"];

pub const SYSTEM: &str = "You tidy an assistant's long-term memory overnight. Given recent daily notes, tentative and confirmed memories and the owner's recent messages, reply with ONLY a JSON object: {\"add\": [{\"kind\": \"fact|preference|project|lesson\", \"text\": \"...\"}], \"drop\": [{\"id\": ..., \"src\": ..., \"quote\": \"...\"}], \"retire\": [{\"id\": ..., \"src\": ..., \"quote\": \"...\"}], \"people\": [{\"name\": \"...\", \"relation\": \"...\", \"notes\": \"...\"}]}. EVIDENCE RULE: every add, drop and retire must carry src (a message id from the Recent owner messages list) and quote (that message's exact words supporting it); entries without both are discarded. drop is for tentative memories that are wrong, stale or duplicates; retire is for a CONFIRMED memory a newer message contradicts - nothing is ever deleted. Add only durable things the owner said or clearly showed. At most 5 adds, 5 drops, 5 people. Nothing to change: {\"add\": [], \"drop\": [], \"retire\": [], \"people\": []}.";

fn normalize(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn cut(s: &str, n: usize) -> String {
    normalize(s).chars().take(n).collect()
}

fn evidence(entry: &serde_json::Value) -> Option<serde_json::Value> {
    let obj = entry.as_object()?;
    let src = obj.get("src")?.as_i64().or_else(|| {
        obj.get("src")?
            .as_str()
            .and_then(|s| s.trim().parse::<i64>().ok())
    })?;
    if src < 1 {
        return None;
    }
    let quote = cut(obj.get("quote").and_then(|v| v.as_str()).unwrap_or(""), MAX_FACT);
    if quote.chars().count() < 4 {
        return None;
    }
    let mut out = serde_json::Map::new();
    out.insert("src".into(), serde_json::json!(src));
    out.insert("quote".into(), serde_json::json!(quote));
    if let Some(id) = obj.get("id").and_then(|v| v.as_i64().or_else(|| v.as_str().and_then(|s| s.parse().ok()))) {
        out.insert("id".into(), serde_json::json!(id));
    }
    Some(serde_json::Value::Object(out))
}

/// Tolerant JSON read; ops without evidence never even parse.
pub fn parse_proposal(text: &str) -> serde_json::Value {
    let empty = serde_json::json!({"add": [], "drop": [], "retire": [], "people": []});
    let re = Regex::new(r"(?s)\{.*\}").unwrap();
    let Some(m) = re.find(text) else {
        return empty;
    };
    let Ok(obj) = serde_json::from_str::<serde_json::Value>(m.as_str()) else {
        return empty;
    };
    let Some(map) = obj.as_object() else {
        return empty;
    };
    let lst = |k: &str| -> Vec<serde_json::Value> {
        map.get(k)
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default()
    };
    let mut adds = Vec::new();
    for a in lst("add").into_iter().take(MAX_ADD * 4) {
        let Some(o) = a.as_object() else { continue };
        let kind_raw = o.get("kind").and_then(|v| v.as_str()).unwrap_or("fact").to_lowercase();
        let kind = if KINDS.contains(&kind_raw.as_str()) { kind_raw } else { "fact".to_string() };
        let t = cut(o.get("text").and_then(|v| v.as_str()).unwrap_or(""), MAX_FACT);
        if t.chars().count() < 8 {
            continue;
        }
        let Some(mut ev) = evidence(&a) else { continue };
        ev["kind"] = serde_json::json!(kind);
        ev["text"] = serde_json::json!(t);
        adds.push(ev);
    }
    adds.truncate(MAX_ADD);
    let with_id = |list: Vec<serde_json::Value>| -> Vec<serde_json::Value> {
        list.into_iter()
            .filter_map(|x| evidence(&x))
            .filter(|x| x.get("id").and_then(|v| v.as_i64()).is_some())
            .collect()
    };
    let drops: Vec<_> = with_id(lst("drop")).into_iter().take(MAX_DROP).collect();
    let retires: Vec<_> = with_id(lst("retire")).into_iter().take(MAX_RETIRE).collect();
    let mut people = Vec::new();
    for p in lst("people").into_iter().take(MAX_PEOPLE * 4) {
        let Some(o) = p.as_object() else { continue };
        let name = cut(o.get("name").and_then(|v| v.as_str()).unwrap_or(""), 80);
        if name.chars().count() < 2 {
            continue;
        }
        people.push(serde_json::json!({
            "name": name,
            "relation": cut(o.get("relation").and_then(|v| v.as_str()).unwrap_or(""), 120),
            "notes": cut(o.get("notes").and_then(|v| v.as_str()).unwrap_or(""), 300),
        }));
    }
    people.truncate(MAX_PEOPLE);
    serde_json::json!({"add": adds, "drop": drops, "retire": retires, "people": people})
}


/// True when message `src` is an owner message and its text contains `quote`.
fn quote_ok(store: &dyn Store, src: i64, quote: &str) -> bool {
    let Ok(conn) = open_db(store) else { return false };
    let row: Option<(String, String)> = conn
        .query_row(
            "SELECT role, content FROM messages WHERE id=?",
            rusqlite::params![src],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .ok();
    let Some((role, content)) = row else { return false };
    if role != "user" {
        return false;
    }
    let q = normalize(quote).to_lowercase();
    let c = normalize(&content).to_lowercase();
    !q.is_empty() && c.contains(&q)
}

/// Evidence-gated upkeep. Nothing is ever deleted; pinned rows untouched.
pub fn apply_proposal(store: &dyn Store, prop: &serde_json::Value, now: f64) -> serde_json::Value {
    let mut added = 0;
    let mut dropped = 0;
    let mut retired = 0;
    let mut people = 0;
    let mut lost: Vec<serde_json::Value> = Vec::new();
    let list = |k: &str| prop[k].as_array().cloned().unwrap_or_default();
    for a in list("add").into_iter().take(MAX_ADD) {
        let src = a["src"].as_i64().unwrap_or(0);
        let quote = a["quote"].as_str().unwrap_or("");
        if !quote_ok(store, src, quote) {
            lost.push(serde_json::json!({"op":"add","text": a["text"], "why":"its quote is not in the message it names"}));
            continue;
        }
        let kind = a["kind"].as_str().unwrap_or("fact");
        let text = a["text"].as_str().unwrap_or("");
        if text.trim().is_empty() || crate::looks_secret(text) {
            lost.push(serde_json::json!({"op":"add","text":text,"why":"empty or secret"}));
            continue;
        }
        let req = MemoryWriteRequest {
            kind: kind.to_string(),
            text: text.to_string(),
            status: "tentative".to_string(),
            source: Some("dream".to_string()),
            trust: Some("agent".to_string()),
            source_message_id: Some(src),
            ts: Some(now),
            chat_id: None,
            words: None,
            now,
        };
        if store.remember(&req).is_ok() {
            added += 1;
        }
    }
    for d in list("drop").into_iter().take(MAX_DROP) {
        let id = d["id"].as_i64().unwrap_or(0);
        let src = d["src"].as_i64().unwrap_or(0);
        let quote = d["quote"].as_str().unwrap_or("");
        if !quote_ok(store, src, quote) {
            lost.push(serde_json::json!({"op":"drop","id":id,"why":"its quote is not in the message it names"}));
            continue;
        }
        let can = matches!(store.memory_get(id), Ok(Some(row)) if row.status == "tentative" && !row.pinned && row.superseded_by.is_none());
        if can && store.memory_supersede(id, 0, now).unwrap_or(false) {
            dropped += 1;
        } else {
            lost.push(serde_json::json!({"op":"drop","id":id,"why":"row is not a tentative row this pass can drop"}));
        }
    }
    for r in list("retire").into_iter().take(MAX_RETIRE) {
        let id = r["id"].as_i64().unwrap_or(0);
        let src = r["src"].as_i64().unwrap_or(0);
        let quote = r["quote"].as_str().unwrap_or("");
        if !quote_ok(store, src, quote) {
            lost.push(serde_json::json!({"op":"retire","id":id,"why":"its quote is not in the message it names"}));
            continue;
        }
        let can = matches!(store.memory_get(id), Ok(Some(row)) if row.status == "confirmed" && !row.pinned && row.superseded_by.is_none());
        if can && store.memory_supersede(id, 0, now).unwrap_or(false) {
            retired += 1;
        } else {
            lost.push(serde_json::json!({"op":"retire","id":id,"why":"row is not a confirmed row this pass can retire"}));
        }
    }
    for p in list("people").into_iter().take(MAX_PEOPLE) {
        let name = p["name"].as_str().unwrap_or("");
        if name.trim().is_empty() {
            continue;
        }
        if let Ok(pid) = crate::people::ensure(store, name, Some(p["relation"].as_str().unwrap_or("")), now) {
            let notes = p["notes"].as_str().unwrap_or("");
            if !notes.is_empty() && !crate::people::facts(store, pid).iter().any(|f| f["text"].as_str() == Some(notes)) {
                let _ = crate::people::add_fact(store, pid, notes, "about", None, now);
            }
            people += 1;
        }
    }
    serde_json::json!({
        "added": added, "dropped": dropped, "retired": retired, "people": people,
        "lost": lost.len(), "lost_ops": lost,
    })
}

fn recent_owner_messages(store: &dyn Store, limit: usize) -> Vec<(i64, String)> {
    let Ok(conn) = open_db(store) else { return Vec::new() };
    let Ok(mut stmt) = conn.prepare(
        "SELECT id, content FROM messages WHERE role='user' ORDER BY id DESC LIMIT ?",
    ) else {
        return Vec::new();
    };
    let mut rows: Vec<(i64, String)> = stmt
        .query_map(rusqlite::params![limit as i64], |r| Ok((r.get(0)?, r.get(1)?)))
        .map(|r| r.filter_map(Result::ok).collect())
        .unwrap_or_default();
    rows.reverse();
    rows
}

/// Once-a-day light pass. `chat(system, user) -> Result<(reply, tokens), err>`.
pub async fn dream<F, Fut>(store: &dyn Store, day: &str, now: f64, chat: F) -> serde_json::Value
where
    F: Fn(String, String) -> Fut,
    Fut: Future<Output = Result<(String, Option<u64>), String>>,
{
    if let Ok(Some(last)) = store.kv_get(KV_DAY) {
        if last == day {
            return serde_json::json!({"ran": false, "why": "already_dreamed"});
        }
    }
    let rows = recent_owner_messages(store, 40);
    if rows.is_empty() {
        return serde_json::json!({"ran": false, "why": "nothing_to_dream"});
    }
    let body = format!(
        "Recent owner messages:\n{}",
        rows.iter()
            .map(|(id, c)| format!("[{id}] {}", c.chars().take(300).collect::<String>()))
            .collect::<Vec<_>>()
            .join("\n")
    );
    let reply = match chat(SYSTEM.to_string(), body).await {
        Ok((r, _)) => r,
        Err(e) => return serde_json::json!({"ran": false, "why": "error", "error": e}),
    };
    let res = apply_proposal(store, &parse_proposal(&reply), now);
    let _ = store.kv_set(KV_DAY, day);
    let mut out = res;
    out["ran"] = serde_json::json!(true);
    out
}

pub const CON_SYSTEM: &str = "You review an owner's own messages for durable facts the per-turn extractor missed. Reply with ONLY a JSON object: {\"add\": [{\"kind\": \"fact|preference|project|lesson\", \"text\": \"...\", \"src\": <message id>, \"quote\": \"exact words\"}], \"drop\": [], \"retire\": [], \"people\": []}. Every add must carry src and quote from the messages given; entries without both are discarded. Only durable things the owner said. At most 5 adds. Nothing to change: {\"add\": [], \"drop\": [], \"retire\": [], \"people\": []}.";
pub const KV_CON_CURSOR: &str = "consolidate_cursor";

/// Batch sweep over owner messages newer than the cursor.
pub async fn consolidate<F, Fut>(store: &dyn Store, now: f64, limit: usize, chat: F) -> serde_json::Value
where
    F: Fn(String, String) -> Fut,
    Fut: Future<Output = Result<(String, Option<u64>), String>>,
{
    let cursor: i64 = store
        .kv_get(KV_CON_CURSOR)
        .ok()
        .flatten()
        .and_then(|s| s.parse().ok())
        .unwrap_or(0);
    let rows: Vec<(i64, String)> = {
        let Ok(conn) = open_db(store) else {
            return serde_json::json!({"ran": false, "why": "error"});
        };
        let Ok(mut stmt) = conn.prepare(
            "SELECT id, content FROM messages WHERE id > ? AND role='user' ORDER BY id LIMIT ?",
        ) else {
            return serde_json::json!({"ran": false, "why": "error"});
        };
        stmt.query_map(rusqlite::params![cursor, limit as i64], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })
        .map(|r| r.filter_map(Result::ok).collect())
        .unwrap_or_default()
    };
    if rows.is_empty() {
        return serde_json::json!({"ran": false, "why": "nothing_to_consolidate"});
    }
    let body = format!(
        "Owner messages:\n{}",
        rows.iter()
            .map(|(id, c)| format!("[{id}] {}", c.chars().take(300).collect::<String>()))
            .collect::<Vec<_>>()
            .join("\n")
    );
    let reply = match chat(CON_SYSTEM.to_string(), body).await {
        Ok((r, _)) => r,
        Err(_) => return serde_json::json!({"ran": false, "why": "error"}),
    };
    let res = apply_proposal(store, &parse_proposal(&reply), now);
    let last_id = rows.last().map(|r| r.0).unwrap_or(cursor);
    let _ = store.kv_set(KV_CON_CURSOR, &last_id.to_string());
    let mut out = res;
    out["ran"] = serde_json::json!(true);
    out["seen"] = serde_json::json!(rows.len());
    out
}

/// Fold old tool results into short stubs; roles, ids and order untouched.
pub fn fold_steps(messages: &[Message], keep_recent: usize, stub_chars: usize) -> Vec<Message> {
    let tool_idx: Vec<usize> = messages
        .iter()
        .enumerate()
        .filter(|(_, m)| m.role == Role::Tool)
        .map(|(i, _)| i)
        .collect();
    let cut_at = if keep_recent > 0 && tool_idx.len() > keep_recent {
        tool_idx.len() - keep_recent
    } else if keep_recent > 0 {
        0
    } else {
        tool_idx.len()
    };
    let old: std::collections::HashSet<usize> = tool_idx[..cut_at].iter().copied().collect();
    messages
        .iter()
        .enumerate()
        .map(|(i, m)| {
            if old.contains(&i) && m.content.chars().count() > stub_chars && !m.content.starts_with("[folded]") {
                let mut m2 = m.clone();
                let head: String = m.content.chars().take(stub_chars).collect();
                m2.content = format!(
                    "[folded] {} ... ({} chars)",
                    head.trim_end(),
                    m.content.chars().count()
                );
                m2
            } else {
                m.clone()
            }
        })
        .collect()
}

fn fmt_local(ts: f64, tz: &str) -> String {
    stick_core::tz::fmt_in(tz, ts, "%a %H:%M").unwrap_or_else(|_| "soon".to_string())
}

/// System note for right after compaction: what is still in flight.
pub fn recovery_note(store: &dyn Store, now: f64, tz: &str) -> String {
    let mut parts = Vec::new();
    if let Ok(tasks) = store.recent_tasks(10) {
        for t in tasks.iter().filter(|t| t.status == "running").take(5) {
            let mins = ((now - t.created) / 60.0).max(0.0) as i64;
            parts.push(format!("- running task: {} ({mins}m so far)", t.title));
        }
    }
    if let Ok(rem) = store.reminders_upcoming(3) {
        for r in rem {
            parts.push(format!("- reminder {}: {}", fmt_local(r.due, tz), r.text));
        }
    }
    if let Ok(cs) = store.commitments_list("open") {
        for c in cs.into_iter().take(5) {
            let due = c
                .due
                .filter(|d| *d > 0.0)
                .map(|d| format!(" (due {})", fmt_local(d, tz)))
                .unwrap_or_default();
            parts.push(format!("- promised: {}{due}", c.text));
        }
    }
    if let Ok(conn) = open_db(store) {
        if let Ok(mut stmt) = conn.prepare("SELECT text FROM daily_notes ORDER BY id DESC LIMIT 4") {
            if let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) {
                let mut notes: Vec<String> = rows.filter_map(Result::ok).collect();
                notes.reverse();
                for n in notes {
                    parts.push(format!("- note {n}"));
                }
            }
        }
    }
    if parts.is_empty() {
        return String::new();
    }
    format!(
        "Context was just compacted. Still in flight:\n{}\nContinue from here; do not restart finished work.",
        parts.join("\n")
    )
}

/// Tolerant JSON list of probe questions, one per fact.
pub fn parse_probe(text: &str, n: usize) -> Vec<String> {
    let re = Regex::new(r"(?s)\[.*\]").unwrap();
    let Some(m) = re.find(text) else { return Vec::new() };
    let Ok(serde_json::Value::Array(arr)) = serde_json::from_str::<serde_json::Value>(m.as_str()) else {
        return Vec::new();
    };
    arr.into_iter()
        .take(n)
        .map(|x| match x {
            serde_json::Value::String(s) => normalize(&s).chars().take(200).collect(),
            _ => String::new(),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dream_parse_and_apply_evidence_gate_and_fold_and_recovery() {
        let p = parse_proposal(
            "noise {\"add\":[{\"kind\":\"preference\",\"text\":\"prefers morning flights to Goa\",\"src\":1,\"quote\":\"I prefer morning flights\"}],\"drop\":[{\"id\":2,\"src\":1,\"quote\":\"i prefer morning\"},{\"id\":3,\"src\":1,\"quote\":\"x\"}],\"retire\":[],\"people\":[{\"name\":\"Asha\",\"relation\":\"friend\"}]}",
        );
        assert_eq!(p["add"].as_array().unwrap().len(), 1);
        assert_eq!(p["drop"].as_array().unwrap().len(), 1);
        assert_eq!(p["people"].as_array().unwrap().len(), 1);
        assert_eq!(parse_probe("x [\"how does he like to fly?\"]", 2).len(), 1);
        let empty = parse_proposal("not json");
        assert!(empty["add"].as_array().unwrap().is_empty());

        let dir = std::env::temp_dir().join(format!("stick-knowledge-dream-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let s = stick_store::SqliteStore::open(&dir).unwrap();
        let mid = s.add_message("chat", "user", "I prefer morning flights to Goa", None, 10.0).unwrap().unwrap();
        let fake = parse_proposal(&format!(
            "{{\"add\":[{{\"kind\":\"fact\",\"text\":\"prefers morning flights to Goa\",\"src\":{mid},\"quote\":\"prefer morning flights to goa\"}},{{\"kind\":\"fact\",\"text\":\"owns a yacht in Monaco now\",\"src\":{mid},\"quote\":\"owns a yacht\"}}],\"drop\":[],\"retire\":[],\"people\":[]}}"
        ));
        let res = apply_proposal(&s, &fake, 20.0);
        assert_eq!(res["added"].as_i64(), Some(1));
        assert_eq!(res["lost"].as_i64(), Some(1));
        // fold_steps
        let msgs = vec![
            Message::user("hi"),
            Message {
                role: Role::Tool,
                content: "x".repeat(500),
                tool_call_id: Some("c1".into()),
                tool_calls: vec![],
                images: vec![],
            },
            Message {
                role: Role::Tool,
                content: "recent".into(),
                tool_call_id: Some("c2".into()),
                tool_calls: vec![],
                images: vec![],
            },
        ];
        let folded = fold_steps(&msgs, 1, 160);
        assert!(folded[1].content.starts_with("[folded]"));
        assert_eq!(folded[2].content, "recent");
        assert_eq!(folded[1].tool_call_id.as_deref(), Some("c1"));
        // recovery note empty with nothing in flight, then shows running-ish data
        assert_eq!(recovery_note(&s, 20.0, "UTC"), "");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
