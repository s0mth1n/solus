//! Reply style applied in code, ported from `backend/stick/style.py`.

use regex::Regex;
use std::sync::OnceLock;

fn opener() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)^\s*(?:(?:great|good|excellent|fantastic|awesome|interesting|nice|wonderful) (?:question|point|catch|idea)|absolutely|certainly|of course|sure thing|sure|definitely|no problem|happy to help|i'?d be happy to help|i'?d be glad to help|great|awesome|perfect)\s*[!.,:\-]+\s*",
        )
        .unwrap()
    })
}

fn url_lead() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)^(?:https?|ftp|mailto|tel|sms):|^www\.").unwrap())
}

fn emoji() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"[\x{1F300}-\x{1FAFF}\x{2600}-\x{27BF}\x{1F000}-\x{1F2FF}\x{FE0F}\x{200D}]",
        )
        .unwrap()
    })
}

fn header() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?m)^\s{0,3}#{1,6}\s+").unwrap())
}

fn bold() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\*\*(.+?)\*\*").unwrap())
}

fn restate() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)^(?:you(?:'ve| have)? asked|you asked|your (?:question|ask|request)|you wanted|you(?:'re| are) asking|the (?:ask|question) (?:was|is)|you want(?:ed)? to know)\b",
        )
        .unwrap()
    })
}

fn digit() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\d").unwrap())
}

fn word() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"[a-z0-9']+").unwrap())
}

fn orphan() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)^\s*(?:it|its|that|this|they|them|those|these|he|she|there)\b").unwrap()
    })
}

fn machinery() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)\b(?:sub-?agents?|agents?|workers?|tool[ -]?calls?|mcp\b|context window|prompts?|llms?|toolset|tool call|tool-use)\b",
        )
        .unwrap()
    })
}

fn self_reference() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)\b(?:i|i'm|i'll|i've|my|me|we|we're|we'll|our)\b").unwrap()
    })
}

fn progress() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)\b(?:is|are|was|were|has|have|had)\s+(?:now\s+)?(?:running|started|finished|queued|retrying|failed|working|spinning)\b|\bspin(?:ning)? up\b|\bqueued\b|\bretrying\b",
        )
        .unwrap()
    })
}

fn step_label() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)^\s*step\s*(?:\d+|one|two|three|four|five)\b\s*[:.)-]?").unwrap()
    })
}

fn ordinary_agent() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)\b(?:letting|travel|estate|ticket|booking|insurance|sales|press|customs|secret|literary)\s+agents?\b",
        )
        .unwrap()
    })
}

fn our_work() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)\b(?:search|fetch|look\s+up|lookup|check|compare|find|scan|read|query|browse|research|pull|collect|gather)\b",
        )
        .unwrap()
    })
}

fn second_person() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)\b(?:you|your|yours)\b").unwrap())
}

fn frame_words() -> &'static std::collections::HashSet<&'static str> {
    static S: OnceLock<std::collections::HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        "asked asking ask wants wanted want know knows question questions request requested said says tell told find finding look looking check checking help please about whether which what when where why how your you yours the a an and or but for with from that this these those there here would could should can will shall was were is are be been being have has had do does did done just only also really actually any some all out get getting again back now then on in at to of by as it its"
            .split_whitespace()
            .collect()
    })
}

pub fn case_lead(text: &str) -> String {
    let mut chars = text.chars();
    match chars.next() {
        Some(c) if c.is_lowercase() && !url_lead().is_match(text) => {
            let mut out = c.to_uppercase().collect::<String>();
            out.push_str(chars.as_str());
            out
        }
        _ => text.to_string(),
    }
}

fn content_words(text: &str) -> Vec<String> {
    let frame = frame_words();
    word()
        .find_iter(&text.to_lowercase())
        .filter(|m| m.as_str().len() > 3 && !frame.contains(m.as_str()))
        .map(|m| m.as_str().chars().take(6).collect())
        .collect()
}

fn restates_ask(sentence: &str, user_text: &str) -> bool {
    let text = sentence.trim();
    if text.is_empty() || digit().is_match(text) {
        return false;
    }
    let words = content_words(text);
    let ask: std::collections::HashSet<String> = content_words(user_text).into_iter().collect();
    if words.iter().any(|w| !ask.contains(w)) {
        return false;
    }
    if restate().is_match(text) {
        return true;
    }
    if ask.is_empty() || words.len() < 2 {
        return false;
    }
    let hit = words.iter().filter(|w| ask.contains(*w)).count();
    hit as f64 / words.len() as f64 >= 0.7
}

