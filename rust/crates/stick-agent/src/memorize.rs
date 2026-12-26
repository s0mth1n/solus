//! Facts saved from what he says, without being asked: which messages are
//! read, the extractor call, a queue for when no model answers, and retiring
//! the older fact a new one replaces.

use crate::{evidence, AgentShared};
use stick_core::{ChatRequest, MemoryWriteOutcome, Message, RecallOptions, Store};

const PENDING: &str = "auto_remember_pending";
const PENDING_MAX: usize = 20;

const EXTRACT: &str = "From this one message, extract durable facts or preferences about the \
speaker (call them 'the owner') worth remembering long term (where they live, what they use, what they like or dislike, \
projects, people), and any dated plan or deadline with its time, date and codes kept verbatim (a \
flight, an expiry, an appointment). Reply with up to 3 lines, each 'kind: fact' where kind is \
fact, preference or project. Write each so it still means the same read \
alone months later: use the person's name, never he, she, they or a role like 'my manager' when the \
message names them ('Devika hates calls before 11am', not 'manager hates calls before 11am'). A choice he has made is one line 'decision: <what he decided> | \
about <one or two words> | because <his reason, only if he gave one>'. Never begin a fact with \
remember, note, save or keep, and never put two separate facts in one line. If nothing is \
durable, reply with the single word NOTHING.";

/// Whether he states something and takes it back in the same message (#85):
/// `"my bike service is due on 3 Jan, forget that"`. Position is the test:
/// `"forget it, my flight is at 6pm"` and `"don't forget that"` return `false`.
pub(crate) fn forget_withdraws(text: &str) -> bool {
    static DEICTIC: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static NOT_BEFORE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let deictic = DEICTIC.get_or_init(|| {
        regex::Regex::new(
            r"(?i)\b(?:forget|drop|delete|erase|scratch)\s+(?:about\s+)?(?:that|it|this|all of (?:that|it))(?:\s+please)?\s*[.!]*\s*$",
        )
        .unwrap()
    });
    let not_before = NOT_BEFORE.get_or_init(|| {
        regex::Regex::new(
            r"(?i)\b(?:don'?t|do not|never|not|can'?t|cannot|won'?t|(?:hard|difficult|impossible|easy) to)\s+(?:ever\s+)?$",
        )
        .unwrap()
    });
    let Some(m) = deictic.find(text) else {
        return false;
    };
    let before = &text[..m.start()];
    // "I always forget it" says why he wants it kept; it takes nothing back.
    static HIS_OWN: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let his_own = HIS_OWN.get_or_init(|| {
        regex::Regex::new(
            r"(?i)\b(?:i|we)(?:'ll|'d|'m)?\s+(?:(?:always|usually|often|sometimes|will|might|may|would|could|can|tend to|keep|just|totally|completely|did)\s+){0,2}$",
        )
        .unwrap()
    });
    if not_before.is_match(before) || his_own.is_match(before) {
        return false;
    }
    !before
        .trim_matches(|c: char| matches!(c, ' ' | '\t' | ',' | '.' | ';' | ':' | '-'))
        .is_empty()
}

/// A message that orders something done to memory or to a reminder is not a
/// fact about him: filing "cancel the reminder to call X" as one would later
/// read back as a live reminder, and "forget X" would write X again.
pub(crate) fn is_operation(text: &str) -> bool {
    if forget_withdraws(text) {
        return true;
    }
    // A leading deictic topic-change ("forget it, my flight is at 6pm") keeps
    // checking only what follows it (#85).
    static TOPIC_CHANGE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let tc = TOPIC_CHANGE.get_or_init(|| {
        regex::Regex::new(
            r"(?i)^\s*(?:(?:ok(?:ay)?|hey|well)[, ]+)?(?:forget|drop|erase|scratch)\s+(?:about\s+)?(?:it|that|this)\s*[,;:\u{2014}-]\s*",
        )
        .unwrap()
    });
    if let Some(m) = tc.find(text) {
        let rest = text[m.end()..].trim();
        if !rest.is_empty() {
            return is_operation(rest);
        }
    }
    let low = text.trim().to_lowercase();
    let mut words = low
        .split(|c: char| !c.is_alphanumeric() && c != '\'')
        .filter(|w| !w.is_empty())
        .skip_while(|w| {
            matches!(
                *w,
                "please" | "hey" | "ok" | "okay" | "and" | "also" | "now" | "can" | "could"
                    | "would" | "you"
            )
        });
    matches!(
        words.next(),
        Some("forget" | "delete" | "erase" | "drop" | "cancel" | "remind" | "stop" | "pause")
    ) || low.contains("remind me")
}

