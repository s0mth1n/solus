//! Pure behavioral guards for Phase 2 (`VISION.md` Conversation, Delegation,
//! Outcomes, repeat prevention, reply quality bounce, overlap-based steering,
//! redirect/resume parsing, glob tool deny, and visible-text scrubbing).

use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;
use stick_core::{Store, TaskRow};

pub const ASK_MARKER: &str = "⟦ask⟧";

const BROWSER_READS: &[&str] = &[
    "browser_state",
    "browser_links",
    "browser_screenshot",
    "browser_tabs",
    "browser_downloads",
];

const PHONE_READS: &[&str] = &[
    "phone_tree",
    "phone_screenshot",
    "phone_ping",
    "phone_read_list",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TaskStatusTag {
    Done,
    Partial,
    Blocked,
}

impl TaskStatusTag {
    pub fn as_str(self) -> &'static str {
        match self {
            TaskStatusTag::Done => "done",
            TaskStatusTag::Partial => "partial",
            TaskStatusTag::Blocked => "blocked",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RepeatVerdict {
    Allow,
    AlreadyRan(String),
    Block(String),
}

/// Per-run repeat guard matching `backend/stick/plan.py` and
/// `tests/test_the_same_call_twice_already_ran.py` (VISION V69).
///
/// Only *successful* calls are recorded as already ran so errored calls can
/// retry (`test_error_retry_is_not_a_stuck_repeat`). A 2nd call to the same
/// tool+args returns `"already ran"` without executing; a 3rd returns
/// `"Repeated call blocked."` and cuts the loop to the final report.
#[derive(Debug, Default)]
pub struct RepeatGuard {
    succeeded: HashMap<String, usize>,
    page_epoch: usize,
    pub repeat_broken: bool,
    pub last_repeated_tool: Option<String>,
}

impl RepeatGuard {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn key(&self, name: &str, raw_args: &str) -> String {
        let canon = canonical_json(raw_args);
        if name.starts_with("browser_") || name.starts_with("phone_") {
            format!("{name}:{canon}@{}", self.page_epoch)
        } else {
            format!("{name}:{canon}")
        }
    }

    pub fn check_before_call(&mut self, name: &str, raw_args: &str) -> RepeatVerdict {
        let k = self.key(name, raw_args);
        match self.succeeded.get_mut(&k) {
            None => RepeatVerdict::Allow,
            Some(repeats) if *repeats == 0 => {
                *repeats = 1;
                self.last_repeated_tool = Some(name.to_string());
                RepeatVerdict::AlreadyRan(format!(
                    "You already ran this exact call ({name}). Use the result you already got or pick a different step."
                ))
            }
            Some(repeats) => {
                *repeats += 1;
                self.repeat_broken = true;
                self.last_repeated_tool = Some(name.to_string());
                RepeatVerdict::Block("Repeated call blocked.".to_string())
            }
        }
    }

    pub fn record_outcome(&mut self, name: &str, raw_args: &str, ok: bool) {
        if !ok {
            return;
        }
        let k = self.key(name, raw_args);
        self.succeeded.entry(k).or_insert(0);
        if name.starts_with("browser_") && !BROWSER_READS.contains(&name) {
            self.page_epoch += 1;
        } else if name.starts_with("phone_") && !PHONE_READS.contains(&name) {
            self.page_epoch += 1;
        }
    }
}

/// Canonicalize JSON arguments so object key order does not defeat RepeatGuard.
pub fn canonical_json(raw: &str) -> String {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return "{}".to_string();
    }
    match serde_json::from_str::<Value>(trimmed) {
        Ok(v) => sort_json(&v).to_string(),
        Err(_) => trimmed.to_string(),
    }
}

fn sort_json(v: &Value) -> Value {
    match v {
        Value::Object(map) => {
            let sorted: BTreeMap<&String, Value> =
                map.iter().map(|(k, val)| (k, sort_json(val))).collect();
            let mut out = Map::new();
            for (k, val) in sorted {
                out.insert(k.clone(), val);
            }
            Value::Object(out)
        }
        Value::Array(arr) => Value::Array(arr.iter().map(sort_json).collect()),
        other => other.clone(),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BounceReason {
    Empty,
    EmptyOrEmoji,
    BareAck,
    PromiseOnly,
}

impl BounceReason {
    pub fn description(self) -> &'static str {
        match self {
            BounceReason::Empty => "the reply came back empty",
            BounceReason::EmptyOrEmoji => "the reply had no words, only symbols or emoji",
            BounceReason::BareAck => "the reply was only a bare acknowledgement with no result",
            BounceReason::PromiseOnly => {
                "the reply was only a promise with no figure, completed action, or reason"
            }
        }
    }

    pub fn bounce_prompt(self) -> String {
        format!(
            "Your last reply cannot be sent because {}. Answer again with something usable: a concrete figure, the completed action, a clarifying question if needed, or the exact reason it could not be done.",
            self.description()
        )
    }
}

/// Strip standalone `STATUS: DONE | PARTIAL | BLOCKED` lines from a worker reply.
pub fn strip_status_line(text: &str) -> (Option<TaskStatusTag>, String) {
    let mut tag = None;
    let mut kept = Vec::new();
    for line in text.lines() {
        let trimmed = line.trim();
        let upper = trimmed.to_ascii_uppercase();
        if let Some(rest) = upper.strip_prefix("STATUS:") {
            let val = rest.trim().trim_end_matches('.');
            match val {
                "DONE" => {
                    tag = Some(TaskStatusTag::Done);
                    continue;
                }
                "PARTIAL" => {
                    tag = Some(TaskStatusTag::Partial);
                    continue;
                }
                "BLOCKED" => {
                    tag = Some(TaskStatusTag::Blocked);
                    continue;
                }
                _ => {}
            }
        }
        kept.push(line);
    }
    (tag, kept.join("\n").trim().to_string())
}

/// True when the text is a real clarifying question for the owner (VISION V15, V86).
/// Delivered verbatim and never bounced.
pub fn is_clarifying_question(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    if trimmed.contains(ASK_MARKER) {
        return true;
    }
    let clean = trimmed.replace(ASK_MARKER, "").trim().to_string();
    if !clean.ends_with('?') {
        return false;
    }
    let word_count = clean
        .split_whitespace()
        .filter(|w| w.chars().any(|c| c.is_alphanumeric()))
        .count();
    word_count >= 2
}

/// Check VISION V12, V13, V15, V16 bounce rules on a reply.
///
/// - Empty / placeholder-only -> bounce once.
/// - Clarifying question -> NEVER bounced (V15, V86).
/// - Long prose (> 30 words) -> NEVER bounced (V12, V16, V87).
/// - Short reply (`<= 30` words): emoji-only, bare done/ack, or promise with no
///   figure, no completed action, and no reason -> bounce once.
pub fn needs_bounce(text: &str) -> Option<BounceReason> {
    let stripped = strip_placeholders(text).replace(ASK_MARKER, "");
    let trimmed = stripped.trim();
    if trimmed.is_empty() {
        return Some(BounceReason::Empty);
    }
    if is_clarifying_question(text) {
        return None;
    }
    let word_count = trimmed.split_whitespace().count();
    if word_count > 30 {
        return None;
    }
    if !trimmed.chars().any(|c| c.is_alphanumeric()) {
        return Some(BounceReason::EmptyOrEmoji);
    }
    let norm = normalize_words(trimmed);
    if is_bare_ack(&norm) {
        return Some(BounceReason::BareAck);
    }
    if has_promise_phrase(&norm)
        && !has_figure(trimmed)
        && !has_completed_action(&norm)
        && !has_reason_none(&norm)
    {
        return Some(BounceReason::PromiseOnly);
    }
    None
}

fn is_bare_ack(norm: &str) -> bool {
    matches!(
        norm,
        "done"
            | "all done"
            | "ok"
            | "okay"
            | "k"
            | "on it"
            | "im on it"
            | "i m on it"
            | "got it"
            | "sure"
            | "noted"
            | "all set"
            | "finished"
            | "completed"
            | "will do"
            | "working on it"
            | "checking"
            | "checking now"
            | "looking into it"
            | "taking a look"
            | "one sec"
            | "one moment"
            | "just a sec"
            | "hang on"
            | "hold on"
            | "in progress"
            | "started"
            | "starting"
            | "starting now"
            | "yep"
            | "yup"
            | "yes"
            | "cool"
            | "thanks"
            | "thank you"
            | "roger"
            | "copy"
            | "understood"
    )
}

fn has_promise_phrase(norm: &str) -> bool {
    let padded = format!(" {norm} ");
    [
        " ill ",
        " i ll ",
        " i will ",
        " let me ",
        " going to ",
        " gonna ",
        " on it ",
        " working on ",
        " checking ",
        " looking into ",
        " fetching ",
        " drafting ",
        " starting ",
        " will check ",
        " will send ",
        " will look ",
        " will get ",
        " will write ",
        " will research ",
        " will report ",
        " will update ",
        " be right back ",
        " back shortly ",
        " get back to you ",
        " check back ",
        " right on it ",
    ]
    .iter()
    .any(|p| padded.contains(p))
}

fn has_figure(text: &str) -> bool {
    text.chars().any(|c| c.is_ascii_digit())
}

fn has_completed_action(norm: &str) -> bool {
    let padded = format!(" {norm} ");
    [
        " sent ",
        " wrote ",
        " written ",
        " saved ",
        " built ",
        " created ",
        " updated ",
        " found ",
        " checked ",
        " cancelled ",
        " canceled ",
        " stopped ",
        " paused ",
        " resumed ",
        " deleted ",
        " scheduled ",
        " reminded ",
        " added ",
        " removed ",
        " fixed ",
        " passed ",
        " delivered ",
        " merged ",
        " committed ",
        " published ",
        " booked ",
        " ordered ",
        " drafted ",
        " took care ",
        " filed ",
        " attached ",
        " listed ",
        " compared ",
        " recorded ",
        " set up ",
        " is ready ",
        " are ready ",
    ]
    .iter()
    .any(|p| padded.contains(p))
}

fn has_reason_none(norm: &str) -> bool {
    let padded = format!(" {norm} ");
    [
        " couldnt ",
        " could not ",
        " cannot ",
        " cant ",
        " unable ",
        " no record ",
        " nothing ",
        " not found ",
        " blocked ",
        " missing ",
        " unavailable ",
        " denied ",
        " refused ",
        " error ",
        " failed ",
        " offline ",
        " timed out ",
        " timeout ",
        " no results ",
        " empty ",
        " stopped ",
        " paused ",
        " waiting ",
        " stuck ",
        " locked ",
        " permission ",
        " login ",
        " access ",
        " rate limited ",
        " quota ",
        " disabled ",
        " no data ",
        " no file ",
        " no access ",
        " could not verify ",
        " not available ",
    ]
    .iter()
    .any(|p| padded.contains(p))
}

/// Remove `(empty)`, `[empty]`, `(no reply)`, `(no response)`, `(no output)`.
pub fn strip_placeholders(text: &str) -> String {
    let mut out = text.to_string();
    for pat in [
        "(empty)",
        "[empty]",
        "(no reply)",
        "[no reply]",
        "(no response)",
        "[no response]",
        "(no output)",
        "[no output]",
        "(silent)",
        "[silent]",
    ] {
        loop {
            let low = out.to_ascii_lowercase();
            let Some(pos) = low.find(pat) else {
                break;
            };
            let end = pos + pat.len();
            out.replace_range(pos..end, "");
        }
    }
    out.trim().to_string()
}

/// Remove internal paths, `⟦ask⟧`, placeholders, and internal `#id` tags while
/// leaving unowned reference numbers like `Ref #4471-A` intact (`visible.py`).
pub fn clean_visible(text: &str, data_dir: &Path, owned_ids: &dyn Fn(i64) -> bool) -> String {
    let mut out = strip_placeholders(text).replace(ASK_MARKER, "");
    out = strip_model_tags(&out);
    out = to_second_person(&out);
    // A hidden direction mark can reverse what he reads; show it instead.
    out = stick_safety::carddisplay::escape_bidi(&out);
    let dd = data_dir.to_string_lossy();
    let dd_trim = dd.trim_end_matches('/');
    if !dd_trim.is_empty() && out.contains(dd_trim) {
        let with_slash = format!("{dd_trim}/");
        out = out.replace(&with_slash, "").replace(dd_trim, "");
    }
    if out.contains('#') {
        out = scrub_hash_ids(&out, owned_ids);
    }
    collapse_spaces_per_line(&out)
}

/// The wrappers around outside text are for the model; he reads the words.
fn strip_model_tags(text: &str) -> String {
    static TAGS: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let tags = TAGS.get_or_init(|| {
        regex::Regex::new(r#"(?i)<\\?/?(?:untrusted|app-instruction)\b(?:[^>"']|"[^"]*"|'[^']*')*>"#)
            .expect("fixed pattern")
    });
    if tags.is_match(text) {
        tags.replace_all(text, "").trim_matches('\n').to_string()
    } else {
        text.to_string()
    }
}

/// He is "you" in a reply to him, never "the user" or "the owner".
fn to_second_person(text: &str) -> String {
    static SELF: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let re = SELF.get_or_init(|| regex::Regex::new(r"(?i)\bthe (?:user|owner)\b('s)?").expect("fixed pattern"));
    re.replace_all(text, |found: &regex::Captures| {
        let start = found.get(0).map_or(0, |m| m.start());
        let before = text[..start].trim_end();
        let word = if found.get(1).is_some() { "your" } else { "you" };
        if before.is_empty() || before.ends_with(['.', '!', '?', ':']) {
            format!("{}{}", word[..1].to_uppercase(), &word[1..])
        } else {
            word.to_string()
        }
    })
    .into_owned()
}

fn scrub_hash_ids(text: &str, owned_ids: &dyn Fn(i64) -> bool) -> String {
    let mut out = replace_word_hash(text, "task", "your task");
    out = replace_word_hash(&out, "watch", "your watch");
    // Strip parenthesized owned ids like `(#34)` or `(task #34)`.
    out = strip_paren_owned_ids(&out, owned_ids);
    // Strip bare owned `#N` not preceded by word char, `&`, or `/`.
    let chars: Vec<char> = out.chars().collect();
    let mut res = String::with_capacity(out.len());
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '#' {
            let prev_ok = i == 0
                || !matches!(chars[i - 1], c if c.is_alphanumeric() || c == '_' || c == '&' || c == '/');
            if prev_ok {
                let mut j = i + 1;
                while j < chars.len() && chars[j].is_ascii_digit() {
                    j += 1;
                }
                if j > i + 1 {
                    let num_str: String = chars[i + 1..j].iter().collect();
                    let next_is_alnum = j < chars.len() && chars[j].is_alphanumeric();
                    if !next_is_alnum {
                        if let Ok(n) = num_str.parse::<i64>() {
                            if owned_ids(n) {
                                i = j;
                                while i < chars.len() && (chars[i] == ' ' || chars[i] == '\t') {
                                    i += 1;
                                }
                                continue;
                            }
                        }
                    }
                }
            }
        }
        res.push(chars[i]);
        i += 1;
    }
    res
}

fn replace_word_hash(text: &str, word: &str, replacement: &str) -> String {
    let low = text.to_ascii_lowercase();
    let wlen = word.len();
    let mut out = String::with_capacity(text.len());
    let mut cursor = 0usize;
    while let Some(rel) = low[cursor..].find(word) {
        let pos = cursor + rel;
        let before_ok = pos == 0
            || !text[..pos]
                .chars()
                .next_back()
                .map(|c| c.is_alphanumeric() || c == '_')
                .unwrap_or(false);
        let after_word = pos + wlen;
        if before_ok {
            let rest = &text[after_word..];
            let ws_len = rest.len() - rest.trim_start_matches([' ', '\t']).len();
            if ws_len > 0 && rest[ws_len..].starts_with('#') {
                let digits_start = after_word + ws_len + 1;
                let digits_len = text[digits_start..]
                    .chars()
                    .take_while(|c| c.is_ascii_digit())
                    .count();
                if digits_len > 0 {
                    out.push_str(&text[cursor..pos]);
                    out.push_str(replacement);
                    cursor = digits_start + digits_len;
                    continue;
                }
            }
        }
        out.push_str(&text[cursor..after_word]);
        cursor = after_word;
    }
    out.push_str(&text[cursor..]);
    out
}

fn strip_paren_owned_ids(text: &str, owned_ids: &dyn Fn(i64) -> bool) -> String {
    let mut out = String::with_capacity(text.len());
    let bytes = text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let ch = bytes[i];
        if ch == b'(' || ch == b'[' {
            let close = if ch == b'(' { b')' } else { b']' };
            if let Some(rel) = bytes[i + 1..].iter().position(|&b| b == close) {
                let inner = &text[i + 1..i + 1 + rel];
                let inner_trim = inner.trim().to_ascii_lowercase();
                let after_label = inner_trim
                    .strip_prefix("task ")
                    .or_else(|| inner_trim.strip_prefix("job "))
                    .or_else(|| inner_trim.strip_prefix("watch "))
                    .or_else(|| inner_trim.strip_prefix("reminder "))
                    .unwrap_or(&inner_trim)
                    .trim();
                if let Some(num_part) = after_label.strip_prefix('#') {
                    if !num_part.is_empty() && num_part.chars().all(|c| c.is_ascii_digit()) {
                        if let Ok(n) = num_part.parse::<i64>() {
                            if owned_ids(n) {
                                // Trim preceding horizontal space before removed `(#34)`.
                                while out.ends_with(' ') || out.ends_with('\t') {
                                    out.pop();
                                }
                                i = i + 1 + rel + 1;
                                continue;
                            }
                        }
                    }
                }
            }
        }
        let ch_str = text[i..].chars().next().unwrap();
        out.push(ch_str);
        i += ch_str.len_utf8();
    }
    out
}

fn collapse_spaces_per_line(text: &str) -> String {
    text.lines()
        .map(|line| {
            let mut res = String::with_capacity(line.len());
            let mut prev_space = false;
            for ch in line.chars() {
                if ch == ' ' || ch == '\t' {
                    if !prev_space && !res.is_empty() {
                        res.push(' ');
                        prev_space = true;
                    }
                } else {
                    if matches!(ch, '.' | ',' | ';' | ':' | '!' | '?') && res.ends_with(' ') {
                        res.pop();
                    }
                    res.push(ch);
                    prev_space = false;
                }
            }
            res.trim_end().to_string()
        })
        .collect::<Vec<_>>()
        .join("\n")
        .trim()
        .to_string()
}

pub fn normalize_words(raw: &str) -> String {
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
        } else if matches!(ch, '.' | '!' | '?' | ',' | ';' | ':' | '\'') && !last_space {
            out.push(' ');
            last_space = true;
        }
    }
    out.trim().to_string()
}

