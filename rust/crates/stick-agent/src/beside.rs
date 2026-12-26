//! A second request does not wait behind a long turn (Python
//! `_fast_delegate_nowait`): when it stands on its own, it gets a turn of its
//! own beside the one being worked on. Anything that could be aimed at the
//! running work waits, so a correction is never read as a new order.

use regex::Regex;
use std::sync::OnceLock;

/// Told to a turn that runs beside another, so it leaves that one alone.
pub(crate) fn note(others: &[String]) -> String {
    let named: Vec<String> = others
        .iter()
        .map(|t| format!("\"{}\"", t.chars().take(120).collect::<String>()))
        .collect();
    format!(
        "\n\nAn earlier request of his ({}) is being worked on separately right now. It is not yours: do not act on it, answer it or mention it. Handle only his newest message.",
        named.join("; ")
    )
}

fn re(cell: &'static OnceLock<Regex>, pattern: &str) -> &'static Regex {
    cell.get_or_init(|| Regex::new(pattern).expect("fixed pattern"))
}

/// Whether `text` can be handled without knowing how `running` turns out.
pub fn independent(text: &str, running: &str) -> bool {
    static OPENER: OnceLock<Regex> = OnceLock::new();
    static POINTS_BACK: OnceLock<Regex> = OnceLock::new();
    let t = text.trim();
    let running = running.trim();
    if t.split_whitespace().count() < 3 || t.chars().count() > 600 {
        return false;
    }
    // "Translate this:" is followed by the thing itself.
    if running.ends_with(':') {
        return false;
    }
    let amends = re(
        &OPENER,
        r"(?i)^\W*(actually|no|nope|wait|not|i meant|i mean|instead|also|and|add|include|make (it|that)|change|can you also|could you also|please also|oh|but|then|or|so|yes|yeah|yep|ok|okay|sure|fine|thanks|cancel|stop|pause|resume|retry|do it|go ahead|use|only|just|except|rather|sorry|same|in |for |with |without )\b",
    )
    .is_match(t);
    let points_back = re(
        &POINTS_BACK,
        r"(?i)\b(it|that|them|those|these|its|their|again|too|as well|instead|above|previous|earlier|the (first|second|third|last|other) one)\b|\bthis\b(\s*[?.!,]|\s*$)",
    )
    .is_match(t);
    !amends && !points_back && crate::guard::topic_overlap(t, running, "") == 0
}

#[cfg(test)]
mod tests {
    use super::independent;

    #[test]
    fn only_a_request_that_stands_alone_goes_beside() {
        let long = "research flats in Baner under 30k and compare them";
        for alone in ["remind me to call mum at 5pm", "what's the weather in Goa this weekend?"] {
            assert!(independent(alone, long), "{alone}");
        }
        for tied in [
            "actually make it under 25k",
            "also include Aundh please",
            "and send it to me",
            "only furnished ones please",
            "which flats have parking?",
            "email that to Meera",
            "yes go ahead",
        ] {
            assert!(!independent(tied, long), "{tied}");
        }
        assert!(!independent("good morning to you", "translate this into Hindi:"));
    }
}
