//! People and group tools ported from `backend/stick/tools.py`:
//! `person`, `people_audit`, `group_state`, `group_memory`, `group_digest`.
//!
//! They sit on top of the already-ported `stick-knowledge` `people` and
//! `groups` modules and add only a tool layer (spec + call). None of these
//! tools owner-approves in the Python source, so none of them asks for a card
//! here either. People and group records are the owner's own chat data, so
//! they are refused from workers, matching Python.

#![deny(unsafe_code)]

use async_trait::async_trait;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::Arc;
use stick_core::clock::Clock;
use stick_core::{
    AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec,
};
use stick_knowledge::{groups, people};

// ---------------- person ----------------

pub struct PersonTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
}

impl PersonTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>, tz: String) -> Self {
        Self { store, clock, tz }
    }
}

#[async_trait]
impl Tool for PersonTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "person".to_string(),
            description: concat!(
                "His people: what he knows about one person, a promise he made them, ",
                "a correction, or the open threads. A person is recorded only because ",
                "he named them; an ambiguous name asks instead of guessing."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string",
                            "enum": ["ask", "remember", "correct", "threads",
                                     "merge", "split", "followup",
                                     "follow_up", "done", "due", "phone", "reach"],
                            "description": "what to do with the record"},
                    "name": {"type": "string"},
                    "phone": {"type": "string",
                              "description": "for op=phone: their WhatsApp number"},
                    "text": {"type": "string"},
                    "kind": {"type": "string",
                             "description": "about | owes_me | i_owe | discussed"},
                    "due": {"type": "string",
                            "description": "for followup: the date words he used (friday, in 3 days, 22 dec)"},
                    "want": {"type": "string",
                             "description": "for ask: 'owe', 'last', 'due', or empty"},
                    "from": {"type": "string",
                             "description": "for ask: 'you' or 'group'"},
                    "group": {"type": "string",
                              "description": "for from=group: which group"},
                    "to": {"type": "string",
                           "description": "for merge/split: the second name"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if crate::tools_approval::is_worker_ctx(ctx) {
            return Ok(ToolOutput::ok(
                "refused: the people record is his alone. Nothing about a person leaves his chat, so it cannot be read or written from a background task."
                    .to_string(),
            ));
        }
        let op = crate::tools_approval::str_arg(&args, "op").to_ascii_lowercase();
        let name = crate::tools_approval::str_arg(&args, "name").trim().to_string();
        let now = self.clock.now_unix();
        match op.as_str() {
            "due" | "threads" => {
                let zone = stick_core::tz::resolve_zone(&self.tz)
                    .unwrap_or_else(|_| stick_core::tz::Zone::utc());
                let ldt = zone.local_datetime(now);
                let end_of_today = zone.to_unix(ldt.year, ldt.month, ldt.day, 23, 59, 59);
                let items = people::due(&*self.store, end_of_today);
                if items.is_empty() {
                    return Ok(ToolOutput::ok(
                        "No open threads: nothing he promised anyone is waiting."
                            .to_string(),
                    ));
                }
                Ok(ToolOutput::ok(people::render_due(&items)))
            }
            "ask" => {
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "ask needs the person's name".to_string(),
                    ));
                }
                let scope = crate::tools_approval::str_arg(&args, "from").to_ascii_lowercase();
                if scope == "group" {
                    let gname = crate::tools_approval::str_arg(&args, "group");
                    if gname.is_empty() {
                        return Ok(ToolOutput::ok(
                            "error: from=group needs the group's name".to_string(),
                        ));
                    }
                    let g = match find_group_by_name(&*self.store, gname) {
                        Ok(g) => g,
                        Err(msg) => return Ok(ToolOutput::ok(msg)),
                    };
                    if !g.owner_present {
                        return Ok(ToolOutput::ok(format!(
                            "refused: {} is not his group, so I stay silent about what is in it.",
                            g.title
                        )));
                    }
                    let hits = people::group_mentions(&*self.store, g.chat_id, &name, 10);
                    if hits.is_empty() {
                        return Ok(ToolOutput::ok(format!(
                            "Nothing mentioning {name} in {}.",
                            g.title
                        )));
                    }
                    let lines: Vec<String> = hits
                        .into_iter()
                        .map(|(who, text, ts)| {
                            let day = stick_core::tz::day_in(&self.tz, ts)
                                .unwrap_or_else(|_| "no date".to_string());
                            format!("- {who} ({day}): {text}")
                        })
                        .collect();
                    return Ok(ToolOutput::ok(crate::tools_approval::wrap_untrusted(
                        &format!("group mentions for {name} in {}", g.title),
                        &lines.join("\n"),
                    )));
                }
                let want = crate::tools_approval::str_arg(&args, "want").to_ascii_lowercase();
                if want.is_empty() {
                    return Ok(ToolOutput::ok(people::answer(&*self.store, &name)));
                }
                let Some(id) = people::find(&*self.store, &name) else {
                    return Ok(ToolOutput::ok(format!("No record for {name} yet.")));
                };
                let all_facts: Vec<Value> = people::facts(&*self.store, id)
                    .into_iter()
                    .filter(|f| {
                        if scope == "you" {
                            matches!(
                                f["source"].as_str().unwrap_or(""),
                                "his message" | "correction" | "chat"
                            )
                        } else {
                            true
                        }
                    })
                    .collect();
                if want.contains("due") {
                    let lines: Vec<String> = all_facts
                        .iter()
                        .filter(|f| {
                            matches!(f["kind"].as_str(), Some("promise") | Some("follow_up"))
                                && f["done"].as_f64().unwrap_or(0.0) == 0.0
                        })
                        .map(|f| format!("- {}", f["text"].as_str().unwrap_or("")))
                        .collect();
                    return Ok(ToolOutput::ok(if lines.is_empty() {
                        format!("No open follow-ups for {name}.")
                    } else {
                        format!("Open follow-ups for {name}:\n{}", lines.join("\n"))
                    }));
                }
                if want.contains("owe") {
                    let lines: Vec<String> = all_facts
                        .iter()
                        .filter(|f| matches!(f["kind"].as_str(), Some("owes_me") | Some("i_owe")))
                        .map(|f| {
                            let label = if f["kind"].as_str() == Some("owes_me") {
                                "owes you"
                            } else {
                                "you owe"
                            };
                            format!("- ({label}) {}", f["text"].as_str().unwrap_or(""))
                        })
                        .collect();
                    return Ok(ToolOutput::ok(if lines.is_empty() {
                        format!("Nothing owed recorded for {name}.")
                    } else {
                        format!("{name}:\n{}", lines.join("\n"))
                    }));
                }
                if want.contains("last") || want.contains("when") {
                    let Some(latest) = all_facts.first() else {
                        return Ok(ToolOutput::ok(format!("Nothing dated for {name} yet.")));
                    };
                    let day = stick_core::tz::day_in(&self.tz, latest["ts"].as_f64().unwrap_or(0.0))
                        .unwrap_or_else(|_| "no date".to_string());
                    return Ok(ToolOutput::ok(format!(
                        "{name}: last noted {day} - {}",
                        latest["text"].as_str().unwrap_or("")
                    )));
                }
                Ok(ToolOutput::ok(people::answer(&*self.store, &name)))
            }
            "phone" | "reach" => {
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "phone needs the person's name".to_string(),
                    ));
                }
                let digits: String = crate::tools_approval::str_arg(&args, "phone")
                    .chars()
                    .filter(|c| c.is_ascii_digit())
                    .collect();
                if digits.is_empty() {
                    return Ok(ToolOutput::ok(format!(
                        "error: give the number, digits only, and I will keep it on {name}'s record"
                    )));
                }
                if !(7..=15).contains(&digits.len()) {
                    return Ok(ToolOutput::ok(format!(
                        "error: {digits} is not a number I can use: it has {} digits and a phone number has 7 to 15. Nothing was recorded.",
                        digits.len()
                    )));
                }
                let id = people::ensure(&*self.store, &name, None, now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                if !people::set_phone(&*self.store, id, &digits)
                    .map_err(|e| ToolError::Failed(e.to_string()))?
                {
                    return Ok(ToolOutput::ok(format!(
                        "error: {name}'s record could not be updated"
                    )));
                }
                Ok(ToolOutput::ok(format!(
                    "Noted: {name} can be reached on WhatsApp at +{digits}. Nothing was sent."
                )))
            }
            "remember" | "correct" => {
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "remember needs the person's name".to_string(),
                    ));
                }
                let text = crate::tools_approval::str_arg(&args, "text");
                if text.is_empty() {
                    return Ok(ToolOutput::ok(
                        "error: nothing to record: text is empty".to_string(),
                    ));
                }
                let id = people::ensure(&*self.store, &name, None, now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let raw_kind = crate::tools_approval::str_arg(&args, "kind");
                let kind = if raw_kind.is_empty() { "about" } else { raw_kind };
                let source = if op == "correct" {
                    "correction"
                } else {
                    "his message"
                };
                people::add_fact_with_source(&*self.store, id, text, kind, source, None, now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!(
                    "{}: {name} - {text}.",
                    if op == "correct" { "Corrected" } else { "Noted" }
                )))
            }
            "followup" | "follow_up" => {
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "followup needs the person's name".to_string(),
                    ));
                }
                let words = crate::tools_approval::str_arg(&args, "text");
                if words.is_empty() {
                    return Ok(ToolOutput::ok(
                        "error: a follow-up needs what to come back to them about"
                            .to_string(),
                    ));
                }
                let due_arg = crate::tools_approval::str_arg(&args, "due");
                let due_ts = if !due_arg.is_empty() {
                    parse_day(due_arg, &self.tz, now)
                } else {
                    None
                };
                people::follow_up(&*self.store, &name, words, due_ts, now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                if !due_arg.is_empty() && due_ts.is_none() {
                    Ok(ToolOutput::ok(format!(
                        "Follow-up noted, no day set: {name} - {words}. I could not read a day in that, so nothing is scheduled. Say the day and I will date it."
                    )))
                } else {
                    Ok(ToolOutput::ok(format!("Follow-up set: {name} - {words}.")))
                }
            }
            "done" => {
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "done needs the person's name".to_string(),
                    ));
                }
                let text = crate::tools_approval::str_arg(&args, "text");
                let low = text.to_ascii_lowercase();
                let Some(id) = people::find(&*self.store, &name) else {
                    return Ok(ToolOutput::ok(format!("No record for {name} yet.")));
                };
                let mut closed_text: Option<String> = None;
                for f in people::facts(&*self.store, id) {
                    let kind = f["kind"].as_str().unwrap_or("");
                    let done = f["done"].as_f64().unwrap_or(0.0);
                    let ftext = f["text"].as_str().unwrap_or("");
                    let matches_text =
                        low.is_empty() || ftext.to_ascii_lowercase().contains(&low);
                    if matches!(kind, "promise" | "follow_up") && done == 0.0 && matches_text {
                        let fid = f["id"].as_i64().unwrap_or(0);
                        if people::close(&*self.store, fid, now) {
                            closed_text = Some(ftext.to_string());
                            if low.is_empty() {
                                break;
                            }
                        }
                    }
                }
                if let Some(ftext) = closed_text {
                    Ok(ToolOutput::ok(format!(
                        "Closed: the follow-up with {name} - {ftext}. It is off the list."
                    )))
                } else {
                    Ok(ToolOutput::ok(format!(
                        "No open follow-up for {name} matching {text}."
                    )))
                }
            }
            "merge" => {
                let other = crate::tools_approval::str_arg(&args, "to").trim().to_string();
                if other.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "merge needs both names: name and to".to_string(),
                    ));
                }
                let keep = people::find(&*self.store, &name)
                    .ok_or_else(|| ToolError::Failed(format!("no record for {name}")))?;
                let drop = people::find(&*self.store, &other)
                    .ok_or_else(|| ToolError::Failed(format!("no record for {other}")))?;
                people::merge(&*self.store, keep, drop, now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!(
                    "Merged: {other} is now part of {name}."
                )))
            }
            "split" => {
                let new_name = crate::tools_approval::str_arg(&args, "to").trim().to_string();
                if new_name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "split needs the new name in 'to'".to_string(),
                    ));
                }
                let id = people::find(&*self.store, &name)
                    .ok_or_else(|| ToolError::Failed(format!("no record for {name}")))?;
                let fact_id = first_fact_id(&*self.store, id);
                let Some(fid) = fact_id else {
                    return Ok(ToolOutput::ok(format!(
                        "nothing to split off {name}: no facts on record"
                    )));
                };
                let _ = people::split(&*self.store, id, fid, &new_name, now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!(
                    "Split: {name} and {new_name} are separate records again."
                )))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "unknown op '{other}'"
            ))),
        }
    }
}

