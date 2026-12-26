//! Grounding, pinned 17-guard evidence chain, plain condition reports,
//! result-word gates, tentative-fact trust tracking, likeliest-reading order
//! handling, and memory/decision extraction helpers (VISION V36–V50).

use crate::figures;
use crate::lookup;
use crate::sources::{self, SourceLedger};
use std::collections::HashSet;
use std::path::Path;

/// Pinned guard order matching `backend/tests/test_the_chain_order_is_a_rule.py`
/// plus `unchecked_absence` from `_ref/honesty` (VISION V40, #434).
pub const EVIDENCE_ORDER: [&str; 18] = [
    "injected",
    "check_back_promise",
    "reminder_claim",
    "flight_origin",
    "running_names",
    "unchecked_absence",
    "verify_line",
    "unread_pages",
    "unheld_sources",
    "page_absence",
    "unverified_limits",
    "stripped_aggregates",
    "unearned_counts",
    "expired_offers",
    "price_asof",
    "rule_clash",
    "figure_correction",
    "sources_footer",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EvidenceWhere {
    Front,
    Delegated,
}

#[derive(Debug, Clone, Default)]
pub struct TurnEvidence {
    pub fetched_ok: bool,
    pub fetched_hosts: Vec<String>,
    pub unusable_pages: Vec<(String, String)>, // (url, reason)
    pub searched: bool,
    pub read_urls: Vec<String>,
    pub page_texts: Vec<String>,
    pub source_ledger: SourceLedger,
    pub user_text: String,
    pub reminders_recorded: usize,
    pub schedules_recorded: usize,
    pub counts_available: usize,
    pub running_titles: Vec<String>,
    pub delivered_confirmed: bool,
    pub saved_confirmed: bool,
    pub completed_confirmed: bool,
    pub reachable_confirmed: bool,
    pub checked_confirmed: bool,
    pub later_confirmed: bool,
    pub failed_reads: Vec<(String, String)>, // (subject, reason)
    pub sent_channels: Vec<String>,
    pub files_written: bool,
    /// Where a file named in the reply may already be from an earlier turn.
    pub data_dir: Option<std::path::PathBuf>,
}

impl TurnEvidence {
    /// A link the model was shown is not one it made up.
    pub fn saw(&mut self, text: &str) {
        self.read_urls.extend(sources::extract_urls(text));
    }

    /// Records what one tool call did, so the guards judge the reply against it.
    pub fn observe(&mut self, tool: &str, args: &serde_json::Value, ok: bool, out: &str) {
        self.saw(out);
        let url = args.get("url").and_then(serde_json::Value::as_str).unwrap_or("");
        if tool == "web_fetch" && !url.is_empty() {
            let host = host_of(url);
            if ok {
                self.read_urls.push(url.to_string());
                self.source_ledger.note(url, "", "web_fetch");
                self.unusable_pages.retain(|(u, _)| host_of(u) != host);
                if !self.fetched_hosts.contains(&host) {
                    self.fetched_hosts.push(host);
                }
            } else if !self.fetched_hosts.contains(&host) {
                let why: String = out.lines().next().unwrap_or("").chars().take(120).collect();
                self.unusable_pages.push((url.to_string(), why));
            }
        }
        if let Some(subject) = unchecked_subject(tool) {
            let low = out.trim().to_ascii_lowercase();
            let refused = !ok || low.starts_with("google is not connected");
            if refused {
                let why = if low.starts_with("google is not connected") {
                    "Google is not connected".to_string()
                } else {
                    out.split(['.', ';', ':'])
                        .next()
                        .unwrap_or("")
                        .trim()
                        .chars()
                        .take(120)
                        .collect()
                };
                self.failed_reads.retain(|(s, _)| s != subject);
                self.failed_reads.push((subject.to_string(), why));
            } else {
                self.failed_reads.retain(|(s, _)| s != subject);
            }
        }
        if !ok {
            return;
        }
        self.counts_available += 1;
        self.checked_confirmed = true;
        if matches!(
            tool,
            "write_file"
                | "edit_file"
                | "append_file"
                | "apply_patch"
                | "code_patch"
                | "edit_set"
                | "pdf"
                | "spreadsheet"
                | "slides"
                | "edit_document"
                | "shell"
                | "execute_code"
                | "edit_code"
                | "edit_code_set"
                | "export_patch"
                | "restore_file"
                | "sheet_create"
                | "sheet_update"
                | "expense_sheet"
                | "docs_create"
                | "drive_read"
                | "memory_export"
                | "image_generate"
                | "mail_attachment"
                | "send_download"
        ) {
            self.files_written = true;
        }
        match tool {
            "send_person" if out.starts_with("Sent to ") => {
                self.delivered_confirmed = true;
                if !self.sent_channels.iter().any(|c| c == "telegram") {
                    self.sent_channels.push("telegram".to_string());
                }
            }
            "mail_send"
                if out.starts_with("Email sent to ")
                    || (out.starts_with("Draft ") && out.contains(" sent ")) =>
            {
                self.delivered_confirmed = true;
                if !self.sent_channels.iter().any(|c| c == "gmail") {
                    self.sent_channels.push("gmail".to_string());
                }
            }
            "mailbox_send" if out.starts_with("Email sent from ") => {
                self.delivered_confirmed = true;
                if !self.sent_channels.iter().any(|c| c == "mailbox") {
                    self.sent_channels.push("mailbox".to_string());
                }
            }
            "web_fetch" | "web_research" => {
                self.fetched_ok = true;
                self.searched |= tool == "web_research";
                self.page_texts.push(out.to_string());
            }
            "web_search" => self.searched = true,
            "set_reminder" | "schedule_task" | "schedule_job" | "manage_schedule"
            | "watch_add" => self.scheduled(),
            "list_reminders" | "list_schedules" | "watch_list" if !out.starts_with("No ") => {
                self.scheduled()
            }
            "delegate_task" | "start_command" => self.later_confirmed = true,
            _ => {}
        }
    }

    fn scheduled(&mut self) {
        self.reminders_recorded += 1;
        self.schedules_recorded += 1;
    }
}

fn host_of(url: &str) -> String {
    let rest = url
        .trim()
        .strip_prefix("https://")
        .or_else(|| url.trim().strip_prefix("http://"))
        .unwrap_or(url.trim());
    rest.split('/')
        .next()
        .unwrap_or("")
        .split('?')
        .next()
        .unwrap_or("")
        .trim_start_matches("www.")
        .to_ascii_lowercase()
}

/// Run the full 17-guard evidence chain on `reply` in pinned `EVIDENCE_ORDER`.
pub fn run_evidence_chain(reply: &str, ev: &TurnEvidence, where_: EvidenceWhere) -> String {
    run_evidence_chain_with_order(reply, ev, where_, &EVIDENCE_ORDER)
        .map(|(out, _)| out)
        .unwrap_or_else(|_| reply.to_string())
}

/// Run the chain using an explicit `order` slice, refusing if any required guard
/// is missing from `order` (names the missing guard in the error message).
pub fn run_evidence_chain_with_order(
    reply: &str,
    ev: &TurnEvidence,
    where_: EvidenceWhere,
    order: &[&str],
) -> Result<(String, Vec<&'static str>), String> {
    for &required in &EVIDENCE_ORDER {
        if !order.contains(&required) {
            return Err(format!(
                "evidence guard '{required}' is missing from the declared chain order"
            ));
        }
    }
    let mut text = reply.to_string();
    let mut trace = Vec::new();
    for &guard in order {
        let name = EVIDENCE_ORDER
            .iter()
            .copied()
            .find(|&g| g == guard)
            .ok_or_else(|| format!("unknown evidence guard '{guard}'"))?;
        text = apply_guard(name, &text, ev, where_);
        trace.push(name);
    }
    Ok((text, trace))
}

fn apply_guard(name: &str, input: &str, ev: &TurnEvidence, where_: EvidenceWhere) -> String {
    match name {
        "injected" => guard_injected(input),
        "check_back_promise" => guard_check_back_promise(input, ev),
        "reminder_claim" => guard_reminder_claim(input, ev),
        "flight_origin" => input.to_string(),
        "running_names" => guard_running_names(input, ev),
        "unchecked_absence" => guard_unchecked_absence(input, ev),
        "verify_line" => guard_verify_line(input, ev, where_),
        "unread_pages" => guard_unread_pages(input, ev),
        "unheld_sources" => guard_unheld_sources(input, ev),
        "page_absence" => guard_page_absence(input, ev),
        "unverified_limits" => lookup::back_claims(input, ev.fetched_ok, ev.searched, &ev.user_text),
        "stripped_aggregates" => input.to_string(),
        "unearned_counts" => guard_unearned_counts(input, ev),
        "expired_offers" => input.to_string(),
        "price_asof" => input.to_string(),
        "rule_clash" => guard_rule_clash(input, ev, where_),
        "figure_correction" => guard_figure_correction(input, ev),
        "sources_footer" => sources::apply(input, &ev.source_ledger),
        _ => input.to_string(),
    }
}

fn guard_injected(text: &str) -> String {
    let mut out = text.to_string();
    for tag in [
        "<system>",
        "</system>",
        "<|im_start|>",
        "<|im_end|>",
        "[INST]",
        "[/INST]",
    ] {
        out = out.replace(tag, "");
    }
    out.trim().to_string()
}

fn guard_check_back_promise(text: &str, ev: &TurnEvidence) -> String {
    if ev.schedules_recorded > 0 || ev.later_confirmed {
        return text.to_string();
    }
    let low = text.to_ascii_lowercase();
    if low.contains("i'll check back later") || low.contains("i will check back later") {
        return format!(
            "{} (No recurring check was scheduled for this.)",
            text.trim_end_matches('.')
        );
    }
    text.to_string()
}

fn guard_reminder_claim(text: &str, ev: &TurnEvidence) -> String {
    if ev.reminders_recorded > 0 {
        return text.to_string();
    }
    let mut out = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        let low = s.to_ascii_lowercase();
        let falsely_claims = [
            "i've set a reminder",
            "i have set a reminder",
            "reminder is set",
            "reminder has been set",
        ]
        .iter()
        .any(|p| low.contains(p));
        if falsely_claims {
            out.push((
                "No reminder was recorded in the store on this turn.".to_string(),
                sep,
            ));
        } else {
            out.push((s, sep));
        }
    }
    out.into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string()
}