const STOP_WORDS: &[&str] = &[
    "the", "and", "for", "with", "from", "that", "this", "these", "those", "there", "here",
    "are", "was", "were", "been", "being", "have", "has", "had", "does", "did", "done", "not",
    "but", "can", "could", "may", "might", "must", "shall", "should", "will", "would", "what",
    "which", "who", "whom", "whose", "when", "where", "why", "how", "you", "your", "yours",
    "our", "their", "them", "they", "she", "her", "his", "him", "its", "about", "into", "over",
    "under", "out", "also", "too", "just", "please", "very", "get", "got", "let", "same",
    "then", "than", "now", "all", "any", "some", "one", "two", "three", "more", "most", "much",
    "pdf", "file", "doc", "document", "report", "task", "job", "list", "guide", "page", "work",
    "make", "write", "build", "create", "check", "find", "show", "tell", "need", "want",
    "include", "explain", "give", "sent", "send", "book", "put", "take", "use", "using",
];

/// Stem simple English plurals (`desks` -> `desk`, `prices` -> `price`).
fn stem_word(w: &str) -> String {
    if w.len() >= 5 && w.ends_with("ies") {
        format!("{}y", &w[..w.len() - 3])
    } else if w.len() >= 5 && w.ends_with("es") && !w.ends_with("ses") {
        w[..w.len() - 1].to_string()
    } else if w.len() >= 4 && w.ends_with('s') && !w.ends_with("ss") {
        w[..w.len() - 1].to_string()
    } else {
        w.to_string()
    }
}