/// The first fact id for a person, used by split.
fn first_fact_id(store: &dyn Store, person_id: i64) -> Option<i64> {
    people::facts(store, person_id)
        .into_iter()
        .find(|f| {
            matches!(
                f["kind"].as_str(),
                Some("about" | "promise" | "follow_up" | "owes_me" | "i_owe" | "discussed" | "sent")
            )
        })
        .and_then(|f| f["id"].as_i64())
}

/// Parse day words into a unix timestamp (9am owner-local, matching Python).
fn parse_day(words: &str, tz: &str, now_unix: f64) -> Option<f64> {
    let (y, m, d) = crate::tools_approval::parse_local_day(words, tz, now_unix)?;
    let zone = stick_core::tz::resolve_zone(tz).unwrap_or_else(|_| stick_core::tz::Zone::utc());
    Some(zone.to_unix(y, m, d, 9, 0, 0))
}

// ---------------- people_audit ----------------

pub struct PeopleAuditTool {
    store: Arc<dyn Store>,
}

impl PeopleAuditTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for PeopleAuditTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "people_audit".to_string(),
            description: concat!(
                "Check the people table against his chat: the names he uses that it ",
                "does not know, and the entries that are not people. A join is headed ",
                "by a person only when this table knows the name."
            )
            .to_string(),
            parameters: json!({"type": "object", "properties": {}, "required": []}),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let res = people::audit(&*self.store, 1000);
        let known = res["known"].as_u64().unwrap_or(0);
        let messages = res["messages"].as_u64().unwrap_or(0);
        let mut out = Vec::new();
        out.push(format!(
            "people table: {known} name(s), checked against {messages} of his messages."
        ));
        let unknown: Vec<String> = res["unknown"]
            .as_array()
            .map(|a| a.iter().filter_map(|v| v.as_str().map(ToString::to_string)).collect())
            .unwrap_or_default();
        if unknown.is_empty() {
            out.push("every name he mentions is in the table.".to_string());
        } else {
            let shown = unknown.iter().take(12).cloned().collect::<Vec<_>>().join(", ");
            let more = if unknown.len() > 12 { " ..." } else { "" };
            out.push(format!(
                "he mentions (not only as the first word of a sentence) and I do not know: {shown}{more} - their facts cannot be joined until I learn them"
            ));
        }
        let suspect: String = res["suspect"]
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(|v| {
                        let name = v["name"].as_str().unwrap_or("");
                        let why = v["why"].as_str().unwrap_or("");
                        if name.is_empty() || why.is_empty() {
                            None
                        } else {
                            Some(format!("{name} ({why})"))
                        }
                    })
                    .take(12)
                    .collect::<Vec<_>>()
                    .join("; ")
            })
            .unwrap_or_default();
        if suspect.is_empty() {
            out.push("nothing in the table looks wrong.".to_string());
        } else {
            out.push(format!("in the table and not a person: {suspect}"));
        }
        Ok(ToolOutput::ok(out.join("\n")))
    }
}