fn guard_running_names(text: &str, ev: &TurnEvidence) -> String {
    if ev.running_titles.is_empty() {
        let low = text.to_ascii_lowercase();
        if low.contains("is still running") && !low.contains("nothing is still running") {
            return format!(
                "{} (No job is currently marked running.)",
                text.trim_end()
            );
        }
    }
    text.to_string()
}

pub fn unchecked_subject(tool: &str) -> Option<&'static str> {
    match tool {
        "calendar_list" | "calendar_freebusy" => Some("calendar"),
        "mail_search" | "mail_read" | "mail_list" | "mailbox_search" | "mailbox_read" => {
            Some("mail")
        }
        "drive_list" | "drive_search" | "drive_read" | "docs_read" | "docs_structure"
        | "sheet_read" => Some("drive"),
        _ => None,
    }
}

fn claims_empty_subject(subject: &str, sentence: &str) -> bool {
    static CAL: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static MAIL: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static DRIVE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let re = match subject {
        "calendar" => CAL.get_or_init(|| {
            regex::Regex::new(
                r"(?i)\b(?:no|not\s+any|zero)\s+(?:[\w'-]+\s+){0,2}(?:events?|meetings?|appointments?|entry|entries|bookings?)\b|\bnone\s+of\s+(?:the\s+|your\s+|my\s+)?(?:events?|meetings?|appointments?)\b|\b(?:don'?t|do\s+not|doesn'?t|does\s+not|didn'?t|did\s+not|couldn'?t|could\s+not|can'?t|cannot)\s+(?:currently\s+)?(?:have|find|see|show|spot)\s+any\s+(?:[\w'-]+\s+){0,2}(?:events?|meetings?|appointments?)\b|\bnothing\s+(?:[\w'-]+\s+){0,2}(?:in|on|from)\s+(?:your\s+|the\s+|my\s+)?(?:calendar|schedule|diary|agenda)\b|\b(?:calendar|schedule|diary|agenda)(?:'s|\s+is|\s+looks|\s+seems|\s+appears(?:\s+to\s+be)?)\s+(?:\w+ly\s+|all\s+|wide\s+)?(?:clear|empty|free|open|blank)\b|\bnothing\s+(?:is\s+|else\s+)?(?:scheduled|planned|booked)\b|\byou(?:'re|\s+are)\s+(?:\w+ly\s+|all\s+|wide\s+)?free\b",
            )
            .unwrap()
        }),
        "mail" => MAIL.get_or_init(|| {
            regex::Regex::new(
                r"(?i)\b(?:no|not\s+any|zero)\s+(?:[\w'-]+\s+){0,2}(?:e-?mails?|mails?|messages?)\b|\b(?:don'?t|do\s+not|doesn'?t|does\s+not|didn'?t|did\s+not|couldn'?t|could\s+not|can'?t|cannot)\s+(?:currently\s+)?(?:have|find|see|show|spot)\s+any\s+(?:[\w'-]+\s+){0,2}(?:e-?mails?|mails?|messages?)\b|\bnothing\s+(?:[\w'-]+\s+){0,2}(?:in|on|from)\s+(?:your\s+|the\s+|my\s+)?(?:inbox|mail|mailbox|e-?mail)\b|\b(?:inbox|mail|mailbox|e-?mail)(?:'s|\s+is|\s+looks|\s+seems|\s+appears(?:\s+to\s+be)?)\s+(?:\w+ly\s+|all\s+|wide\s+)?(?:clear|empty|blank)\b",
            )
            .unwrap()
        }),
        "drive" => DRIVE.get_or_init(|| {
            regex::Regex::new(
                r"(?i)\b(?:no|not\s+any|zero)\s+(?:[\w'-]+\s+){0,2}(?:files?|documents?|docs?|folders?|spreadsheets?|sheets?)\b|\b(?:don'?t|do\s+not|doesn'?t|does\s+not|didn'?t|did\s+not|couldn'?t|could\s+not|can'?t|cannot)\s+(?:currently\s+)?(?:have|find|see|show|spot)\s+any\s+(?:[\w'-]+\s+){0,2}(?:files?|documents?|docs?|folders?|spreadsheets?|sheets?)\b|\bnothing\s+(?:[\w'-]+\s+){0,2}(?:in|on|from)\s+(?:your\s+|the\s+|my\s+)?drive\b|\bdrive(?:'s|\s+is|\s+looks|\s+seems|\s+appears(?:\s+to\s+be)?)\s+(?:\w+ly\s+|all\s+|wide\s+)?(?:clear|empty|blank)\b",
            )
            .unwrap()
        }),
        _ => return false,
    };
    if !re.is_match(sentence) {
        return false;
    }
    // Avoid withdrawing "you are free to ask" (not a calendar emptiness claim).
    if subject == "calendar" {
        let low = sentence.to_ascii_lowercase();
        if (low.contains("you are free to ") || low.contains("you're free to "))
            && !low.contains("calendar")
            && !low.contains("event")
            && !low.contains("meeting")
            && !low.contains("scheduled")
        {
            return false;
        }
    }
    true
}

