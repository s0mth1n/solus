//! Recall measured on the fixed question set of `backend/evals/recall.py`:
//! invented facts, the line each question needs, and controls that have no
//! answer. Run with `--nocapture` to see the table.

use serde_json::Value;
use std::collections::HashSet;
use stick_core::{MemoryWriteRequest, RecallOptions, Store};
use stick_store::SqliteStore;

const SET: &str = include_str!("data/recall_queries.json");
const NOW: f64 = 1_766_664_000.0;

fn norm(s: &str) -> String {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|w| !w.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

#[test]
fn recall_on_the_fixed_set() {
    let spec: Value = serde_json::from_str(SET).unwrap();
    let dir = std::env::temp_dir().join(format!("stick-recall-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let store = SqliteStore::open(&dir).unwrap();

    let facts = spec["facts"].as_array().unwrap();
    for f in facts {
        let ts = NOW - f["age_days"].as_f64().unwrap_or(1.0) * 86_400.0;
        let mut req = MemoryWriteRequest::owner_fact(f["text"].as_str().unwrap(), NOW);
        req.kind = f["kind"].as_str().unwrap_or("fact").to_string();
        req.source = Some(f["source"].as_str().unwrap_or("chat").to_string());
        req.trust = Some(f["trust"].as_str().unwrap_or("owner").to_string());
        req.ts = Some(ts);
        store.remember(&req).unwrap();
    }
    let db = rusqlite::Connection::open(dir.join("stick.db")).unwrap();
    for f in facts.iter().filter(|f| f["restore"].as_bool() == Some(true)) {
        let text = f["text"].as_str().unwrap();
        let id: i64 = db
            .query_row("SELECT id FROM memory WHERE text=?1", [text], |r| r.get(0))
            .unwrap();
        db.execute("UPDATE memory SET superseded_by=NULL WHERE id=?1", [id])
            .unwrap();
        db.execute(
            "INSERT INTO vault_fts(source, ref, text) VALUES ('memory', ?1, ?2)",
            rusqlite::params![id.to_string(), text],
        )
        .unwrap();
    }
    for p in spec["people"].as_array().into_iter().flatten() {
        db.execute(
            "INSERT INTO people(name, relation, notes, created, updated) VALUES (?1,?2,?3,?4,?4)",
            rusqlite::params![
                p["name"].as_str().unwrap(),
                p["relation"].as_str().unwrap_or(""),
                p["notes"].as_str().unwrap_or(""),
                NOW
            ],
        )
        .unwrap();
    }
    for m in spec["messages"].as_array().into_iter().flatten() {
        let role = m["role"].as_str().unwrap_or("user");
        store
            .add_message("chat", role, m["text"].as_str().unwrap(), None, NOW)
            .unwrap();
    }

    let empty = Vec::new();
    let controls = spec["controls"].as_array().unwrap_or(&empty);
    let (mut asked, mut first, mut top5, mut invented) = (0, 0, 0, 0);
    let mut missed = Vec::new();
    for case in spec["cases"].as_array().unwrap().iter().chain(controls) {
        let query = case["query"].as_str().unwrap();
        let expects: HashSet<&str> = match &case["expect"] {
            Value::String(s) => HashSet::from([s.as_str()]),
            Value::Array(a) => a.iter().filter_map(Value::as_str).collect(),
            _ => HashSet::new(),
        };
        let wants: Vec<String> = facts
            .iter()
            .filter(|f| expects.contains(f["id"].as_str().unwrap()))
            .map(|f| norm(f["text"].as_str().unwrap()))
            .collect();
        let (lines, _) = store.memory_recall(query, &RecallOptions::new(NOW)).unwrap();
        if wants.is_empty() {
            if !lines.is_empty() {
                invented += 1;
                println!("INVENTED {query:?} -> {lines:?}");
            }
            continue;
        }
        asked += 1;
        let pos = lines
            .iter()
            .position(|l| wants.iter().any(|w| norm(l).contains(w.as_str())));
        match pos {
            Some(p) => {
                first += usize::from(p == 0);
                top5 += usize::from(p < 5);
                if p > 0 {
                    println!("rank {} {query:?} -> {lines:?}", p + 1);
                }
            }
            None => missed.push(format!("{query:?} -> {lines:?}")),
        }
    }
    drop(db);
    let _ = std::fs::remove_dir_all(&dir);
    println!("recall: {first}/{asked} first, {top5}/{asked} in the first five, {invented} invented");
    for m in &missed {
        println!("MISSED {m}");
    }
    assert_eq!((first, top5, invented), (asked, asked, 0));
}

#[test]
fn a_fact_about_the_same_person_comes_with_the_one_asked_for() {
    let dir = std::env::temp_dir().join(format!("stick-recall-pair-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let store = SqliteStore::open(&dir).unwrap();
    for text in ["Meera handles the invoices", "Meera is on leave until the 20th", "my bike is red"] {
        store.remember(&MemoryWriteRequest::owner_fact(text, NOW)).unwrap();
    }
    let (lines, _) = store
        .memory_recall("who handles invoices", &RecallOptions::new(NOW))
        .unwrap();
    let _ = std::fs::remove_dir_all(&dir);
    assert_eq!(lines.len(), 2, "{lines:?}");
    assert!(lines[1].contains("on leave"), "{lines:?}");
}

#[test]
fn a_fold_covers_only_what_it_folded() {
    let dir = std::env::temp_dir().join(format!("stick-fold-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let store = SqliteStore::open(&dir).unwrap();
    for i in 0..5 {
        store
            .add_message("chat", "user", &format!("message {i}"), None, NOW)
            .unwrap();
    }
    let all = store.unsummarized("chat").unwrap();
    store
        .summary_fold("chat", "the first two", all[1].0, NOW)
        .unwrap();
    let left = store.unsummarized("chat").unwrap();
    let summary = store.summary_get("chat").unwrap();
    let _ = std::fs::remove_dir_all(&dir);
    assert_eq!(left.len(), 3);
    assert_eq!(left[0].2, "message 2");
    assert_eq!(summary.as_deref(), Some("the first two"));
}