// ---------------- group helpers ----------------

fn find_group_by_name(store: &dyn Store, name: &str) -> Result<groups::GroupState, String> {
    let low = name.to_ascii_lowercase();
    let rows: Vec<groups::GroupState> = groups::all(store);
    let hits: Vec<groups::GroupState> = rows
        .into_iter()
        .filter(|g| g.title.to_ascii_lowercase().contains(&low))
        .collect();
    if hits.is_empty() {
        return Err(format!("error: I am not in a group called {name}."));
    }
    if hits.len() == 1 {
        return Ok(hits.into_iter().next().unwrap());
    }
    let exact: Vec<groups::GroupState> = hits
        .iter()
        .filter(|g| g.title.eq_ignore_ascii_case(name))
        .cloned()
        .collect();
    if exact.len() == 1 {
        return Ok(exact.into_iter().next().unwrap());
    }
    let names = hits
        .iter()
        .map(|g| {
            if g.title.is_empty() {
                g.chat_id.to_string()
            } else {
                g.title.clone()
            }
        })
        .collect::<Vec<_>>()
        .join(", ");
    Err(format!("error: which one: {names}? Say the full name."))
}

fn group_list_text(store: &dyn Store) -> String {
    let rows: Vec<groups::GroupState> = groups::all(store);
    if rows.is_empty() {
        return "No groups known.".to_string();
    }
    let body = rows
        .iter()
        .map(|g| {
            let standing = if g.left_at.is_some() {
                "left"
            } else if !g.owner_present {
                "not his (silent)"
            } else if g.enabled {
                "on"
            } else {
                "off"
            };
            format!("{} ({}): {}", g.title, g.chat_id, standing)
        })
        .collect::<Vec<_>>()
        .join("\n");
    crate::tools_approval::wrap_untrusted("groups", &body)
}