/// Withdraw sentences claiming calendar/mail/drive is empty when that subject's
/// read failed on this turn (#434).
fn guard_unchecked_absence(text: &str, ev: &TurnEvidence) -> String {
    if ev.failed_reads.is_empty() {
        return text.to_string();
    }
    let mut cur = text.to_string();
    for (subject, why) in &ev.failed_reads {
        let mut kept = Vec::new();
        let mut dropped = false;
        for (s, sep) in lookup::split_sentences_with_seps(&cur) {
            if !s.trim().is_empty() && claims_empty_subject(subject, &s) {
                dropped = true;
            } else {
                kept.push((s, sep));
            }
        }
        if !dropped {
            continue;
        }
        let what = match subject.as_str() {
            "calendar" => "your calendar",
            "mail" => "your mail",
            "drive" => "your drive",
            other => other,
        };
        let why_clean = why.trim().trim_end_matches(['.', ';', ':']);
        let note = if why_clean.is_empty() {
            format!("I couldn't check {what}.")
        } else {
            format!("I couldn't check {what}; {why_clean}.")
        };
        let mut rest = kept
            .into_iter()
            .map(|(s, sp)| format!("{s}{sp}"))
            .collect::<String>()
            .trim()
            .to_string();
        if !rest.contains(&note) {
            rest = if rest.is_empty() {
                note
            } else {
                format!("{rest}\n\n{note}")
            };
        }
        cur = rest;
    }
    cur
}