fn pending(store: &dyn Store) -> Vec<(String, Option<i64>)> {
    store
        .kv_get(PENDING)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn set_pending(store: &dyn Store, mut queue: Vec<(String, Option<i64>)>) {
    let over = queue.len().saturating_sub(PENDING_MAX);
    queue.drain(..over);
    if let Ok(s) = serde_json::to_string(&queue) {
        let _ = store.kv_set(PENDING, &s);
    }
}

pub(crate) async fn memorize(shared: &AgentShared, owner_text: &str, msg_id: Option<i64>) {
    // a password he mentions is never kept, queued or sent on by itself
    if evidence::is_question_or_tag(owner_text) || is_operation(owner_text) || crate::tools_approval::looks_secret(owner_text) {
        return;
    }
    let mut queue = pending(shared.store.as_ref());
    let waiting = queue.len();
    queue.push((owner_text.to_string(), msg_id));
    // Oldest first; the first failure keeps the rest for the next message.
    let mut done = 0;
    for (text, id) in &queue {
        if !extract(shared, text, *id).await {
            break;
        }
        done += 1;
    }
    if waiting > 0 || done < queue.len() {
        queue.drain(..done);
        set_pending(shared.store.as_ref(), queue);
    }
}

/// False when no model answered, so the message is worth another try.
async fn extract(shared: &AgentShared, text: &str, msg_id: Option<i64>) -> bool {
    let said: String = text.chars().take(1500).collect();
    let mut ask = EXTRACT.to_string();
    let saved: Vec<String> = msg_id
        .and_then(|id| Some((id, shared.store.memory_all_raw(40).ok()?)))
        // only what is already confirmed: a tentative note must not stop his
        // own words being kept, and retiring what they replace
        .map(|(id, rows)| {
            rows.into_iter()
                .filter(|r| r.source_message_id == Some(id) && r.status == "confirmed")
                .map(|r| format!("- {}", r.text))
                .collect()
        })
        .unwrap_or_default();
    if !saved.is_empty() {
        ask.push_str("\nAlready saved from this message; add nothing these already say:\n");
        ask.push_str(&saved.join("\n"));
    }
    let req = ChatRequest {
        messages: vec![Message::system(ask), Message::user(said)],
        light: true,
        ..Default::default()
    };
    let Ok(resp) = shared.provider.chat(&req).await else {
        return false;
    };
    for (id, fact) in crate::auto_remember_apply_inner(shared, text, msg_id, &resp.content) {
        retire_replaced(shared, id, &fact).await;
    }
    true
}

/// Which of the numbered facts the model says the new one replaces.
fn chosen(reply: &str, count: usize) -> Vec<usize> {
    if reply.to_ascii_uppercase().contains("NONE") {
        return Vec::new();
    }
    reply
        .split(|c: char| !c.is_ascii_digit())
        .filter_map(|n| n.parse::<usize>().ok())
        .filter(|n| (1..=count).contains(n))
        .map(|n| n - 1)
        .collect()
}

/// The old row is marked as replaced, never deleted.
async fn retire_replaced(shared: &AgentShared, new_id: i64, fact: &str) {
    let now = shared.clock.now_unix();
    let mut opts = RecallOptions::new(now);
    opts.limit = 8;
    // every near-match has to be on the list, not one line standing for several
    opts.merge = false;
    let Ok((rows, _)) = shared.store.memory_recall_rows(fact, &opts) else {
        return;
    };
    let old: Vec<_> = rows
        .into_iter()
        .filter(|m| m.id != new_id && !m.pinned && !m.standing)
        .take(5)
        .collect();
    if old.is_empty() {
        return;
    }
    let listing: Vec<String> = old
        .iter()
        .enumerate()
        .map(|(i, m)| format!("{}. {}", i + 1, m.text))
        .collect();
    let req = ChatRequest {
        messages: vec![Message::user(format!(
            "A new fact was just remembered. Which of the older facts does it make untrue - the same \
             thing, now with a different value? A fact that is still true stays: when a role passes to \
             someone else, the old holder of it is untrue, while their habits and likes stay true. \
             Answer with only the numbers it makes untrue, or NONE.\n\n\
             New fact: {fact}\n\nRemembered facts:\n{}",
            listing.join("\n")
        ))],
        light: true,
        ..Default::default()
    };
    let Ok(resp) = shared.provider.chat(&req).await else {
        return;
    };
    for i in chosen(&resp.content, old.len()) {
        let _ = shared.store.memory_supersede(old[i].id, new_id, now);
    }
}

/// Whether a write made a row that did not exist before.
pub(crate) fn new_row(outcome: &MemoryWriteOutcome) -> Option<i64> {
    match outcome {
        MemoryWriteOutcome::Stored(id) => Some(*id),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_password_said_in_passing_is_never_kept() {
        assert!(crate::tools_approval::looks_secret("my home wifi password is sunflower-42-tree"));
        assert!(!crate::tools_approval::looks_secret("my sister Priya lives in Bengaluru"));
    }

    #[test]
    fn orders_are_not_facts() {
        for t in [
            "forget the electrician",
            "can you cancel the reminder to call X",
            "please remind me at 7",
            "my bike service is due on 3 Jan, forget that",
            "my bike service is due on 3 Jan, drop all of that please!",
        ] {
            assert!(is_operation(t), "{t}");
        }
        for t in [
            "I moved to Pune",
            "my dentist is Meera",
            "remember my size is M",
            "forget it, my flight is at 6pm",
            "scratch that, make it 7",
            "my bike service is due on 3 Jan, don't forget that",
            "it's hard to forget that",
            "my blood group is O+, I always forget it",
            "the locker code is 4411, before I forget it",
            "my size is M in case I forget that",
        ] {
            assert!(!is_operation(t), "{t}");
        }
    }

    #[test]
    fn only_listed_numbers_are_replaced() {
        assert_eq!(chosen("1, 3", 3), vec![0, 2]);
        assert_eq!(chosen("NONE", 3), Vec::<usize>::new());
        assert_eq!(chosen("9", 3), Vec::<usize>::new());
    }
}