// ---------------- group_state ----------------

pub struct GroupStateTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl GroupStateTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for GroupStateTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "group_state".to_string(),
            description: concat!(
                "Every group and where it stands (on, off because he has not ",
                "enabled it, or not his so it stays silent there). op leave + ",
                "name leaves one, by his word only."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string", "description": "list | leave | voice"},
                    "name": {"type": "string", "description": "the group's name"},
                    "value": {"type": "string", "description": "for voice: on or off"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if crate::tools_approval::is_worker_ctx(ctx) {
            return Ok(ToolOutput::ok(
                "refused: groups are his. Ask him from the chat.".to_string(),
            ));
        }
        let op = crate::tools_approval::str_arg(&args, "op").to_ascii_lowercase();
        let now = self.clock.now_unix();
        match op.as_str() {
            "list" => Ok(ToolOutput::ok(group_list_text(&*self.store))),
            "voice" => {
                let name = crate::tools_approval::str_arg(&args, "name");
                let value = crate::tools_approval::str_arg(&args, "value");
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "voice needs the group's name".to_string(),
                    ));
                }
                if value != "on" && value != "off" {
                    return Err(ToolError::InvalidArgs(
                        "error: voice needs value on or off".to_string(),
                    ));
                }
                let g = match find_group_by_name(&*self.store, name) {
                    Ok(g) => g,
                    Err(msg) => return Ok(ToolOutput::ok(msg)),
                };
                let row = groups::set_voice(&*self.store, g.chat_id, value == "on", now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let title = row.title;
                Ok(ToolOutput::ok(format!(
                    "{title}: voice replies {}",
                    if value == "on" { "on" } else { "off (text from now on)" }
                )))
            }
            "leave" => {
                let name = crate::tools_approval::str_arg(&args, "name");
                if name.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "leave needs the group's name".to_string(),
                    ));
                }
                let g = match find_group_by_name(&*self.store, name) {
                    Ok(g) => g,
                    Err(msg) => return Ok(ToolOutput::ok(msg)),
                };
                let title = g.title.clone();
                if g.left_at.is_some() {
                    return Ok(ToolOutput::ok(format!("Already left {title}.")));
                }
                let _ = groups::mark_left(&*self.store, g.chat_id, now);
                let kept = groups::group_notes(&*self.store, g.chat_id, 1000).len();
                Ok(ToolOutput::ok(if kept > 0 {
                    format!(
                        "Left {title}. I still keep {kept} note(s) from it - say forget {title} and they go."
                    )
                } else {
                    format!("Left {title}. Nothing was kept from it.")
                }))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "{other} is not one of list, leave or voice"
            ))),
        }
    }
}