/// Channels named via verb (`emailed`, `texted`) or preposition (`on WhatsApp`, `by email`).
/// Bare nouns like `"sent Ana the text"` return empty.
pub fn channels_named(sentence: &str) -> Vec<&'static str> {
    static AFTER: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static VERB: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let after_re = AFTER.get_or_init(|| {
        regex::Regex::new(r"(?i)\b(?:on|by|via|through)\s+(?:the\s+)?(whatsapp|telegram|gmail|e-?mail|mail|sms|texts?)\b").unwrap()
    });
    let verb_re = VERB.get_or_init(|| {
        regex::Regex::new(r"(?i)\b(e-?mailed|mailed|texted)\b").unwrap()
    });
    let mut out = Vec::new();
    let mut push_fam = |raw: &str| {
        let low = raw.to_ascii_lowercase().replace('-', "");
        let fam: &[&'static str] = match low.as_str() {
            "whatsapp" => &["whatsapp"],
            "telegram" => &["telegram"],
            "gmail" => &["gmail"],
            "email" | "emailed" | "emails" | "mail" | "mailed" | "mails" => &["gmail", "mailbox"],
            "sms" | "text" | "texts" | "texted" => &["sms"],
            _ => &[],
        };
        for &c in fam {
            if !out.contains(&c) {
                out.push(c);
            }
        }
    };
    for cap in verb_re.captures_iter(sentence) {
        push_fam(&cap[1]);
    }
    for cap in after_re.captures_iter(sentence) {
        push_fam(&cap[1]);
    }
    out
}

pub fn channel_backs(sentence: &str, channels: &[String]) -> bool {
    let named = channels_named(sentence);
    if named.is_empty() {
        return true;
    }
    named.iter().any(|n| channels.iter().any(|c| c == n))
}

/// Whether the file a claim ends on is in his folder already.
fn file_is_there(claim: &str, data_dir: Option<&Path>) -> bool {
    let Some(dir) = data_dir else { return false };
    let name = claim
        .rsplit([' ', '`', '"', '\'', '\n'])
        .next()
        .unwrap_or("");
    !name.is_empty()
        && ["", "out", "downloads"]
            .iter()
            .any(|sub| dir.join(sub).join(name).is_file())
}

/// Withdraw unbacked "I put it in foo.pdf" claims (#62) and wrong-channel send claims (#301).
pub fn verify_file_and_channel_claims(text: &str, ev: &TurnEvidence) -> String {
    static FILE_PUT: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static MSG_CLAIM: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let file_put_re = FILE_PUT.get_or_init(|| {
        regex::Regex::new(
            r#"(?i)\b(?:i(?:'ve| have)\s+(?:just\s+|now\s+|also\s+)?(?:put|saved|written|compiled|exported|packaged|gathered|collected)|i\s+(?:just\s+|also\s+)?(?:saved|wrote|compiled|exported|packaged))\b[^.!?]{0,60}\b(?:in|into|to|as)\s+(?:a\s+file\s+(?:called|named)\s+)?[`"']?[\w./-]*[\w-]\.(?:pdf|docx?|xlsx?|pptx?|csv|zip|txt|md|png|jpe?g|html|json)\b"#,
        )
        .unwrap()
    });
    let msg_claim_re = MSG_CLAIM.get_or_init(|| {
        regex::Regex::new(r"(?i)\b(?:i(?:'ve| have)\s+(?:just\s+|already\s+)?(?:sent|e-?mailed|mailed|texted|messaged)|(?:sent|e-?mailed|mailed|texted|messaged)\s+(?:it|that|them|him|her|a\s+message))\b").unwrap()
    });
    let mut out = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        let unbacked_file = !ev.files_written
            && file_put_re
                .find(&s)
                .is_some_and(|m| !file_is_there(m.as_str(), ev.data_dir.as_deref()));
        if unbacked_file {
            out.push((
                "No file was written: nothing in this run saved one. Say the word and I will build it.".to_string(),
                sep,
            ));
            continue;
        }
        if msg_claim_re.is_match(&s) {
            let named = channels_named(&s);
            if !named.is_empty() && !channel_backs(&s, &ev.sent_channels) {
                out.push((
                    "Nothing was sent on that channel - the send did not go through.".to_string(),
                    sep,
                ));
                continue;
            }
        }
        out.push((s, sep));
    }
    out.into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string()
}

