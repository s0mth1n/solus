//! One chat that never ends: messages older than the window the model is
//! given are folded into a running summary, so they are not simply gone.

use crate::{AgentShared, CHAT_SESSION};
use stick_core::{ChatRequest, Message};

/// Fold only once this many messages sit past the window.
const EVERY: usize = 20;
/// The most messages one call folds.
const CHUNK: usize = 40;
const CAP: usize = 2000;

const PROMPT: &str = "Update the running summary of a long chat between an owner and his agent. \
Keep every name, number, date, code and ID exactly verbatim, word for word. Keep decisions, \
preferences and what was done. Write only what actually happened in the messages. Do not add next \
steps, to-dos, plans or pending items; do not guess. Plain text, short; do not count words. When it grows long, shorten the older detail first, never names, numbers or codes.";

/// Numbers and codes in `said` that the summary dropped.
fn dropped_codes(summary: &str, said: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for word in said.split_whitespace() {
        let word = word.trim_matches(|c: char| !c.is_alphanumeric());
        let digits = word.chars().filter(char::is_ascii_digit).count();
        if digits >= 3 && word.len() <= 40 && !summary.contains(word) && !out.iter().any(|w| w == word)
        {
            out.push(word.to_string());
        }
    }
    out.truncate(20);
    out
}

pub(crate) async fn roll(shared: &AgentShared) {
    let _ = roll_impl(shared, false).await;
}

/// Idle fold at the prompt-cache edge: anything past the history window folds,
/// not only past the window plus `EVERY` (Python `idle=True`).
pub(crate) async fn roll_idle(shared: &AgentShared) -> bool {
    roll_impl(shared, true).await
}

async fn roll_impl(shared: &AgentShared, idle: bool) -> bool {
    let keep = shared.history_limit;
    let Ok(rows) = shared.store.unsummarized(CHAT_SESSION) else {
        return false;
    };
    let enough = if idle {
        rows.len() > keep
    } else {
        rows.len() >= keep + EVERY
    };
    if !enough {
        return false;
    }
    let fold_n = rows.len().saturating_sub(keep).min(CHUNK);
    if fold_n == 0 {
        return false;
    }
    let old = &rows[..fold_n];
    let said: Vec<String> = old
        .iter()
        .map(|(_, role, text)| {
            let short: String = text.chars().take(300).collect();
            format!("{role}: {short}")
        })
        .collect();
    let said = said.join("\n");
    let previous = shared
        .store
        .summary_get(CHAT_SESSION)
        .ok()
        .flatten()
        .unwrap_or_default();
    let req = ChatRequest {
        messages: vec![Message::user(format!(
            "{PROMPT}\n\nSummary so far:\n{}\n\nNew messages:\n{said}",
            if previous.is_empty() { "(none)" } else { &previous }
        ))],
        light: true,
        ..Default::default()
    };
    // No answer leaves the messages for the next turn; search still has them.
    let Ok(resp) = shared.provider.chat(&req).await else {
        return false;
    };
    let reply = resp.content.trim();
    if reply.len() < 40 {
        return false;
    }
    // too long: the start and the newest end matter more than the middle
    let mut summary = crate::compact::elide_middle(reply, CAP);
    let lost = dropped_codes(&summary, &said);
    if !lost.is_empty() {
        summary.push_str(&format!("\nAlso mentioned: {}", lost.join(", ")));
    }
    let upto = old.last().map_or(0, |(id, _, _)| *id);
    let _ = shared
        .store
        .summary_fold(CHAT_SESSION, &summary, upto, shared.clock.now_unix());
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_code_the_summary_lost_is_put_back() {
        let lost = dropped_codes("He booked a flight.", "my PNR is X7Q4421, gate 12");
        assert_eq!(lost, vec!["X7Q4421".to_string()]);
    }
}
