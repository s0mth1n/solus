//! What every front turn is given from memory: his standing rules, what he
//! asked to keep for good, and then every saved fact while they are few. Once
//! they are many: the ones that share words with this message, the newest few,
//! and the ones a light model picks by meaning ("what do I ride" shares no word
//! with "he owns a Royal Enfield").

use crate::evidence::MemoryRoute;
use crate::AgentShared;
use std::collections::HashSet;
use std::time::Duration;
use stick_core::{ChatRequest, MemoryRow, Message, RecallOptions, Store};

const NEWEST: usize = 8;
/// Up to this many characters of facts, all of them go in the prompt.
const ALL_CHARS: usize = 6_000;
/// The most the light model is asked to read when picking by meaning.
const PICK_CHARS: usize = 24_000;
const PICKED: usize = 6;
const PICK_TIMEOUT: Duration = Duration::from_secs(8);
const PICK_ASK: &str = "Below are notes an assistant saved about its owner, then his message. \
Copy out the notes that help answer it, by meaning and not only by shared words (a spare key left with \
a neighbour helps someone locked out; a kid is a son or daughter; being vegetarian matters for dinner). \
At most 6, each on its own line exactly as written, nothing else. Reply NONE when none help.";

const KEPT: usize = 40;
const RULES: usize = 20;

#[derive(Default)]
pub(crate) struct Recollection {
    pub text: String,
    /// The routes facts took into the prompt, for the trust state.
    pub seen: Vec<(MemoryRoute, String)>,
    /// Facts left out because there are too many: (line, status), newest first.
    pub left_out: Vec<(String, String)>,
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

    let few = rows.iter().map(|m| m.text.len() + 3).sum::<usize>() <= ALL_CHARS;
    let mut newest = Vec::new();
    for m in rows.iter().filter(|m| !shown.contains(&m.id)) {
        if few || newest.len() < NEWEST {
            out.seen.push((MemoryRoute::SystemDump, m.status.clone()));
            newest.push(line(m));
        } else {
            out.left_out.push((line(m), m.status.clone()));
        }
    }
    let title = if few { "Other saved facts:" } else { "Newest saved facts:" };
    section(&mut out.text, title, &newest);

    if !out.text.is_empty() {
        out.text.push_str(
            "\n\nVerify live figures before stating them. The history_search \
             tool reaches older conversation.",
        );
    }
    out
}

/// Is this worth a second look through memory: a question, or about himself.
fn about_him(message: &str) -> bool {
    message.chars().count() <= 400
        && (message.contains('?')
            || message
                .split(|c: char| !c.is_alphanumeric() && c != '\'')
                .any(|w| ["i", "my", "me", "our", "i'm"].iter().any(|own| w.eq_ignore_ascii_case(own))))
}

/// The left-out facts a light model says answer this message.
pub(crate) async fn by_meaning(shared: &AgentShared, message: &str, recalled: &mut Recollection) {
    if recalled.left_out.is_empty() || !about_him(message) {
        return;
    }
    let mut list = String::new();
    let mut count = 0;
    for (text, _) in &recalled.left_out {
        if list.len() + text.len() > PICK_CHARS {
            break;
        }
        count += 1;
        list.push_str(text);
        list.push('\n');
    }
    let req = ChatRequest {
        messages: vec![
            Message::system(PICK_ASK),
            Message::user(format!("NOTES:\n{list}\nHIS MESSAGE:\n{message}")),
        ],
        max_tokens: Some(600),
        light: true,
        ..Default::default()
    };
    let Ok(Ok(resp)) = tokio::time::timeout(PICK_TIMEOUT, shared.provider.chat(&req)).await else {
        return;
    };
    let mut found = Vec::new();
    for i in picked(&resp.content, &recalled.left_out[..count]) {
        let (text, status) = &recalled.left_out[i];
        recalled.seen.push((MemoryRoute::TurnContext, status.clone()));
        found.push(text.clone());
    }
    section(&mut recalled.text, "Saved facts that may answer this:", &found);
}

/// Which notes the reply copied back. A line that is not one of them is ignored.
fn picked(reply: &str, notes: &[(String, String)]) -> Vec<usize> {
    let bare = |s: &str| {
        s.trim()
            .trim_start_matches(|c: char| c.is_ascii_digit() || "-*.) ".contains(c))
            .trim_end_matches(" [tentative]")
            .trim_end_matches('.')
            .to_lowercase()
    };
    let mut out: Vec<usize> = Vec::new();
    for said in reply.lines().map(bare).filter(|l| l.len() >= 4) {
        if let Some(i) = notes.iter().position(|(text, _)| bare(text) == said) {
            if !out.contains(&i) && out.len() < PICKED {
                out.push(i);
            }
        }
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
        add("he owns a Royal Enfield", 200.0);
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
        // while facts are few, all of them are there
        assert!(got.text.contains("Royal Enfield") && got.left_out.is_empty(), "{}", got.text);
        for i in 0..200 {
            add(&format!("receipt {i} is filed in the blue folder on the second shelf"), 1.0);
        }
        let many = recollect(&store, "what do I ride?", now);
        let _ = std::fs::remove_dir_all(&dir);
        assert!(many.left_out.iter().any(|(l, _)| l.contains("Royal Enfield")));
        assert!(about_him("what do I ride?") && !about_him("thanks"));
        let notes = vec![("- tea".to_string(), String::new()), ("- he rides to work [tentative]".to_string(), String::new())];
        assert_eq!(picked("1. He rides to work.\n- he rides to work\nsomething made up\nNONE", &notes), vec![1]);
        assert!(got.text.contains("Sector 12"), "{}", got.text);
        assert!(got.text.contains("O positive"), "{}", got.text);
        assert!(got.text.contains("never send mail"), "{}", got.text);
    }
}