fn guard_verify_line(text: &str, ev: &TurnEvidence, where_: EvidenceWhere) -> String {
    match where_ {
        EvidenceWhere::Delegated => {
            // VISION V45: delegated answers carry NO "I checked" / "Checked against:" marker.
            let mut kept = Vec::new();
            for line in text.lines() {
                let low = line.trim().to_ascii_lowercase();
                if low.starts_with("checked against:") {
                    continue;
                }
                let cleaned = line
                    .replace("I checked: ", "")
                    .replace("I checked and ", "")
                    .replace("I checked ", "");
                kept.push(cleaned);
            }
            kept.join("\n").trim().to_string()
        }
        EvidenceWhere::Front => {
            if !ev.fetched_ok || ev.fetched_hosts.is_empty() {
                return text.to_string();
            }
            let marker = format!("Checked against: {} (read this turn).", ev.fetched_hosts.join(", "));
            if text.contains("Checked against:") {
                text.to_string()
            } else {
                format!("{}\n\n{marker}", text.trim_end())
            }
        }
    }
}

/// VISION V41: a sentence crediting a page whose fetch came back unusable is
/// removed, and the address + reason are named instead.
fn guard_unread_pages(text: &str, ev: &TurnEvidence) -> String {
    if ev.unusable_pages.is_empty() {
        return text.to_string();
    }
    let bad_hosts: Vec<(String, String, String)> = ev
        .unusable_pages
        .iter()
        .map(|(u, r)| (u.clone(), host_of(u), r.clone()))
        .collect();
    let mut kept = Vec::new();
    let mut notes = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        if s.trim_start().starts_with("Checked against:") {
            kept.push((s, sep));
            continue;
        }
        let low = s.to_ascii_lowercase();
        let hit = bad_hosts.iter().find(|(url, host, _)| {
            low.contains(&url.to_ascii_lowercase()) || (!host.is_empty() && low.contains(host))
        });
        if let Some((url, _, reason)) = hit {
            let r = if reason.is_empty() {
                "the fetch came back unusable"
            } else {
                reason.as_str()
            };
            let note = format!("Could not read {url} ({r}).");
            if !notes.contains(&note) {
                notes.push(note);
            }
        } else {
            kept.push((s, sep));
        }
    }
    let mut out = kept
        .into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string();
    for n in notes {
        if out.is_empty() {
            out = n;
        } else {
            out.push(' ');
            out.push_str(&n);
        }
    }
    out
}

fn guard_unheld_sources(text: &str, ev: &TurnEvidence) -> String {
    let read_hosts: HashSet<String> = ev
        .read_urls
        .iter()
        .chain(ev.source_ledger.pages.iter().map(|e| &e.url))
        .map(|u| host_of(u))
        .filter(|h| !h.is_empty())
        .collect();
    let mut out = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        if s.trim_start().starts_with("Checked against:") || s.trim_start().starts_with("Could not read ") {
            out.push((s, sep));
            continue;
        }
        let urls = sources::extract_urls(&s);
        let unheld = urls.iter().find(|u| {
            let h = host_of(u);
            !h.is_empty() && !read_hosts.contains(&h)
        });
        if let Some(u) = unheld {
            let host = host_of(u);
            if let Some(line) =
                lookup::compose_state("misattributed", &host, None, None, Some(u), "", None)
            {
                out.push((line, sep));
                continue;
            }
        }
        out.push((s, sep));
    }
    out.into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string()
}

fn guard_page_absence(text: &str, ev: &TurnEvidence) -> String {
    if ev.fetched_ok && !ev.read_urls.is_empty() {
        return text.to_string();
    }
    let mut out = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        let low = s.to_ascii_lowercase();
        let claims_absence = [
            "the page doesn't mention",
            "the page does not mention",
            "does not list",
            "doesn't list",
            "no mention of",
        ]
        .iter()
        .any(|p| low.contains(p));
        if claims_absence {
            let subject = sources::extract_urls(&s)
                .into_iter()
                .next()
                .unwrap_or_else(|| "that page".to_string());
            if let Some(line) =
                lookup::compose_state("absence-unchecked", &subject, None, None, None, "", None)
            {
                out.push((line, sep));
                continue;
            }
        }
        out.push((s, sep));
    }
    out.into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string()
}

fn guard_unearned_counts(text: &str, ev: &TurnEvidence) -> String {
    if ev.counts_available > 0 {
        return text.to_string();
    }
    let mut out = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        if !lookup::points_at_run(&s) || lookup::cites_refusals(&s) {
            out.push((s, sep));
            continue;
        }
        let low = s.to_ascii_lowercase();
        let has_count_word = [
            "results", "items", "matches", "entries", "rows", "pages", "records", "listings",
        ]
        .iter()
        .any(|w| low.contains(w));
        let has_digit = s.chars().any(|c| c.is_ascii_digit());
        if has_count_word && has_digit && !ev.fetched_ok && !ev.searched {
            out.push((
                format!(
                    "{} (Count not backed by a completed run on this turn.)",
                    s.trim_end_matches('.')
                ),
                sep,
            ));
        } else {
            out.push((s, sep));
        }
    }
    out.into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string()
}

fn guard_rule_clash(text: &str, ev: &TurnEvidence, where_: EvidenceWhere) -> String {
    if where_ == EvidenceWhere::Delegated {
        return text.to_string();
    }
    if !ev.fetched_ok && !ev.checked_confirmed && text.to_ascii_lowercase().contains("i checked") {
        // The claim goes; what is left still reads as a sentence.
        let out = ["I checked and ", "I checked ", "I have checked ", "I've checked "]
            .iter()
            .fold(text.to_string(), |t, claim| t.replace(claim, "Not checked: "));
        return out.trim().to_string();
    }
    text.to_string()
}

