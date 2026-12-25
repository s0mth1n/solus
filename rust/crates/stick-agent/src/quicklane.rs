//! A short question never waits behind a long turn: it is answered by one
//! light call with no tools, or it takes its normal turn (Python `_quick_lane`).

use regex::Regex;
use std::sync::OnceLock;

/// A turn younger than this is left to take the next message itself.
pub const AFTER_S: f64 = 2.0;
pub const MAX_REPLY: usize = 600;

pub const NOTE: &str = "\n\nA longer piece of work is in progress right now. Answer his short question directly from what you know and remember, in one or two lines. You cannot run tools in this reply. If it needs a tool, fresh data, or is a request to do something, reply exactly DEFER.";

fn re(cell: &'static OnceLock<Regex>, pattern: &str) -> &'static Regex {
    cell.get_or_init(|| Regex::new(pattern).expect("fixed pattern"))
}

/// Whether the words are a short question that may not need any tool.
pub fn candidate(text: &str) -> bool {
    static QUESTION: OnceLock<Regex> = OnceLock::new();
    static CONVERSION: OnceLock<Regex> = OnceLock::new();
    static WORK: OnceLock<Regex> = OnceLock::new();
    let t = text.trim();
    if t.is_empty() || t.chars().count() > 200 {
        return false;
    }
    let asks = re(
        &QUESTION,
        r"(?i)(\?\s*$|^\s*(what|when|where|who|which|how (many|much|long|far)|is|are|do|does|did|can|could|will|should)\b)",
    )
    .is_match(t)
        || re(
            &CONVERSION,
            r"(?i)^\s*\d+([.,]\d+)?\s*[a-z%°$€£₹]*\s+(in|to|as)\s+[a-z%°$€£₹]+\s*[?.!]*$",
        )
        .is_match(t);
    let work = re(
        &WORK,
        r"(?i)\b(remind|reminder|schedule|every (day|morning|evening|night|week|month)|tomorrow|tonight|at \d{1,2}([:.]\d{2})?\s*(am|pm)?|send|make|write|create|delete|cancel|stop)\b",
    )
    .is_match(t);
    asks && !work && !crate::lookup::live_ask(t)
}

#[cfg(test)]
mod tests {
    use super::candidate;

    #[test]
    fn short_questions_only() {
        assert!(candidate("what is 28C in F?"));
        assert!(candidate("28C in F"));
        assert!(!candidate("can you send Meera the file?"));
        assert!(!candidate("remind me at 5pm to call?"));
        assert!(!candidate("make me a report on the flat"));
    }
}