// ---------------- group_memory ----------------

pub struct GroupMemoryTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    data_dir: PathBuf,
    tz: String,
}

impl GroupMemoryTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>, data_dir: PathBuf) -> Self {
        Self {
            store,
            clock,
            data_dir,
            tz: "UTC".to_string(),
        }
    }

    pub fn with_tz(mut self, tz: String) -> Self {
        self.tz = tz;
        self
    }
}

#[async_trait]
impl Tool for GroupMemoryTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "group_memory".to_string(),
            description: concat!(
                "What it kept from a group: list it with who said it and when, ",
                "forget one entry, or forget everything kept from a group. ",
                "Forgetting removes the log line behind it and any copy, so a ",
                "reindex cannot bring it back."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string",
                            "description": "list | forget | forget_all"},
                    "name": {"type": "string", "description": "the group's name"},
                    "id": {"type": "number", "description": "for forget: the entry #"},
                    "text": {"type": "string",
                             "description": "for forget: words from the entry"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if crate::tools_approval::is_worker_ctx(ctx) {
            return Ok(ToolOutput::ok(
                "refused: a group's memory is his. Ask him from the chat.".to_string(),
            ));
        }
        let op = crate::tools_approval::str_arg(&args, "op").to_ascii_lowercase();
        let name = crate::tools_approval::str_arg(&args, "name");
        if name.is_empty() {
            return Err(ToolError::InvalidArgs(
                "group_memory needs the group's name".to_string(),
            ));
        }
        let g = match find_group_by_name(&*self.store, name) {
            Ok(g) => g,
            Err(msg) => return Ok(ToolOutput::ok(msg)),
        };
        let now = self.clock.now_unix();
        match op.as_str() {
            "list" => {
                let title = g.title.clone();
                let entries = groups::memory_entries(&*self.store, g.chat_id, 60);
                if entries.is_empty() {
                    return Ok(ToolOutput::ok(format!("Nothing kept from {title}.")));
                }
                let lines: Vec<String> = entries
                    .into_iter()
                    .map(|(id, text, who, ts)| {
                        let when = stick_core::tz::day_in(&self.tz, ts)
                            .unwrap_or_else(|_| "no date".to_string());
                        if who.is_empty() {
                            format!("- #{id} \"{text}\" - {when}")
                        } else {
                            format!("- #{id} \"{text}\" - {who}, {when}")
                        }
                    })
                    .collect();
                Ok(ToolOutput::ok(crate::tools_approval::wrap_untrusted(
                    &format!("group memory: {title}"),
                    &format!("Kept from {title}:\n{}", lines.join("\n")),
                )))
            }
            "forget_all" => {
                let title = g.title.clone();
                let n = groups::forget_all(&*self.store, g.chat_id);
                Ok(ToolOutput::ok(format!(
                    "Forgotten from {title}: {n} note(s). Nothing is left to rebuild from."
                )))
            }
            "forget" => {
                let entry_id = args
                    .get("id")
                    .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
                    .filter(|id| *id > 0);
                let text = crate::tools_approval::str_arg(&args, "text");
                if entry_id.is_none() && text.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "forget needs an entry id or words from the entry".to_string(),
                    ));
                }
                let removed = groups::forget_entry(&*self.store, g.chat_id, entry_id, text)
                    .map_err(ToolError::Failed)?;
                let n = removed.len();
                // Scrub copies that reached private memory and memory files.
                for txt in &removed {
                    let _ = self.store.memory_forget(txt, now);
                    let _ = stick_knowledge::memfiles::forget(&self.data_dir, txt);
                }
                if !text.is_empty() {
                    let _ = self.store.memory_forget(text, now);
                    let _ = stick_knowledge::memfiles::forget(&self.data_dir, text);
                }
                let title = g.title;
                Ok(ToolOutput::ok(format!(
                    "Forgotten entry from {title}{}.",
                    if n > 0 {
                        format!(" ({n} note(s))")
                    } else {
                        String::new()
                    }
                )))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "{other} is not one of list, forget or forget_all"
            ))),
        }
    }
}