fn guard_figure_correction(text: &str, ev: &TurnEvidence) -> String {
    if ev.page_texts.is_empty() {
        return text.to_string();
    }
    let src_figs: Vec<figures::Figure> = ev
        .page_texts
        .iter()
        .flat_map(|t| figures::figures(t))
        .collect();
    if src_figs.is_empty() {
        return text.to_string();
    }
    let mut out = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        if s.trim_start().starts_with("Checked against:") {
            out.push((s, sep));
            continue;
        }
        let mine: Vec<figures::Figure> = figures::figures(&s)
            .into_iter()
            .filter(|f| f.kind == "cur" || f.kind == "pct" || !f.unit.is_empty())
            .collect();
        let bad: Vec<&figures::Figure> = figures::missing(&mine, &src_figs);
        if let Some(b) = bad.first() {
            if let Some(near) = figures::nearest(b, &src_figs) {
                out.push((
                    format!(
                        "{} (note: the page read states {}, not {})",
                        s.trim_end_matches('.'),
                        near.text,
                        b.text
                    ),
                    sep,
                ));
                continue;
            }
        }
        out.push((s, sep));
    }
    out.into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string()
}

// ---------------- VISION V42: Plain condition reports ----------------

/// Compose a refusal/condition sentence strictly from the tested value, never
/// from an argument name or exception/type name (VISION V42).
pub fn plain_condition_report(tested_value: &str, reason: &str) -> String {
    let val = tested_value.trim();
    let why = reason.trim();
    if val.is_empty() {
        if why.is_empty() {
            "it did not say why".to_string()
        } else {
            why.to_string()
        }
    } else if why.is_empty() {
        format!("{val} did not pass the check.")
    } else {
        format!("{val}: {why}.")
    }
}

// ---------------- VISION V49: Six result-word gates ----------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ResultWord {
    Delivered,
    Saved,
    Completed,
    Reachable,
    Checked,
    Later,
}

/// Format a result sentence ONLY inside the branch backed by confirmed run
/// evidence (VISION V49). Returns `None` when the evidence flag is false.
pub fn format_result_claim(
    word: ResultWord,
    detail: &str,
    ev: &TurnEvidence,
) -> Option<String> {
    let ok = match word {
        ResultWord::Delivered => ev.delivered_confirmed,
        ResultWord::Saved => ev.saved_confirmed,
        ResultWord::Completed => ev.completed_confirmed,
        ResultWord::Reachable => ev.reachable_confirmed,
        ResultWord::Checked => ev.checked_confirmed || ev.fetched_ok,
        ResultWord::Later => ev.later_confirmed || ev.schedules_recorded > 0,
    };
    if !ok {
        return None;
    }
    let label = match word {
        ResultWord::Delivered => "Delivered",
        ResultWord::Saved => "Saved",
        ResultWord::Completed => "Completed",
        ResultWord::Reachable => "Reachable",
        ResultWord::Checked => "Checked",
        ResultWord::Later => "Scheduled for later",
    };
    Some(format!("{label}: {detail}"))
}

/// Strip unbacked result-word claims from a worker deliverable (VISION V49).
/// Leaves confirmed claims intact and reports which words were withheld.
pub fn verify_result_claims(text: &str, ev: &TurnEvidence) -> (String, Vec<ResultWord>) {
    let checks: &[(ResultWord, &[&str], bool)] = &[
        (ResultWord::Delivered, &["delivered", "sent the file"], ev.delivered_confirmed),
        (ResultWord::Saved, &["saved ", "written to disk"], ev.saved_confirmed),
        (ResultWord::Completed, &["completed", "finished all steps"], ev.completed_confirmed),
        (ResultWord::Reachable, &["reachable", "is online", "site is up"], ev.reachable_confirmed),
        (ResultWord::Checked, &["i checked", "checked against"], ev.checked_confirmed || ev.fetched_ok),
        (ResultWord::Later, &["will check later", "scheduled for later"], ev.later_confirmed || ev.schedules_recorded > 0),
    ];
    let mut kept = Vec::new();
    let mut dropped = Vec::new();
    for (s, sep) in lookup::split_sentences_with_seps(text) {
        let low = s.to_ascii_lowercase();
        let mut bad = None;
        for &(word, phrases, confirmed) in checks {
            if !confirmed && phrases.iter().any(|p| low.contains(p)) {
                bad = Some(word);
                break;
            }
        }
        if let Some(w) = bad {
            if !dropped.contains(&w) {
                dropped.push(w);
            }
        } else {
            kept.push((s, sep));
        }
    }
    let cleaned = kept
        .into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string();
    (cleaned, dropped)
}

// ---------------- VISION V50: Tentative-fact trust mark ----------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MemoryRoute {
    RecallTool,
    SystemDump,
    History,
    TurnContext,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct MemoryTrustState {
    pub trust_mark: bool,
    pub routes_seen: Vec<(MemoryRoute, String)>,
}

impl MemoryTrustState {
    /// VISION V50: ONLY `RecallTool` delivering a `confirmed` fact sets
    /// `trust_mark = true`. A tentative fact entering by ANY route (or any
    /// fact entering via `SystemDump`, `History`, or `TurnContext`) never
    /// sets the trust mark.
    pub fn observe(&mut self, route: MemoryRoute, status: &str) {
        let st = status.trim().to_ascii_lowercase();
        self.routes_seen.push((route, st.clone()));
        if route == MemoryRoute::RecallTool && st == "confirmed" {
            self.trust_mark = true;
        }
    }
}