fn drop_restated_opening(text: &str, user_text: &str) -> String {
    if text.trim().is_empty() {
        return text.to_string();
    }
    let (head, sep, rest) = match text.split_once('\n') {
        Some((h, r)) => (h, "\n", r),
        None => (text, "", ""),
    };
    let re = Regex::new(r"(?s)^(\s*)(.*?[.!?])(\s+)(.*)$").unwrap();
    let Some(c) = re.captures(head) else {
        return text.to_string();
    };
    if c[4].trim().is_empty() || !restates_ask(&c[2], user_text) {
        return text.to_string();
    }
    let body = c[4].to_string();
    if orphan().is_match(&body) {
        return text.to_string();
    }
    let body = case_lead(&body);
    if sep.is_empty() {
        body
    } else {
        format!("{body}{sep}{rest}")
    }
}

/// Map `f` over the parts of text outside ``` code fences.
pub(crate) fn map_outside_fences(text: &str, f: impl Fn(&str) -> String) -> String {
    let mut out = String::new();
    let mut in_fence = false;
    for line in text.split_inclusive('\n') {
        let trimmed = line.trim_start();
        if trimmed.starts_with("```") {
            in_fence = !in_fence;
            out.push_str(line);
        } else if in_fence {
            out.push_str(line);
        } else {
            out.push_str(&f(line));
        }
    }
    out
}

pub fn narrates_machinery(text: &str) -> String {
    let steps: Vec<&str> = text
        .split('\n')
        .filter(|ln| step_label().is_match(ln))
        .collect();
    for ln in steps {
        if machinery().is_match(ln) || (our_work().is_match(ln) && !second_person().is_match(ln)) {
            return ln.trim().chars().take(120).collect();
        }
    }
    let ordinary = ordinary_agent().replace_all(text, " ");
    let re = Regex::new(r"[.!?]\s+").unwrap();
    for sentence in re.split(&ordinary) {
        let sentence = sentence.trim_end_matches(['.', '!', '?']);
        if machinery().is_match(sentence)
            && (self_reference().is_match(sentence) || progress().is_match(sentence))
        {
            return sentence.trim().chars().take(120).collect();
        }
    }
    String::new()
}

pub fn clean_reply(reply: &str, user_text: &str) -> String {
    let mut out = reply.to_string();
    for _ in 0..2 {
        let next = opener().replace(&out, "").into_owned();
        if next == out || next.trim().is_empty() {
            break;
        }
        out = next;
    }
    if out != reply {
        out = case_lead(&out);
    }
    if !user_text.is_empty() {
        out = drop_restated_opening(&out, user_text);
    }
    if !emoji().is_match(user_text) {
        out = map_outside_fences(&out, |t| emoji().replace_all(t, "").into_owned());
    }
    let markup_off = |t: &str| {
        let no_headers = header().replace_all(t, "");
        bold()
            .replace_all(&no_headers, "$1")
            .into_owned()
    };
    out = map_outside_fences(&out, markup_off);
    let collapsed = Regex::new(r"[ \t]+\n").unwrap().replace_all(&out, "\n");
    let trimmed = collapsed.trim();
    if trimmed.is_empty() {
        reply.to_string()
    } else {
        trimmed.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn style_cleans_openers_markup_emoji_and_restated_opening() {
        assert_eq!(
            clean_reply("Great question! The fare is Rs 4,200 🙂", "what is the fare"),
            "The fare is Rs 4,200"
        );
        assert_eq!(clean_reply("**Saved** 3 rows", ""), "Saved 3 rows");
        assert_eq!(
            clean_reply("You asked about Goa. The fare is Rs 4,200.", "you asked about goa"),
            "The fare is Rs 4,200."
        );
        assert!(clean_reply("https://example.com/a", "").starts_with("https://"));
        // fenced code keeps its bytes
        let fenced = "```python\n# comment\n**kwargs = 1\n```";
        assert_eq!(clean_reply(fenced, ""), fenced);
        // machinery narration is caught, ordinary uses are not
        assert!(narrates_machinery("Step 1: search the fares").contains("search"));
        assert!(narrates_machinery("The worker is running now.").contains("worker"));
        assert!(narrates_machinery("The workers at the site are on strike.").is_empty());
    }
}

#[cfg(test)]
mod address_tests {
    use super::*;

    #[test]
    fn a_dot_inside_an_address_is_not_the_end_of_a_sentence() {
        let said = "The site example.org is reachable.";
        assert_eq!(clean_reply(said, "look at my site example.org"), said);
    }
}
