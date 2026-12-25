//! Deterministic stop and pause recognition, run before any model call
//! (VISION.md: "Stop", "never mind" and "pause everything" are read
//! deterministically, before any model call, so they can't be missed or talked
//! around).

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StopIntent {
    Stop,
    Pause,
}

const LEAD_FILLER: &[&str] = &["please", "ok", "okay", "hey", "hi", "yo", "just"];
const TAIL_FILLER: &[&str] = &["please", "now", "right now", "for now"];

const PAUSE_PHRASES: &[&str] = &[
    "pause",
    "pause all",
    "pause all tasks",
    "pause all jobs",
    "pause everything",
    "pause it",
    "pause that",
    "hold everything",
    "hold on",
    "freeze",
    "freeze everything",
];

const STOP_PHRASES: &[&str] = &[
    "stop",
    "stop it",
    "stop that",
    "stop this",
    "stop all",
    "stop everything",
    "stop all tasks",
    "stop all jobs",
    "stop the task",
    "stop the job",
    "stop working",
    "cancel",
    "cancel it",
    "cancel that",
    "cancel this",
    "cancel all",
    "cancel all tasks",
    "cancel all jobs",
    "cancel everything",
    "abort",
    "abort it",
    "abort that",
    "abort everything",
    "halt",
    "halt everything",
    "halt all jobs",
    "kill it",
    "kill that",
    "kill all",
    "kill everything",
    "never mind",
    "nevermind",
    "nvm",
    "forget it",
    "scrap that",
    "scrap it",
    "drop it",
    "drop that",
    "leave it",
    "enough",
];

/// Strip a single leading slash only when it is not `/start` or `/help`.
pub fn plain_from_slash(text: &str) -> &str {
    let trimmed = text.trim();
    if !trimmed.starts_with('/') {
        return trimmed;
    }
    let first_word = trimmed.split_whitespace().next().unwrap_or(trimmed);
    let lower = first_word.to_ascii_lowercase();
    if lower == "/start" || lower == "/help" {
        return trimmed;
    }
    let rest = trimmed.trim_start_matches('/');
    if rest.is_empty() {
        trimmed
    } else {
        rest
    }
}

/// Match deterministic stop/pause intent on owner words only.
/// Forwarded messages never trigger stop or pause (Python row 116).
pub fn match_stop_intent(text: &str, forwarded: bool) -> Option<StopIntent> {
    if forwarded {
        return None;
    }
    let stripped = plain_from_slash(text);
    let mut norm = normalize(stripped);
    if norm.is_empty() {
        return None;
    }
    // Trim polite filler words around the core intent.
    loop {
        let mut changed = false;
        for f in LEAD_FILLER {
            if let Some(rest) = norm.strip_prefix(f) {
                if let Some(after) = rest.strip_prefix(' ') {
                    norm = after.trim().to_string();
                    changed = true;
                    break;
                }
            }
        }
        if !changed {
            for f in TAIL_FILLER {
                if let Some(rest) = norm.strip_suffix(f) {
                    if let Some(before) = rest.strip_suffix(' ') {
                        norm = before.trim().to_string();
                        changed = true;
                        break;
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }

    if PAUSE_PHRASES.contains(&norm.as_str()) {
        return Some(StopIntent::Pause);
    }
    if STOP_PHRASES.contains(&norm.as_str()) {
        return Some(StopIntent::Stop);
    }
    None
}

/// Extract `(StopIntent, target_query)` when the owner says e.g.
/// `"stop the goa task"`, `"cancel desk comparison"`, or `"pause goa pdf"`.
/// Returns `None` for forwarded messages, ordinary sentences like
/// `"stop by the pharmacy"`, or whole-stop phrases already caught by
/// `match_stop_intent`.
pub fn match_targeted_stop(text: &str, forwarded: bool) -> Option<(StopIntent, String)> {
    if forwarded {
        return None;
    }
    if match_stop_intent(text, false).is_some() {
        return None;
    }
    let stripped = plain_from_slash(text);
    let mut norm = normalize(stripped);
    for f in LEAD_FILLER {
        if let Some(rest) = norm.strip_prefix(f) {
            if let Some(after) = rest.strip_prefix(' ') {
                norm = after.trim().to_string();
                break;
            }
        }
    }
    for (prefix, intent) in [
        ("stop ", StopIntent::Stop),
        ("cancel ", StopIntent::Stop),
        ("abort ", StopIntent::Stop),
        ("halt ", StopIntent::Stop),
        ("kill ", StopIntent::Stop),
        ("pause ", StopIntent::Pause),
    ] {
        if let Some(rest) = norm.strip_prefix(prefix) {
            let trimmed = rest.trim();
            // Reject preposition-led everyday phrases ("stop by the shop",
            // "stop at the light", "stop in ten minutes").
            if ["by ", "at ", "in ", "for ", "before ", "after ", "when ", "if "]
                .iter()
                .any(|p| trimmed.starts_with(p))
            {
                return None;
            }
            if !trimmed.is_empty() && !trimmed.contains(" and ") {
                let target = trimmed
                    .strip_prefix("the ")
                    .unwrap_or(trimmed)
                    .trim_end_matches(" task")
                    .trim_end_matches(" job")
                    .trim()
                    .to_string();
                if !target.is_empty() {
                    return Some((intent, target));
                }
            }
        }
    }
    None
}

fn normalize(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut last_space = true;
    for ch in raw.chars() {
        if ch.is_alphanumeric() {
            for lc in ch.to_lowercase() {
                out.push(lc);
            }
            last_space = false;
        } else if (ch.is_whitespace() || ch == '-' || ch == '_') && !last_space {
            out.push(' ');
            last_space = true;
        } else if matches!(ch, '.' | '!' | '?' | ',' | ';' | ':') && !last_space {
            out.push(' ');
            last_space = true;
        }
    }
    out.trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_core_stop_and_pause_phrases() {
        for s in [
            "stop",
            "Stop!",
            "STOP.",
            "/stop",
            "please stop it",
            "cancel that",
            "never mind",
            "nevermind",
            "ok abort everything now",
            "drop it",
            "scrap that",
        ] {
            assert_eq!(match_stop_intent(s, false), Some(StopIntent::Stop), "failed on {s:?}");
        }
        for s in ["pause", "pause everything", "Pause all!", "hold everything"] {
            assert_eq!(match_stop_intent(s, false), Some(StopIntent::Pause), "failed on {s:?}");
        }
    }

    #[test]
    fn ignores_forwarded_and_ordinary_sentences() {
        assert_eq!(match_stop_intent("stop", true), None);
        assert_eq!(match_stop_intent("pause everything", true), None);
        for s in [
            "where is the nearest bus stop?",
            "don't forget my dentist appointment",
            "what happens at the end of the movie",
            "stop by the pharmacy on the way home",
            "how do I cancel a flight ticket",
        ] {
            assert_eq!(match_stop_intent(s, false), None, "false positive on {s:?}");
        }
    }

    #[test]
    fn slash_stripping_keeps_only_start_and_help() {
        assert_eq!(plain_from_slash("/start"), "/start");
        assert_eq!(plain_from_slash("/help"), "/help");
        assert_eq!(plain_from_slash("/tasks"), "tasks");
        assert_eq!(plain_from_slash("/status now"), "status now");
        assert_eq!(plain_from_slash("hello"), "hello");
    }
}