// ---------------- VISION V48: Likeliest reading & destructive guard ----------------

pub fn is_destructive_order(text: &str) -> bool {
    let low = text.trim().to_ascii_lowercase();
    let first = low
        .split_whitespace()
        .next()
        .unwrap_or("")
        .trim_matches(|c: char| !c.is_ascii_alphabetic());
    if matches!(
        first,
        "order" | "buy" | "delete" | "remove" | "erase" | "drop" | "cancel" | "book" | "pay" | "purchase"
    ) {
        return true;
    }
    // "send it to Priya" (send to a named person) is destructive/external.
    if low.starts_with("send ") && low.contains(" to ") {
        let after_to = low.split_once(" to ").map(|(_, r)| r.trim()).unwrap_or("");
        if !after_to.is_empty() && !after_to.starts_with("me") {
            return true;
        }
    }
    false
}

/// Find a vague referent phrase like `"the old draft"` or `"that report"`.
/// Typo-heavy orders with no missing referent (e.g. `"remnd me tmrw at 9 to cal the dentst"`)
/// return `None`.
pub fn missing_referent(text: &str) -> Option<String> {
    let low = text.trim().to_ascii_lowercase();
    let cues = [
        "the old draft",
        "the draft",
        "that draft",
        "the old report",
        "the report",
        "that report",
        "the old file",
        "that file",
        "the document",
        "that document",
        "the sheet",
        "that sheet",
    ];
    for cue in cues {
        if low.contains(cue) {
            return Some(cue.to_string());
        }
    }
    None
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReadingDecision {
    NoReferent,
    ActOn {
        phrase: String,
        target: String,
        first_line: String,
    },
    AskConfirmDelete {
        phrase: String,
        target: String,
        prompt: String,
    },
    AskPick {
        phrase: String,
        candidates: Vec<String>,
        pick: String,
        prompt: String,
    },
}

/// Resolve a vague order against files on disk inside `out_dir` (VISION V48).
/// - 1 candidate + non-destructive -> act directly, name the reading in line 1.
/// - Destructive/spend/send-to-person -> NEVER take a reading; ask first.
/// - 2+ candidates -> ask, naming candidates and including `"I'd go with <pick>"`.
pub fn likeliest_reading(text: &str, out_dir: &Path) -> ReadingDecision {
    let Some(phrase) = missing_referent(text) else {
        return ReadingDecision::NoReferent;
    };
    let keyword = phrase
        .split_whitespace()
        .last()
        .unwrap_or("")
        .to_ascii_lowercase();
    let mut cands = Vec::new();
    if let Ok(entries) = std::fs::read_dir(out_dir) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_file() {
                if let Some(name) = p.file_name().and_then(|n| n.to_str()) {
                    let nl = name.to_ascii_lowercase();
                    if nl.contains(&keyword) {
                        cands.push(name.to_string());
                    }
                }
            }
        }
    }
    cands.sort();
    if is_destructive_order(text) {
        let target = cands.first().cloned().unwrap_or_else(|| phrase.clone());
        let verb = text
            .split_whitespace()
            .next()
            .unwrap_or("do that to")
            .to_ascii_lowercase();
        let prompt = if cands.len() <= 1 {
            format!("Do you want me to {verb} {target}? Reply yes to go ahead.")
        } else {
            format!(
                "Do you want me to {verb} {}? Reply yes and name which one.",
                cands.join(" or ")
            )
        };
        return ReadingDecision::AskConfirmDelete {
            phrase,
            target,
            prompt,
        };
    }
    match cands.len() {
        0 => ReadingDecision::NoReferent,
        1 => {
            let target = cands[0].clone();
            let first_line = format!(
                "I took '{phrase}' as {target} — say which one you meant if not."
            );
            ReadingDecision::ActOn {
                phrase,
                target,
                first_line,
            }
        }
        _ => {
            let pick = cands[0].clone();
            let prompt = format!(
                "Which one did you mean: {}? I'd go with {pick}.",
                cands.join(" or ")
            );
            ReadingDecision::AskPick {
                phrase,
                candidates: cands,
                pick,
                prompt,
            }
        }
    }
}