// ---------------- group_digest ----------------

pub struct GroupDigestTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
}

impl GroupDigestTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self {
            store,
            clock,
            tz: "UTC".to_string(),
        }
    }

    pub fn with_tz(mut self, tz: String) -> Self {
        self.tz = tz;
        self
    }
}

#[async_trait]
impl Tool for GroupDigestTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "group_digest".to_string(),
            description: concat!(
                "What he missed in a group: what was decided, what was asked of him, ",
                "what is still open - in that order, each quoted with who said it and ",
                "when. Reads only what Stick was present for and says where it was not. ",
                "It summarises only and acts on nothing."
            )
            .to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "the group's name"},
                    "hours": {"type": "number",
                              "description": "how far back; default since the last digest, else 12"}
                },
                "required": ["name"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if crate::tools_approval::is_worker_ctx(ctx) {
            return Ok(ToolOutput::ok(
                "refused: a group's history is his. Ask him from the chat.".to_string(),
            ));
        }
        let name = crate::tools_approval::str_arg(&args, "name");
        if name.is_empty() {
            return Err(ToolError::InvalidArgs(
                "group_digest needs the group's name".to_string(),
            ));
        }
        let g = match find_group_by_name(&*self.store, name) {
            Ok(g) => g,
            Err(msg) => {
                return Ok(ToolOutput::ok(format!("{msg} Nothing was summarised.")));
            }
        };
        let now = self.clock.now_unix();
        let hours = args.get("hours").and_then(Value::as_f64).unwrap_or(0.0);
        let key = format!("group_digest_at:{}", g.chat_id);
        let since = if hours > 0.0 {
            now - hours * 3600.0
        } else {
            let mark = self
                .store
                .kv_get(&key)
                .ok()
                .flatten()
                .and_then(|s| s.parse::<f64>().ok())
                .unwrap_or(0.0);
            if mark <= 0.0 || mark > now {
                now - 12.0 * 3600.0
            } else {
                mark
            }
        };
        let digest_text = groups::digest_since(&*self.store, g.chat_id, since, now, &self.tz);
        let _ = self.store.kv_set(&key, &format!("{now:.3}"));
        if digest_text.is_empty() {
            return Ok(ToolOutput::ok(format!(
                "Nothing since the last digest in {}.",
                g.title
            )));
        }
        let rendered = groups::render(&digest_text);
        Ok(ToolOutput::ok(crate::tools_approval::wrap_untrusted(
            &format!("group digest: {}", g.title),
            &rendered,
        )))
    }
}