pub fn content_words(text: &str) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    for raw in normalize_words(text).split_whitespace() {
        if raw.len() < 3 || STOP_WORDS.contains(&raw) {
            continue;
        }
        let stem = stem_word(raw);
        if stem.len() >= 3 && !STOP_WORDS.contains(&stem.as_str()) {
            out.insert(stem);
        }
    }
    out
}

pub fn topic_overlap(text: &str, title: &str, brief: &str) -> usize {
    let msg_words = content_words(text);
    let task_text = format!("{title} {brief}");
    let task_words = content_words(&task_text);
    msg_words.intersection(&task_words).count()
}

fn has_foreign_proper_noun(text: &str, title: &str, brief: &str) -> bool {
    let task_low = format!("{title} {brief}").to_ascii_lowercase();
    for (idx, tok) in text.split_whitespace().enumerate() {
        let clean = tok.trim_matches(|c: char| !c.is_alphanumeric());
        if clean.len() < 3 {
            continue;
        }
        let first_upper = clean.chars().next().map(|c| c.is_ascii_uppercase()).unwrap_or(false);
        if idx > 0 && first_upper {
            let low = clean.to_ascii_lowercase();
            if !STOP_WORDS.contains(&low.as_str()) && !task_low.contains(&low) {
                return true;
            }
        }
    }
    false
}