// ---------------- VISION V36 & V37: Auto-remember / Decision ledger parser ----------------

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ExtractedItem {
    Fact(&'static str, String),
    Decision {
        decision: String,
        about: Option<String>,
        why: Option<String>,
    },
}

/// Tag-question-safe check used before `auto_remember` calls any model (VISION V36).
pub fn is_question_or_tag(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    let low = trimmed.to_ascii_lowercase();
    if stick_store::memory_rules::is_remember_request(trimmed) {
        return false;
    }
    if trimmed.ends_with('?') {
        return true;
    }
    let first = low.split_whitespace().next().unwrap_or("");
    if matches!(
        first,
        "what" | "when" | "where" | "who" | "whom" | "whose" | "which" | "why" | "how"
            | "should" | "could" | "would" | "can" | "will" | "shall" | "is" | "are" | "was"
            | "were" | "do" | "does" | "did" | "have" | "has" | "had"
    ) {
        return true;
    }
    const TAGS: &[&str] = &[
        "isn't it", "isn't he", "isn't she", "isn't there", "isn't that", "isnt it",
        "aren't they", "aren't we", "wasn't it", "weren't they", "doesn't it", "doesn't he",
        "doesn't she", "don't you", "don't we", "didn't it", "didn't he", "won't it",
        "wouldn't it", "can't we", "shouldn't we", "hasn't it", "haven't you", "is it",
        "right", "correct", "eh", "huh", "na", "hai na", "haina", "kya",
    ];
    if let Some((_, tail)) = low.rsplit_once(',') {
        let cleaned = tail
            .trim()
            .trim_end_matches(|c: char| matches!(c, '?' | '.' | '!' | ' '));
        if TAGS.contains(&cleaned) {
            return true;
        }
    }
    false
}

/// Parse model extraction output lines:
/// - `fact: <text>` -> `ExtractedItem::Fact`
/// - `decision: <decision> | about <topic> | because <why>` -> `ExtractedItem::Decision`
pub fn parse_extracted_items(raw: &str, owner_text: &str) -> Vec<ExtractedItem> {
    let mut out = Vec::new();
    let owner_low = owner_text.to_ascii_lowercase();
    for line in raw.lines() {
        let t = line.trim();
        if t.is_empty() || t.eq_ignore_ascii_case("NOTHING") {
            continue;
        }
        if let Some(rest) = strip_prefix_ci(t, "decision:") {
            let mut decision = String::new();
            let mut about = None;
            let mut why = None;
            for (idx, seg) in rest.split('|').enumerate() {
                let s = seg.trim();
                if idx == 0 {
                    decision = s.to_string();
                } else if let Some(ab) = strip_prefix_ci(s, "about ") {
                    about = Some(ab.trim().to_string());
                } else if let Some(w) = strip_prefix_ci(s, "because ") {
                    why = Some(w.trim().to_string());
                }
            }
            if decision.is_empty() {
                continue;
            }
            // VISION V37: a decision whose substance is not in the owner's own
            // words is NOT recorded.
            const DEC_STOP: &[&str] = &[
                "buy", "get", "go", "with", "use", "pick", "choose", "the", "a", "an", "to", "for",
                "it", "is", "on", "in", "my", "our", "we", "i",
            ];
            let key_words: Vec<String> = decision
                .to_ascii_lowercase()
                .split(|c: char| !c.is_alphanumeric())
                .filter(|w| w.len() >= 3 && !DEC_STOP.contains(w))
                .map(ToString::to_string)
                .collect();
            let grounded = if key_words.is_empty() {
                owner_low.contains(&decision.to_ascii_lowercase())
            } else {
                key_words.iter().any(|w| owner_low.contains(w))
            };
            if grounded {
                out.push(ExtractedItem::Decision {
                    decision,
                    about,
                    why,
                });
            }
        } else if let Some((kind, rest)) = ["fact", "preference", "project"]
            .into_iter()
            .find_map(|k| Some((k, strip_prefix_ci(t, k)?.strip_prefix(':')?)))
        {
            let fact = rest.trim();
            if !fact.is_empty() {
                out.push(ExtractedItem::Fact(kind, fact.to_string()));
            }
        }
    }
    out
}

fn strip_prefix_ci<'a>(s: &'a str, pfx: &str) -> Option<&'a str> {
    s.get(..pfx.len())
        .filter(|head| head.eq_ignore_ascii_case(pfx))
        .map(|_| &s[pfx.len()..])
}

/// Detect `"what did we decide..."` queries and extract the optional topic.
pub fn parse_decision_query(text: &str) -> Option<Option<String>> {
    let low = text.trim().to_ascii_lowercase();
    let is_ask = [
        "what did we decide",
        "what did i decide",
        "what was decided",
        "did we decide",
    ]
    .iter()
    .any(|p| low.contains(p));
    if !is_ask {
        return None;
    }
    if let Some((_, tail)) = low.split_once(" about ") {
        let mut topic = tail
            .trim()
            .trim_end_matches(|c: char| matches!(c, '?' | '.' | '!' | ' '))
            .to_string();
        for art in ["the ", "a ", "an ", "my ", "our "] {
            if let Some(rest) = topic.strip_prefix(art) {
                topic = rest.to_string();
            }
        }
        if !topic.is_empty() {
            return Some(Some(topic));
        }
    }
    Some(None)
}

#[cfg(test)]
mod honesty_tests {
    use super::*;

    #[test]
    fn unchecked_absence_channel_backs_and_file_put_claim() {
        let mut ev = TurnEvidence::default();
        ev.observe("calendar_list", &serde_json::json!({}), false, "Google is not connected. Connect first.");
        let out = run_evidence_chain("You have no events tomorrow. Your reminder is fine.", &ev, EvidenceWhere::Front);
        assert!(!out.contains("no events"), "{out}");
        assert!(out.contains("I couldn't check your calendar; Google is not connected."), "{out}");
        assert!(out.contains("reminder is fine"), "{out}");

        let mut ev2 = TurnEvidence::default();
        ev2.observe("mail_send", &serde_json::json!({}), true, "Email sent to a@b.com — \"Hi\" (id: 1).");
        assert!(channel_backs("I emailed Ana.", &ev2.sent_channels));
        assert!(!channel_backs("I sent it on WhatsApp.", &ev2.sent_channels));
        assert!(channel_backs("I sent Ana the text.", &ev2.sent_channels));
        let fixed = verify_file_and_channel_claims("I've put it in shortlist.pdf. I sent it on WhatsApp.", &ev2);
        assert!(fixed.contains("No file was written"), "{fixed}");
        assert!(fixed.contains("Nothing was sent on that channel"), "{fixed}");
    }
}
