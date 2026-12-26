//! What every front turn is given from memory: his standing rules, what he
//! asked to keep for good, the facts that match this message, and the newest
//! few. Newest alone is not enough: the fact a question needs is usually old.

use crate::evidence::MemoryRoute;
use std::collections::HashSet;
use stick_core::{MemoryRow, RecallOptions, Store};

const NEWEST: usize = 8;
const KEPT: usize = 40;
const RULES: usize = 20;

#[derive(Default)]
pub(crate) struct Recollection {
    pub text: String,
    /// The routes facts took into the prompt, for the trust state.
    pub seen: Vec<(MemoryRoute, String)>,
}

fn line(m: &MemoryRow) -> String {
    if m.status == "tentative" {
        format!("- {} [tentative]", m.text)
    } else {
        format!("- {}", m.text)
    }
}

fn section(out: &mut String, title: &str, lines: &[String]) {
    if !lines.is_empty() {
        out.push_str("\n\n");
        out.push_str(title);
        out.push('\n');
        out.push_str(&lines.join("\n"));
    }
}

/// Standing rules and pinned/standing facts for delegated and scheduled jobs,
/// so rules like "always quote prices in rupees" hold outside chat too.
pub(crate) fn rules_and_pinned(store: &dyn Store) -> String {
    let mut text = String::new();
    let rules: Vec<String> = store
        .constraints_list()
        .unwrap_or_default()
        .iter()
        .filter(|c| c.active)
        .take(RULES)
        .map(|c| format!("- {}", c.text))
        .collect();
    section(
        &mut text,
        "Standing rules from him (always follow them):",
        &rules,
    );
    let kept: Vec<String> = store
        .memory_all_live(2000)
        .unwrap_or_default()
        .iter()
        .filter(|m| m.pinned || m.standing)
        .take(KEPT)
        .map(line)
        .collect();
    section(&mut text, "Kept for good (he asked):", &kept);
    text.trim_start().to_string()
}

pub(crate) fn recollect(store: &dyn Store, message: &str, now: f64) -> Recollection {
    let mut out = Recollection::default();

    let rules = store.constraints_list();
    let rows = store.memory_all_live(2000);
    if rules.is_err() || rows.is_err() {
        // A broken store must not read as an empty memory.
        out.text.push_str(
            "\n\nHis saved memory could not be read this turn. If he asks about \
             something you cannot see, say you could not check just now, not \
             that he never told you.",
        );
    }
    let rules: Vec<String> = rules
        .unwrap_or_default()
        .iter()
        .filter(|c| c.active)
        .take(RULES)
        .map(|c| format!("- {}", c.text))
        .collect();
    section(
        &mut out.text,
        "Standing rules from him (always follow them):",
        &rules,
    );
    let rows = rows.unwrap_or_default();

    let mut shown: HashSet<i64> = HashSet::new();
    let kept: Vec<String> = rows
        .iter()
        .filter(|m| m.pinned || m.standing)
        .take(KEPT)
        .map(|m| {
            shown.insert(m.id);
            out.seen.push((MemoryRoute::SystemDump, m.status.clone()));
            line(m)
        })
        .collect();
    section(&mut out.text, "Kept for good (he asked):", &kept);

    let mut matching = Vec::new();
    let opts = RecallOptions::new(now);
    // The lines carry the date and origin notes; the rows say what they are.
    if let (Ok((lines, _)), Ok((found, _))) = (
        store.memory_recall(message, &opts),
        store.memory_recall_rows(message, &opts),
    ) {
        for (m, text) in found.iter().zip(lines) {
            if shown.insert(m.id) {
                out.seen.push((MemoryRoute::TurnContext, m.status.clone()));
                matching.push(format!("- {text}"));
            }
        }
    }
    section(&mut out.text, "Saved facts that match this message:", &matching);

    let newest: Vec<String> = rows
        .iter()
        .filter(|m| !shown.contains(&m.id))
        .take(NEWEST)
        .map(|m| {
            out.seen.push((MemoryRoute::SystemDump, m.status.clone()));
            line(m)
        })
        .collect();
    section(&mut out.text, "Newest saved facts:", &newest);

    if !out.text.is_empty() {
        out.text.push_str(
            "\n\nVerify live figures before stating them. The history_search \
             tool reaches older conversation.",
        );
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_core::MemoryWriteRequest;
    use stick_store::SqliteStore;

    #[test]
    fn an_old_fact_that_matches_the_message_is_in_the_prompt() {
        let dir = std::env::temp_dir().join(format!("stick-recollect-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let store = SqliteStore::open(&dir).unwrap();
        let now = 1_766_664_000.0;
        let add = |text: &str, days: f64| {
            let mut req = MemoryWriteRequest::owner_fact(text, now);
            req.ts = Some(now - days * 86_400.0);
            store.remember(&req).unwrap()
        };
        add("Meera is my dentist and the clinic is in Sector 12", 200.0);
        let pinned = add("my blood group is O positive", 300.0);
        for i in 0..20 {
            add(&format!("parcel {i} arrived"), 1.0);
        }
        let _ = pinned;
        let blood = store
            .memory_all_live(100)
            .unwrap()
            .into_iter()
            .find(|m| m.text.contains("blood"))
            .unwrap();
        store.memory_pin(blood.id, true).unwrap();
        store
            .constraint_add("never send mail without asking me", "owner", now)
            .unwrap();

        let got = recollect(&store, "who is my dentist", now);
        let _ = std::fs::remove_dir_all(&dir);
        assert!(got.text.contains("Sector 12"), "{}", got.text);
        assert!(got.text.contains("O positive"), "{}", got.text);
        assert!(got.text.contains("never send mail"), "{}", got.text);
    }
}
