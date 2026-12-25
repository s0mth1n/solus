//! Emoji reactions (Python `reacts.py`): the owner's own table, every emoji
//! probed against `setMessageReaction`. Cosmetic; no reply waits on one.

use regex::Regex;
use std::sync::OnceLock;

pub const SEEN: &str = "👀"; // new work started
pub const WRITING: &str = "✍"; // writing or editing started
pub const DONE: &str = "💯"; // a job finished
pub const DONE_BIG: &str = "🎉"; // finished with files
pub const FAILED: &str = "😢";
pub const CHAT: &str = "👌"; // the plain acknowledgement

fn rx(cell: &'static OnceLock<Regex>, pattern: &str) -> &'static Regex {
    cell.get_or_init(|| Regex::new(pattern).expect("fixed pattern"))
}

/// The emoji a message's meaning asks for, or `None` for a plain request.
pub fn classify(text: &str) -> Option<&'static str> {
    static OK: OnceLock<Regex> = OnceLock::new();
    static YES: OnceLock<Regex> = OnceLock::new();
    static WIN: OnceLock<Regex> = OnceLock::new();
    static NOT_WIN: OnceLock<Regex> = OnceLock::new();
    static PONDER: OnceLock<Regex> = OnceLock::new();
    if is_thanks_only(text) {
        return Some("❤");
    }
    if rx(&OK, r"(?i)^\s*(ok|okay|k|kk|cool)[!.👌]*\s*$").is_match(text) {
        return Some("👌");
    }
    if rx(&YES, r"(?i)^\s*(yes|yep|yeah|yup|sure|go ahead|do it|perfect|great|nice)[!.👍]*\s*$")
        .is_match(text)
    {
        return Some("👍");
    }
    let win = rx(
        &WIN,
        r"(?i)\b(it works|works now|passed|fixed|done!|nailed it|ship it|finally works|we did it|got the job|got the offer|got the role|got the gig|got in|landed it|landed the job|hired|accepted|shipped it|merged|all green|it's live|i'm in)\b|[🎉🔥]",
    );
    // A win word in a sentence that denies it is not a win.
    let denied = rx(&NOT_WIN, r"(?i)n't\b|\b(not|never|no longer|failed)\b");
    if win.is_match(text) && !denied.is_match(text) {
        return Some(DONE_BIG);
    }
    if rx(&PONDER, r"(?i)^\s*(hmm+|hm|interesting|curious)\b|\bwonder (why|how|if)\b").is_match(text) {
        return Some("🤔");
    }
    None
}

/// Reaction for new work: writing and editing get a pen, the rest eyes.
pub fn work(text: &str) -> &'static str {
    static WRITE: OnceLock<Regex> = OnceLock::new();
    let writing = rx(
        &WRITE,
        r"(?i)\b(write|writing|rewrite|essay|article|blog|letter|story|poem|speech|draft|edit(?:ing)?|summary|notes?)\b",
    );
    if writing.is_match(text) {
        WRITING
    } else {
        SEEN
    }
}

fn is_thanks_only(text: &str) -> bool {
    static BARE: OnceLock<Regex> = OnceLock::new();
    rx(&BARE, r"(?i)^\s*(thanks|thank you|thx|ty|tysm|thanks a lot|thank u)[!.😊🙏❤️]*\s*$")
        .is_match(text)
}

/// A message the reaction alone answers: thanks, "you there?", "quick one".
pub fn whole_reply(text: &str) -> Option<&'static str> {
    static PING: OnceLock<Regex> = OnceLock::new();
    static PREFACE: OnceLock<Regex> = OnceLock::new();
    if is_thanks_only(text) {
        return Some("❤");
    }
    let ping = rx(&PING, r"(?i)^\s*(you (there|up|around)|u (there|up)|anyone there)[?.!\s]*$");
    let preface = rx(
        &PREFACE,
        r"(?i)^\s*(quick (one|question)|one (quick )?(thing|question)|got a (sec|second|minute)|can i ask( you)?( some?thing| a question)|a (quick )?question for you)[?.!\s]*$",
    );
    (ping.is_match(text) || preface.is_match(text)).then_some(CHAT)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_denied_win_is_not_celebrated() {
        assert_eq!(classify("it works now"), Some(DONE_BIG));
        assert_eq!(classify("it isn't fixed"), None);
        assert_eq!(classify("i did not pass"), None);
    }

    #[test]
    fn only_a_bare_ping_or_thanks_is_answered_by_a_reaction() {
        assert_eq!(whole_reply("thanks!"), Some("❤"));
        assert_eq!(whole_reply("you there?"), Some(CHAT));
        assert_eq!(whole_reply("thanks, now book it"), None);
        assert_eq!(whole_reply("quick question what time is it"), None);
    }
}