#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};
    use stick_core::clock::FakeClock;
    use stick_store::SqliteStore;

    fn tmp_dir() -> PathBuf {
        let p = std::env::temp_dir().join(format!(
            "stick-tools-ppl-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    fn ctx_for(dir: &PathBuf) -> ToolContext {
        ToolContext::front(dir.clone(), 1, None, None)
    }

    fn nowf() -> f64 {
        1_800_000_000.0
    }

    #[tokio::test]
    async fn person_remember_correct_and_ask() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(nowf()));
        let tool = PersonTool::new(Arc::clone(&store), clock, "UTC".to_string());
        let ctx = ctx_for(&dir);
        let out = tool
            .call(
                json!({"op": "remember", "name": "Asha", "text": "works at Infosys"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.contains("Noted: Asha - works at Infosys."));
        let out = tool
            .call(
                json!({"op": "correct", "name": "Asha", "text": "works at Wipro"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.contains("Corrected: Asha - works at Wipro."));
        let out = tool.call(json!({"op": "ask", "name": "Asha"}), &ctx).await.unwrap();
        assert!(out.text.contains("Asha"));
        let none = tool.call(json!({"op": "ask", "name": "Nobody"}), &ctx).await.unwrap();
        assert!(none.text.contains("No record for Nobody"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn person_due_and_done() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(nowf()));
        let tool = PersonTool::new(Arc::clone(&store), clock, "UTC".to_string());
        let ctx = ctx_for(&dir);
        let out = tool
            .call(
                json!({"op": "followup", "name": "Ravi", "text": "send the deck", "due": "today"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.contains("Follow-up set: Ravi - send the deck."));
        let due = tool.call(json!({"op": "due"}), &ctx).await.unwrap();
        assert!(due.text.contains("Ravi"));
        let done = tool
            .call(
                json!({"op": "done", "name": "Ravi", "text": "send the deck"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(done.text.contains("Closed:"));
        let due2 = tool.call(json!({"op": "due"}), &ctx).await.unwrap();
        assert!(!due2.text.contains("Ravi"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn person_refuses_worker() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(nowf()));
        let tool = PersonTool::new(Arc::clone(&store), clock, "UTC".to_string());
        let worker = ToolContext::worker(dir.clone(), dir.join("out"), 7, None, 1, None, false);
        let out = tool.call(json!({"op": "ask", "name": "Asha"}), &worker).await.unwrap();
        assert!(out.text.contains("refused: the people record is his alone"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn people_audit_reports_unknown_and_suspect() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let _ = store.add_message("chat", "user", "I told Meera about the pipecd pr", None, 1.0);
        let tool = PeopleAuditTool::new(Arc::clone(&store));
        let out = tool.call(json!({}), &ctx_for(&dir)).await.unwrap();
        assert!(out.ok);
        assert!(out.text.contains("people table:"));
        assert!(out.text.contains("checked against"));
        assert!(out.text.contains("Meera"), "Meera should be unknown: {}", out.text);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn group_state_list_voice_and_leave() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(nowf()));
        let tool = GroupStateTool::new(Arc::clone(&store), clock.clone());
        let ctx = ctx_for(&dir);
        let list = tool.call(json!({"op": "list"}), &ctx).await.unwrap();
        assert!(list.text.contains("No groups known."));
        // invite/enable a group via knowledge module directly
        let _ = groups::note_invite(&*store, -100, "Badminton", None, "Asha", true, nowf());
        let _ = groups::enable(&*store, -100, "stick,badminton", nowf());
        let list = tool.call(json!({"op": "list"}), &ctx).await.unwrap();
        assert!(list.text.contains("Badminton"));
        let voice = tool
            .call(json!({"op": "voice", "name": "Badminton", "value": "off"}), &ctx)
            .await
            .unwrap();
        assert!(voice.text.contains("voice replies off"));
        let leave = tool.call(json!({"op": "leave", "name": "Badminton"}), &ctx).await.unwrap();
        assert!(leave.text.contains("Left Badminton"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn group_memory_list_forget_and_forget_all() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(nowf()));
        let tool = GroupMemoryTool::new(Arc::clone(&store), clock, dir.clone());
        let ctx = ctx_for(&dir);
        let _ = groups::note_invite(&*store, -100, "Badminton", None, "Asha", true, nowf());
        let _ = groups::enable(&*store, -100, "stick", nowf());
        let _ = groups::memory(&*store, -100, "Asha is bringing the tickets", "chat", nowf());
        let list = tool.call(json!({"op": "list", "name": "Badminton"}), &ctx).await.unwrap();
        assert!(list.text.contains("Kept from Badminton"));
        assert!(list.text.contains("tickets"));
        let forgot = tool
            .call(
                json!({"op": "forget", "name": "Badminton", "text": "tickets"}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(forgot.text.contains("Forgotten entry"));
        let list2 = tool.call(json!({"op": "list", "name": "Badminton"}), &ctx).await.unwrap();
        assert!(!list2.text.contains("tickets"));
        let _ = groups::memory(&*store, -100, "Rahul is bringing the net", "chat", nowf());
        let allgone = tool.call(json!({"op": "forget_all", "name": "Badminton"}), &ctx).await.unwrap();
        assert!(allgone.text.contains("Forgotten from Badminton"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn group_digest_reads_only_that_group() {
        let dir = tmp_dir();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock = Arc::new(FakeClock::new(nowf()));
        let tool = GroupDigestTool::new(Arc::clone(&store), clock);
        let ctx = ctx_for(&dir);
        let _ = groups::note_invite(&*store, -100, "Badminton", None, "Asha", true, nowf());
        let _ = groups::enable(&*store, -100, "stick", nowf());
        let _ = groups::log_message(&*store, -100, None, 7, "Rahul", "let's book court 3", nowf());
        let got = tool
            .call(json!({"name": "Badminton", "hours": 2}), &ctx)
            .await
            .unwrap();
        assert!(got.ok);
        assert!(got.text.contains("Badminton"));
        // unknown group
        let bad = tool.call(json!({"name": "Chess"}), &ctx).await.unwrap();
        assert!(bad.text.contains("error: I am not in a group called Chess"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