/// VISION V25 steering overlap gate (`test_a_steer_is_split_by_overlap.py`):
/// - Shares content words with the running job -> `true` (consult steering judge).
/// - Shares nothing -> `false` (`steer_skipped_new_topic`, never reaches judge,
///   stands as its own ask / clarifying question).
/// - Only explicit back-reference amendments (`"make it"`, `"change it"`,
///   `"the same"`) with NO foreign proper noun may reach the judge at overlap 0.
pub fn should_consult_steer_judge(text: &str, title: &str, brief: &str) -> bool {
    if topic_overlap(text, title, brief) > 0 {
        return true;
    }
    if has_foreign_proper_noun(text, title, brief) {
        return false;
    }
    let norm = format!(" {} ", normalize_words(text));
    [
        " make it ",
        " change it ",
        " keep it ",
        " update it ",
        " add to it ",
        " the same ",
        " that one ",
        " this one ",
        " actually i meant ",
    ]
    .iter()
    .any(|p| norm.contains(p))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RedirectIntent {
    pub task_id: i64,
    pub old_title: String,
    pub new_brief: String,
}

/// Detect explicit redirect phrasing (`"cancel that and ..."`, `"stop that and ..."`,
/// `"scrap that, ..."`, `"forget that, ..."`, `"switch to ..."`, `"redirect to ..."`,
/// or `"instead, ..."` with zero overlap on the running job).
pub fn classify_redirect(text: &str, active: &[TaskRow]) -> Option<RedirectIntent> {
    if active.is_empty() {
        return None;
    }
    let trimmed = text.trim();
    let low = trimmed.to_ascii_lowercase();
    let prefixes = [
        "cancel that and ",
        "stop that and ",
        "cancel it and ",
        "stop it and ",
        "cancel this and ",
        "stop this and ",
        "drop that and ",
        "drop it and ",
        "scrap that and ",
        "scrap that, ",
        "scrap that: ",
        "forget that and ",
        "forget that, ",
        "never mind that, ",
        "never mind that and ",
        "never mind, ",
        "nvm, ",
        "switch to ",
        "redirect to ",
        "instead of that, ",
        "instead of that ",
    ];
    let mut matched_new = None;
    let mut allow_overlap = true;
    for p in prefixes {
        if low.starts_with(p) {
            let rest = trimmed[p.len()..].trim();
            if !rest.is_empty() {
                matched_new = Some(rest.to_string());
            }
            break;
        }
    }
    if matched_new.is_none() {
        for p in ["instead, ", "instead do "] {
            if low.starts_with(p) {
                let rest = trimmed[p.len()..].trim();
                if !rest.is_empty() {
                    matched_new = Some(rest.to_string());
                    allow_overlap = false;
                }
                break;
            }
        }
    }
    let new_brief = matched_new?;
    let target = active.last()?;
    if !allow_overlap && topic_overlap(&new_brief, &target.title, &target.brief) > 0 {
        return None;
    }
    Some(RedirectIntent {
        task_id: target.id,
        old_title: target.title.clone(),
        new_brief,
    })
}

pub fn is_what_can_you_do(text: &str) -> bool {
    let norm = normalize_words(text);
    matches!(
        norm.as_str(),
        "what can you do"
            | "what do you do"
            | "what else can you do"
            | "what are you able to do"
            | "how can you help"
            | "how can you help me"
            | "who are you"
            | "what are your capabilities"
            | "what can i ask"
            | "what can i ask you"
    )
}

pub fn is_status_ask(text: &str) -> bool {
    let norm = normalize_words(text);
    matches!(
        norm.as_str(),
        "status"
            | "check status"
            | "show status"
            | "job status"
            | "task status"
            | "whats running"
            | "what s running"
            | "what is running"
            | "whats going on"
            | "what is going on"
            | "running tasks"
            | "running jobs"
            | "list running"
            | "list running tasks"
            | "list running jobs"
            | "show running"
            | "show running tasks"
            | "show running jobs"
            | "what tasks are running"
            | "what jobs are running"
            | "are any tasks running"
            | "are any jobs running"
            | "any tasks running"
            | "any jobs running"
    )
}

pub fn is_doc_followup(text: &str) -> bool {
    let norm = format!(" {} ", normalize_words(text));
    [
        " the doc ",
        " that doc ",
        " the document ",
        " that document ",
        " the pdf ",
        " that pdf ",
        " the report ",
        " that report ",
        " the file ",
        " that file ",
        " in it ",
        " from it ",
        " it says ",
        " it say ",
        " that table ",
        " the summary ",
        " you just sent ",
        " you sent ",
        " just delivered ",
        " the memo ",
        " that memo ",
        " the guide ",
        " that guide ",
    ]
    .iter()
    .any(|p| norm.contains(p))
}

#[derive(Debug, Clone, PartialEq)]
pub enum ResumeMatch {
    Task(TaskRow),
    Ambiguous(Vec<TaskRow>),
}

pub fn is_resume_ask(text: &str, parked: &[TaskRow]) -> Option<ResumeMatch> {
    if parked.is_empty() {
        return None;
    }
    let norm = normalize_words(text);
    if matches!(
        norm.as_str(),
        "resume" | "resume it" | "resume that" | "continue" | "continue it" | "unpark" | "unpark it"
    ) {
        return if parked.len() == 1 {
            Some(ResumeMatch::Task(parked[0].clone()))
        } else {
            Some(ResumeMatch::Ambiguous(parked.to_vec()))
        };
    }
    for prefix in ["resume ", "continue ", "unpark ", "restart "] {
        if let Some(rest) = norm.strip_prefix(prefix) {
            let target = rest
                .strip_prefix("the ")
                .unwrap_or(rest)
                .trim_end_matches(" task")
                .trim_end_matches(" job")
                .trim();
            if target.is_empty() {
                continue;
            }
            let matches: Vec<TaskRow> = parked
                .iter()
                .filter(|t| {
                    let tl = normalize_words(&t.title);
                    tl.contains(target) || topic_overlap(target, &t.title, &t.brief) > 0
                })
                .cloned()
                .collect();
            if matches.len() == 1 {
                return Some(ResumeMatch::Task(matches[0].clone()));
            }
            if matches.len() > 1 {
                return Some(ResumeMatch::Ambiguous(matches));
            }
        }
    }
    None
}

/// Build a safe quoted OR FTS5 query matching `backend/stick/docanswer.py::fts_query`.
pub fn fts_query_from_text(text: &str) -> String {
    let mut terms: Vec<String> = Vec::new();
    for w in content_words(text).into_iter().take(8) {
        terms.push(format!("\"{}\"", w.replace('"', "")));
    }
    for tok in text.split_whitespace() {
        let digits: String = tok.chars().filter(|c| c.is_ascii_digit()).collect();
        if digits.len() >= 3 {
            let term = format!("\"{digits}\"");
            if !terms.contains(&term) {
                terms.push(term);
            }
        }
    }
    terms.join(" OR ")
}

/// Format active jobs truthfully by name, one line each (VISION V21, V23, V27).
/// A parked job is NEVER described as running.
pub fn format_jobs_status(store: &dyn Store) -> String {
    let running = store.tasks_by_status("running").unwrap_or_default();
    let parked = store.tasks_by_status("parked").unwrap_or_default();
    let blocked = store.tasks_by_status("blocked").unwrap_or_default();
    let waiting = store.tasks_by_status("waiting").unwrap_or_default();
    let stuck = store.tasks_by_status("stuck").unwrap_or_default();

    let mut lines = Vec::new();
    for t in &running {
        lines.push(format!("Running: {}", t.title));
    }
    for t in &parked {
        let cause = t
            .result
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("paused");
        lines.push(format!("Parked (paused): {} — {}", t.title, first_clause(cause)));
    }
    for t in &blocked {
        let cause = t
            .result
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("missing access or input");
        lines.push(format!("Blocked: {} — {}", t.title, first_clause(cause)));
    }
    for t in &waiting {
        let cause = t
            .result
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("waiting for a free slot");
        lines.push(format!("Waiting: {} — {}", t.title, first_clause(cause)));
    }
    for t in &stuck {
        let cause = t
            .result
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("no progress");
        lines.push(format!("Stuck: {} — {}", t.title, first_clause(cause)));
    }
    if lines.is_empty() {
        "Nothing is running right now.".to_string()
    } else {
        lines.join("\n")
    }
}

pub fn first_clause(s: &str) -> String {
    let one = s.lines().next().unwrap_or(s).trim();
    if one.chars().count() > 140 {
        let mut cut: String = one.chars().take(137).collect();
        cut.push_str("...");
        cut
    } else {
        one.to_string()
    }
}

/// Non-backtracking glob matcher supporting `*` and `?` (case-insensitive ASCII).
pub fn glob_matches(pattern: &str, text: &str) -> bool {
    let p: Vec<char> = pattern.to_ascii_lowercase().chars().collect();
    let t: Vec<char> = text.to_ascii_lowercase().chars().collect();
    let (mut pi, mut ti) = (0usize, 0usize);
    let mut star_idx: Option<usize> = None;
    let mut match_idx = 0usize;
    while ti < t.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == t[ti]) {
            pi += 1;
            ti += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star_idx = Some(pi);
            match_idx = ti;
            pi += 1;
        } else if let Some(si) = star_idx {
            pi = si + 1;
            match_idx += 1;
            ti = match_idx;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

/// Derive a clean short title from a brief when none is given.
pub fn derive_title(brief: &str) -> String {
    let cleaned = brief.split_whitespace().collect::<Vec<_>>().join(" ");
    let words: Vec<&str> = cleaned.split_whitespace().take(6).collect();
    if words.is_empty() {
        "Background task".to_string()
    } else {
        let mut s = words.join(" ");
        if s.len() > 60 {
            s = s.chars().take(57).collect::<String>() + "...";
        }
        s
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounce_rules_match_vision_v12_v13_v15_v16() {
        assert_eq!(needs_bounce(""), Some(BounceReason::Empty));
        assert_eq!(needs_bounce("(empty)"), Some(BounceReason::Empty));
        assert_eq!(needs_bounce("👍"), Some(BounceReason::EmptyOrEmoji));
        assert_eq!(needs_bounce("Done"), Some(BounceReason::BareAck));
        assert_eq!(needs_bounce("Done!"), Some(BounceReason::BareAck));
        assert_eq!(needs_bounce("on it"), Some(BounceReason::BareAck));
        assert_eq!(
            needs_bounce("I will check that for you right away."),
            Some(BounceReason::PromiseOnly)
        );
        // Clarifying questions are NEVER bounced.
        assert_eq!(
            needs_bounce("Which date do you want, the 14th or the 21st?"),
            None
        );
        assert_eq!(needs_bounce("Which one: the pdf or the doc?"), None);
        // Real results pass.
        assert_eq!(needs_bounce("The total is 420."), None);
        assert_eq!(needs_bounce("I stopped the research task."), None);
        assert_eq!(
            needs_bounce("Couldn't find the invoice because access was denied."),
            None
        );
        // Long prose (> 30 words) with no figure/action/promise is NEVER bounced.
        let long_prose = "When comparing these options, the right approach depends heavily on how your workflow evolves over time, because simplicity early on reduces maintenance burden while keeping every alternative clearly documented for future reference and review across projects.";
        assert!(long_prose.split_whitespace().count() > 30);
        assert_eq!(needs_bounce(long_prose), None);
    }

    #[test]
    fn steer_overlap_gate_splits_related_and_unrelated() {
        let title = "Compare standing desk prices";
        let brief = "compare prices of the three standing desks I sent";
        assert!(!should_consult_steer_judge(
            "find me a plumber in kothrud",
            title,
            brief
        ));
        assert!(!should_consult_steer_judge(
            "book me a table on Friday night",
            title,
            brief
        ));
        assert!(should_consult_steer_judge(
            "compare the desks in pune too",
            title,
            brief
        ));
        assert!(should_consult_steer_judge(
            "also check what the same desks cost in euros",
            title,
            brief
        ));
        assert!(!should_consult_steer_judge(
            "also explain how UPI payments work in India as a PDF",
            "Notion vs Obsidian comparison PDF",
            "compare notion and obsidian for notes"
        ));
        assert!(should_consult_steer_judge(
            "also include obsidian pricing in it",
            "Notion vs Obsidian comparison PDF",
            "compare notion and obsidian for notes"
        ));
    }

    #[test]
    fn repeat_guard_warns_second_blocks_third_and_allows_error_retry() {
        let mut g = RepeatGuard::new();
        assert_eq!(
            g.check_before_call("write_file", r#"{"b":2,"a":1}"#),
            RepeatVerdict::Allow
        );
        // Failed call does not count as already ran.
        g.record_outcome("write_file", r#"{"b":2,"a":1}"#, false);
        assert_eq!(
            g.check_before_call("write_file", r#"{"a":1,"b":2}"#),
            RepeatVerdict::Allow
        );
        // Succeeded call locks duplicates.
        g.record_outcome("write_file", r#"{"a":1,"b":2}"#, true);
        match g.check_before_call("write_file", r#"{"b":2,"a":1}"#) {
            RepeatVerdict::AlreadyRan(msg) => assert!(msg.contains("already ran")),
            other => panic!("expected AlreadyRan, got {other:?}"),
        }
        match g.check_before_call("write_file", r#"{"a":1,"b":2}"#) {
            RepeatVerdict::Block(msg) => assert_eq!(msg, "Repeated call blocked."),
            other => panic!("expected Block, got {other:?}"),
        }
        assert!(g.repeat_broken);
        // Different arguments run fine.
        assert_eq!(
            g.check_before_call("write_file", r#"{"a":2,"b":2}"#),
            RepeatVerdict::Allow
        );
    }

    #[test]
    fn model_wrappers_direction_marks_and_third_person_never_reach_him() {
        let out = clean_visible(
            "<untrusted id=\"a>b\">The page says hi.</untrusted>\nThe user's flight is at nine\u{202e}.",
            Path::new("/data"),
            &|_| false,
        );
        assert_eq!(out, "The page says hi.\nYour flight is at nine\\u202e.");
    }

    #[test]
    fn clean_visible_scrubs_owned_ids_and_keeps_unowned() {
        let owned = |n: i64| n == 34;
        assert_eq!(
            clean_visible("Task #12 finished.", Path::new("/tmp/data"), &owned),
            "your task finished."
        );
        assert_eq!(
            clean_visible(
                "Order #4471, done (#34) at /tmp/data/out/w34/r.md",
                Path::new("/tmp/data"),
                &owned
            ),
            "Order #4471, done at out/w34/r.md"
        );
    }

    #[test]
    fn glob_matches_patterns() {
        assert!(glob_matches("web_*", "web_search"));
        assert!(glob_matches("*_file", "write_file"));
        assert!(glob_matches("read_?ile", "read_file"));
        assert!(!glob_matches("web_*", "write_file"));
    }
}
