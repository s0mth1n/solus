//! A second look at the turn that just closed (`backend/stick/turnreview.py`):
//! did it show a preference, a correction or a lesson worth keeping?
//!
//! The model must give back the words of his that the proposal rests on, and
//! code checks he really wrote them. What is kept is tentative.

use std::sync::Arc;
use std::time::Duration;

use stick_core::{ChatRequest, MemoryWriteRequest, Message};

use crate::AgentShared;

const LAST_TS: &str = "turnreview_last_ts";
const MIN_INTERVAL_S: f64 = 300.0;
const TIMEOUT: Duration = Duration::from_secs(20);

const ASK: &str = "You look at one exchange between an owner and his assistant, after the fact, \
and decide whether it taught one thing worth keeping long term: a preference he showed, a correction \
to how the assistant behaved, or a lesson for next time.\n\
Reply with the single word NOTHING when the exchange taught nothing (small talk, a question answered, a task done).\n\
Otherwise reply with two lines and nothing else:\n\
preference: <one short line, third person, what he wants>\n\
quote: <the words from HIS message the proposal rests on>\n\
or 'lesson:' instead of 'preference:'. Facts about him or others are saved elsewhere: never restate one. The quote must be copied from his message, not \
paraphrased. Never propose a password, key, address or anything secret-shaped.";

/// `(kind, text)` when the model's two lines name a proposal he really said.
fn grounded(out: &str, said: &str) -> Option<(&'static str, String)> {
    let fold = |s: &str| s.to_lowercase().split_whitespace().collect::<Vec<_>>().join(" ");
    let (mut found, mut quote) = (None, String::new());
    for line in out.lines() {
        let line = line.trim().trim_matches('*').trim();
        let Some((label, rest)) = line.split_once(':') else { continue };
        let rest = rest.trim();
        match label.trim().to_ascii_lowercase().as_str() {
            "quote" if quote.is_empty() => quote = rest.trim_matches('"').to_string(),
            label if found.is_none() && !rest.is_empty() => {
                found = ["preference", "lesson"].into_iter().find(|k| *k == label).map(|k| (k, rest.to_string()));
            }
            _ => {}
        }
    }
    let (kind, text) = found?;
    let real = quote.split_whitespace().count() >= 2 && fold(said).contains(&fold(&quote));
    let safe = !stick_knowledge::looks_secret(&text) && !stick_knowledge::looks_secret(&quote);
    (real && safe && text.chars().count() <= 240).then_some((kind, text))
}

/// Do two lines share most of their words?
fn says_the_same(a: &str, b: &str) -> bool {
    let words = |s: &str| {
        s.to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| w.len() > 2)
            .map(str::to_string)
            .collect::<std::collections::BTreeSet<_>>()
    };
    let (a, b) = (words(a), words(b));
    let shared = a.intersection(&b).count();
    shared * 3 >= a.len().min(b.len()) * 2 && shared >= 2
}

/// Review in the background, at most once in five minutes.
pub(crate) fn spawn(shared: &Arc<AgentShared>, said: &str, reply: &str, msg_id: Option<i64>) {
    if said.split_whitespace().count() < 3 {
        return;
    }
    let now = shared.clock.now_unix();
    let last = shared.store.kv_get(LAST_TS).ok().flatten().and_then(|v| v.parse::<f64>().ok());
    if last.is_some_and(|t| now - t < MIN_INTERVAL_S) {
        return;
    }
    // Set before the call, so a slow review is never stacked on.
    let _ = shared.store.kv_set(LAST_TS, &now.to_string());
    let shared = Arc::clone(shared);
    let (said, reply) = (said.to_string(), reply.to_string());
    tokio::spawn(async move {
        review(&shared, &said, &reply, msg_id).await;
    });
}

pub(crate) async fn review(shared: &AgentShared, said: &str, reply: &str, msg_id: Option<i64>) {
    let clip = |s: &str, n: usize| s.chars().take(n).collect::<String>();
    let req = ChatRequest {
        messages: vec![
            Message::system(ASK),
            Message::user(format!("HIS MESSAGE:\n{}\n\nTHE ASSISTANT'S REPLY:\n{}", clip(said, 1200), clip(reply, 800))),
        ],
        max_tokens: Some(120),
        light: true,
        background: true,
        ..Default::default()
    };
    let Ok(Ok(resp)) = tokio::time::timeout(TIMEOUT, shared.provider.chat(&req)).await else {
        return;
    };
    let Some((kind, text)) = grounded(&resp.content, said) else {
        return;
    };
    // another wording of something already saved adds nothing
    if shared.store.memory_all_live(200).unwrap_or_default().iter().any(|m| says_the_same(&m.text, &text)) {
        return;
    }
    let now = shared.clock.now_unix();
    let mut write = MemoryWriteRequest::owner_fact(stick_safety::redact::redact(&text), now);
    write.kind = kind.to_string();
    write.status = "tentative".to_string();
    write.source = Some("review".to_string());
    write.source_message_id = msg_id;
    let _ = shared.store.remember(&write);
}

#[cfg(test)]
mod tests {
    use super::{grounded, says_the_same};

    #[test]
    fn another_wording_of_a_saved_fact_is_the_same() {
        assert!(says_the_same("He takes his coffee black with no sugar.", "He wants his coffee black with no sugar."));
        assert!(!says_the_same("He takes his coffee black", "He wants short answers"));
    }

    #[test]
    fn only_his_own_words_ground_a_proposal() {
        let said = "please keep answers short, I read them on the bus";
        let got = grounded("preference: He wants short answers\nquote: keep answers short", said);
        assert_eq!(got, Some(("preference", "He wants short answers".to_string())));
        assert_eq!(grounded("preference: He likes tea\nquote: I love tea", said), None);
        assert_eq!(grounded("fact: short\nquote: short", said), None);
        assert_eq!(grounded("NOTHING", said), None);
    }
}
