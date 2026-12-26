//! "Why did you say that", answered from what was written down at the time
//! (`backend/stick/why.py`). A window with no record says so: an explanation
//! put together from the words afterwards is the plausible wrong answer.

use stick_store::SqliteStore;

use crate::AgentShared;

/// A short question pointing back at something said or done. "Why is the sky
/// blue" is about the world and belongs to the model.
pub(crate) fn asks_why(text: &str) -> bool {
    let low = text.to_lowercase();
    let words: Vec<&str> = low.split(|c: char| !c.is_alphanumeric() && c != '\'').filter(|w| !w.is_empty()).collect();
    let opens = matches!(words.as_slice(), ["why", ..] | ["how", "come", ..] | ["what", "made", "you", ..]);
    if !opens || words.len() > 8 {
        return false;
    }
    matches!(words.as_slice(), ["why"] | ["how", "come"])
        || words.iter().any(|w| ["you", "that", "this", "say", "said", "tell", "told", "answer", "reply", "mean"].contains(w))
}

pub(crate) fn answer(shared: &AgentShared, reply_to: Option<i64>) -> String {
    const NO_RECORD: &str = "I have no record of that message, so I cannot say why it went out. Nothing here is guessed.";
    let Ok(Some((text, asked))) = shared.store.said_find(reply_to) else {
        return NO_RECORD.to_string();
    };
    let one_line = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut head: String = one_line.chars().take(140).collect();
    if one_line.chars().count() > 140 {
        head.push('…');
    }
    let data_dir = shared.store.data_dir();
    let record = asked.and_then(|msg_id| {
        let store = SqliteStore::open(data_dir).ok()?;
        Some(stick_upkeep::receipts::say(
            &store,
            &data_dir.join("log.jsonl"),
            msg_id,
            &shared.timezone,
            shared.clock.now_unix(),
        ))
    });
    match record {
        Some(record) => format!("That was: \"{head}\"\n{record}"),
        None => format!("That was: \"{head}\"\nIt was not an answer to a message of yours that I have a record of."),
    }
}

#[cfg(test)]
mod tests {
    use super::asks_why;

    #[test]
    fn only_a_short_question_about_what_was_said() {
        for yes in ["why?", "Why did you say that", "how come you did that?", "what made you say this"] {
            assert!(asks_why(yes), "{yes}");
        }
        for no in ["why is the sky blue", "why do cats purr", "say why", "why did you not remind me about the dentist appointment on tuesday"] {
            assert!(!asks_why(no), "{no}");
        }
    }
}
