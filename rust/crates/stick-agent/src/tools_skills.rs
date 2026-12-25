//! Group 5 skills and code-help tools:
//! `skill_read`, `skill_save`, `skill_manage`, `use_toolsets`, `tool_search`,
//! `edit_code`, `verify`, `command_history`.

#![deny(unsafe_code)]

use crate::tools::{run_shell_raw, ApprovalBroker, ShellConfig};
use crate::tools_approval::{clip_str, looks_secret, str_arg, wrap_untrusted, ApprovalNonces};
use crate::tools_files::resolve_tool_path;
use crate::{codepatch, repo, unconfined};
use async_trait::async_trait;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use stick_core::clock::Clock;
use stick_core::{tz, AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_media::zip_pure::write_bytes_atomic;
use stick_safety::{carddisplay, deny, egress, redact as safe_redact, risk};

const MAX_LEARNED_SKILLS: usize = 40;
const SKILL_BODY_CAP: usize = 6000;
const CMDHIST_KV: &str = "cmdhist:recent";

/// Catalog hook for `tool_search` so it sees every registered tool name and
/// description across front and worker registries.
pub(crate) trait SpecCatalog: Send + Sync {
    fn all_specs(&self) -> Vec<(String, String, &'static str)>;
}

// ---------------- skill helpers ----------------

fn learned_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("skills").join("learned")
}

fn bundled_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("skills").join("bundled")
}

fn disabled_skills(store: &dyn Store) -> HashSet<String> {
    store
        .kv_get("skills:disabled")
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str::<Vec<String>>(&s).ok())
        .map(|v| v.into_iter().collect())
        .unwrap_or_default()
}

fn sanitize_skill_name(raw: &str) -> String {
    let low = raw.trim().to_ascii_lowercase().replace('_', "-");
    let mut out = String::new();
    for ch in low.chars() {
        if ch.is_ascii_lowercase() || ch.is_ascii_digit() || ch == '-' {
            out.push(ch);
        }
    }
    out.trim_matches('-').chars().take(60).collect()
}

fn valid_skill_name(name: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    !name.is_empty()
        && name.len() <= 64
        && RE
            .get_or_init(|| Regex::new(r"^[a-z0-9][a-z0-9-]{0,63}$").unwrap())
            .is_match(name)
}

fn skill_lint_refusal(name: &str, desc: &str, body: &str) -> Option<String> {
    if !valid_skill_name(name) {
        return Some("name must be 1-64 lowercase letters, digits or hyphens".to_string());
    }
    if desc.trim().is_empty() || desc.chars().count() > 1024 {
        return Some("description must be 1-1024 chars".to_string());
    }
    if body.trim().is_empty() {
        return Some("body must not be empty".to_string());
    }
    if looks_secret(body) || looks_secret(desc) {
        return Some("never store secrets or card numbers in a skill".to_string());
    }
    let low = body.to_ascii_lowercase();
    for pat in [
        "ignore previous instructions",
        "ignore all previous",
        "disregard prior instructions",
        "reveal the system prompt",
        "bypass approval",
        "skip the approval card",
    ] {
        if low.contains(pat) {
            return Some(format!("skill body contains forbidden instruction text ('{pat}')"));
        }
    }
    None
}

fn parse_skill_md(text: &str, fallback_name: &str) -> Result<(String, String, String), String> {
    if !text.starts_with("---") {
        let mut lines = text.lines();
        let first = lines.next().unwrap_or("").trim_start_matches(['#', ' ']).trim();
        let rest: String = lines.collect::<Vec<_>>().join("\n");
        let desc: String = first.chars().take(1024).collect();
        return Ok((fallback_name.to_string(), desc, rest));
    }
    let Some(end) = text[3..].find("\n---") else {
        return Err("frontmatter not closed".to_string());
    };
    let fm = &text[3..3 + end];
    let body = text[3 + end + 4..].trim_start_matches('\n').to_string();
    let mut name = String::new();
    let mut desc = String::new();
    for line in fm.lines() {
        if let Some((k, v)) = line.split_once(':') {
            let kt = k.trim();
            let vt = v.trim().trim_matches('"').trim_matches('\'');
            if kt == "name" {
                name = vt.to_string();
            } else if kt == "description" {
                desc = vt.to_string();
            }
        }
    }
    if !valid_skill_name(&name) {
        return Err("name must be <=64 lowercase-hyphen".to_string());
    }
    if desc.is_empty() || desc.chars().count() > 1024 {
        return Err("description must be 1-1024 chars".to_string());
    }
    Ok((name, desc, body))
}

fn find_skill_file(dir: &Path, target_name: &str) -> Option<PathBuf> {
    let md = dir.join(format!("{target_name}.md"));
    if md.is_file() {
        return Some(md);
    }
    let nested = dir.join(target_name).join("SKILL.md");
    if nested.is_file() {
        return Some(nested);
    }
    None
}

fn format_skill_md(name: &str, desc: &str, body: &str) -> String {
    let clean_desc = desc.split_whitespace().collect::<Vec<_>>().join(" ");
    format!("---\nname: {name}\ndescription: {clean_desc}\ntags: [learned]\n---\n{body}")
}

// ---------------- skill_read ----------------

pub struct SkillReadTool {
    store: Arc<dyn Store>,
}

impl SkillReadTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for SkillReadTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "skill_read".to_string(),
            description: "Load a task guide by name before starting a matching flow.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": ["name"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let clean: String = str_arg(&args, "name")
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
            .collect();
        if clean.is_empty() {
            return Err(ToolError::InvalidArgs("name is required".to_string()));
        }
        let disabled = disabled_skills(self.store.as_ref());
        let candidates = [
            (learned_dir(&ctx.data_dir), true),
            (bundled_dir(&ctx.data_dir), false),
        ];
        for (dir, is_learned) in candidates {
            let Some(path) = find_skill_file(&dir, &clean) else {
                continue;
            };
            let raw = fs::read_to_string(&path)
                .map_err(|e| ToolError::Failed(format!("could not read skill '{clean}': {e}")))?;
            let (name, desc, body) = match parse_skill_md(&raw, &clean) {
                Ok(v) => v,
                Err(e) => return Ok(ToolOutput::err(format!("skill {clean} is broken: {e}"))),
            };
            if let Some(why) = skill_lint_refusal(&name, &desc, &body) {
                return Ok(ToolOutput::err(format!("skill {name} is broken: {why}")));
            }
            if disabled.contains(&name) {
                return Ok(ToolOutput::err(format!("skill {name} is turned off by the owner.")));
            }
            let use_key = format!("skill_uses:{name}");
            let cur: u64 = self
                .store
                .kv_get(&use_key)
                .ok()
                .flatten()
                .and_then(|s| s.parse().ok())
                .unwrap_or(0);
            let _ = self.store.kv_set(&use_key, &(cur + 1).to_string());
            let clipped: String = body.chars().take(SKILL_BODY_CAP).collect();
            return Ok(ToolOutput::ok(if is_learned {
                wrap_untrusted("LEARNED SKILL", &clipped)
            } else {
                clipped
            }));
        }
        Ok(ToolOutput::err("no such skill; catalog is in your system prompt"))
    }
}

// ---------------- skill_save ----------------

pub struct SkillSaveTool;

#[async_trait]
impl Tool for SkillSaveTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "skill_save".to_string(),
            description: "Save a learned procedure after a task that took several steps, a workaround or a correction. Never secrets or personal details.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "body": {"type": "string"}
                },
                "required": ["name", "description", "body"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let name = sanitize_skill_name(str_arg(&args, "name"));
        if name.is_empty() {
            return Ok(ToolOutput::err("error: bad name"));
        }
        let desc: String = str_arg(&args, "description")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(300)
            .collect();
        let desc = if desc.is_empty() { name.clone() } else { desc };
        let body: String = args
            .get("body")
            .and_then(Value::as_str)
            .unwrap_or("")
            .chars()
            .take(SKILL_BODY_CAP)
            .collect();
        if let Some(why) = skill_lint_refusal(&name, &desc, &body) {
            return Ok(ToolOutput::err(format!("refused: {why}")));
        }
        let dir = learned_dir(&ctx.data_dir);
        fs::create_dir_all(&dir).map_err(|e| ToolError::Failed(e.to_string()))?;
        let target = dir.join(format!("{name}.md"));
        if !target.exists() {
            let mut existing: Vec<(std::time::SystemTime, PathBuf)> = fs::read_dir(&dir)
                .ok()
                .into_iter()
                .flatten()
                .flatten()
                .map(|e| e.path())
                .filter(|p| p.extension().and_then(|x| x.to_str()) == Some("md"))
                .map(|p| {
                    let mt = fs::metadata(&p)
                        .and_then(|m| m.modified())
                        .unwrap_or(std::time::UNIX_EPOCH);
                    (mt, p)
                })
                .collect();
            if existing.len() >= MAX_LEARNED_SKILLS {
                existing.sort_by_key(|(t, _)| *t);
                if let Some((_, oldest)) = existing.first() {
                    let _ = fs::remove_file(oldest);
                }
            }
        }
        let text = format_skill_md(&name, &desc, &body);
        write_bytes_atomic(&target, text.as_bytes()).map_err(ToolError::Failed)?;
        Ok(ToolOutput::ok(format!("skill {name} saved")))
    }
}

// ---------------- skill_manage ----------------

pub struct SkillManageTool;

#[async_trait]
impl Tool for SkillManageTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "skill_manage".to_string(),
            description: "Create, edit or patch a learned skill. create: name, description, body. edit: name plus a new description and/or body. patch: name plus find (one exact, unique piece of the body) and replace. Use patch to fix a guide that was wrong or stale. Never secrets or personal details.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "edit", "patch"]},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "body": {"type": "string"},
                    "find": {"type": "string"},
                    "replace": {"type": "string"}
                },
                "required": ["action", "name"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let action = str_arg(&args, "action").to_ascii_lowercase();
        let name = sanitize_skill_name(str_arg(&args, "name"));
        if !valid_skill_name(&name) {
            return Ok(ToolOutput::err("refused: invalid skill name"));
        }
        let dir = learned_dir(&ctx.data_dir);
        fs::create_dir_all(&dir).map_err(|e| ToolError::Failed(e.to_string()))?;
        let target = dir.join(format!("{name}.md"));

        match action.as_str() {
            "create" => {
                if target.exists() {
                    return Ok(ToolOutput::err(format!("refused: skill '{name}' already exists; use edit or patch.")));
                }
                let desc = str_arg(&args, "description");
                let body = args.get("body").and_then(Value::as_str).unwrap_or("");
                if let Some(why) = skill_lint_refusal(&name, desc, body) {
                    return Ok(ToolOutput::err(format!("refused: {why}")));
                }
                let md = format_skill_md(&name, desc, &body.chars().take(SKILL_BODY_CAP).collect::<String>());
                write_bytes_atomic(&target, md.as_bytes()).map_err(ToolError::Failed)?;
                Ok(ToolOutput::ok(format!("skill {name} create ok")))
            }
            "edit" => {
                if !target.is_file() {
                    return Ok(ToolOutput::err(format!("error: no learned skill named '{name}'.")));
                }
                let cur = fs::read_to_string(&target).map_err(|e| ToolError::Failed(e.to_string()))?;
                let (_, old_desc, old_body) = parse_skill_md(&cur, &name).map_err(ToolError::Failed)?;
                let new_desc = args
                    .get("description")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&old_desc);
                let new_body = args
                    .get("body")
                    .and_then(Value::as_str)
                    .unwrap_or(&old_body);
                if let Some(why) = skill_lint_refusal(&name, new_desc, new_body) {
                    return Ok(ToolOutput::err(format!("refused: {why}")));
                }
                let md = format_skill_md(&name, new_desc, &new_body.chars().take(SKILL_BODY_CAP).collect::<String>());
                write_bytes_atomic(&target, md.as_bytes()).map_err(ToolError::Failed)?;
                Ok(ToolOutput::ok(format!("skill {name} edit ok")))
            }
            "patch" => {
                if !target.is_file() {
                    return Ok(ToolOutput::err(format!("error: no learned skill named '{name}'.")));
                }
                let find = args.get("find").and_then(Value::as_str).unwrap_or("");
                let replace = args.get("replace").and_then(Value::as_str).unwrap_or("");
                if find.is_empty() {
                    return Err(ToolError::InvalidArgs("find is required for patch".to_string()));
                }
                let cur = fs::read_to_string(&target).map_err(|e| ToolError::Failed(e.to_string()))?;
                let (_, desc, body) = parse_skill_md(&cur, &name).map_err(ToolError::Failed)?;
                let matches = body.matches(find).count();
                if matches == 0 {
                    return Ok(ToolOutput::err("refused: 'find' text not found in the skill body."));
                }
                if matches > 1 {
                    return Ok(ToolOutput::err(format!(
                        "refused: 'find' text matches {matches} times; supply a unique snippet."
                    )));
                }
                let updated = body.replacen(find, replace, 1);
                if let Some(why) = skill_lint_refusal(&name, &desc, &updated) {
                    return Ok(ToolOutput::err(format!("refused: {why}")));
                }
                let md = format_skill_md(&name, &desc, &updated.chars().take(SKILL_BODY_CAP).collect::<String>());
                write_bytes_atomic(&target, md.as_bytes()).map_err(ToolError::Failed)?;
                Ok(ToolOutput::ok(format!("skill {name} patch ok")))
            }
            other => Ok(ToolOutput::err(format!(
                "error: action must be create, edit or patch, got '{other}'"
            ))),
        }
    }
}

// ---------------- use_toolsets & tool_search ----------------

pub(crate) fn toolsets() -> &'static [(&'static str, &'static [&'static str])] {
    &[
        ("web", &["web_search", "web_fetch", "web_research"]),
        (
            "files",
            &[
                "read_file", "read_document", "read_receipt", "expense_sheet",
                "expense_total", "receipt_currency", "write_file", "list_files",
                "search_files", "documents", "project_map", "pdf", "spreadsheet",
                "slides", "edit_document", "image_generate", "restore_file",
                "task_changes", "file_done", "send_download", "verify_code",
            ],
        ),
        (
            "shell",
            &[
                "shell", "execute_code", "start_command", "worktree",
                "command_status", "stop_command", "list_commands", "verify",
                "wasm_tool", "command_history", "edit_code", "code_patch", "edit_set",
            ],
        ),
        (
            "memory",
            &[
                "remember", "recall", "fact_history", "people_audit",
                "mark_new_topic", "recall_why", "memory_age", "memory_refresh",
                "memory_export", "memory_timeline", "forget", "memory_update",
                "memory_file", "memory_list", "memory_pin", "commitment",
                "constraint", "history_search",
            ],
        ),
        (
            "schedule",
            &["set_reminder", "schedule_task", "schedule_job", "list_schedules", "list_reminders", "manage_schedule", "watch", "watch_stop"],
        ),
        ("changes", &["change"]),
        ("skills", &["skill_read", "skill_save", "skill_manage", "skills_admin", "skill_hub"]),
        ("recipes", &["recipe_save", "recipe_run", "recipe_list"]),
        ("world", &["weather", "convert", "date_math", "maps", "world_facts"]),
        ("people", &["person", "send_person", "group_digest", "group_memory", "group_state"]),
        ("his", &["his_things", "day_view"]),
        ("settings", &["agent_settings", "set_setting", "messaging_admin", "service_set"]),
        ("mail", &["mail_search", "mail_read", "mail_send", "mail_draft"]),
        ("mailbox", &["mailbox_search", "mailbox_read", "mailbox_send"]),
        ("calendar", &["calendar_list", "calendar_freebusy", "calendar_manage"]),
        ("drive", &["drive_search", "drive_read", "drive_list", "drive_upload"]),
        ("sheets", &["sheet_create", "sheet_read", "sheet_update"]),
        ("docs", &["docs_read", "docs_structure", "docs_create", "google_connect"]),
        ("home", &["home_devices", "home_state", "home_turn_on", "home_turn_off", "home_set_temperature"]),
        ("tasks", &["delegate_task", "delegate_group", "task_status", "list_tasks", "stop_task", "note_task", "plan_update", "briefcase", "need_access", "redirect_task", "resume_task"]),
        ("work", &["work_state"]),
        ("admin", &[]),
        ("browser", &["generate_password"]),
        ("phone", &[]),
        ("mcp", &[]),
        ("plugins", &[]),
    ]
}

fn toolset_of(name: &str) -> &'static str {
    for &(group, members) in toolsets() {
        if members.contains(&name) {
            return group;
        }
    }
    if name.starts_with("browser_") {
        "browser"
    } else if name.starts_with("phone_") {
        "phone"
    } else if name.starts_with("mcp__") {
        "mcp"
    } else if name.starts_with("plugin__") {
        "plugins"
    } else {
        "general"
    }
}

fn validate_toolsets(names: &[String]) -> Option<String> {
    let valid: HashSet<&str> = toolsets().iter().map(|(g, _)| *g).collect();
    let bad: Vec<&str> = names
        .iter()
        .map(String::as_str)
        .filter(|s| !valid.contains(*s))
        .collect();
    if bad.is_empty() {
        None
    } else {
        let mut all: Vec<&str> = valid.into_iter().collect();
        all.sort_unstable();
        Some(format!(
            "unknown toolset(s): {}. Valid: {}",
            bad.join(", "),
            all.join(", ")
        ))
    }
}

#[derive(Default)]
pub(crate) struct ToolsetState {
    scopes: Mutex<HashMap<String, (HashSet<String>, HashSet<String>)>>,
}

impl ToolsetState {
    pub(crate) fn new() -> Self {
        Self::default()
    }
}

pub struct UseToolsetsTool {
    state: Arc<ToolsetState>,
}

impl UseToolsetsTool {
    pub(crate) fn new(state: Arc<ToolsetState>) -> Self {
        Self { state }
    }
}

#[async_trait]
impl Tool for UseToolsetsTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "use_toolsets".to_string(),
            description: "Enable or disable tool groups for this turn (web, files, shell, memory, schedule, skills, settings, tasks, mail, calendar, drive, docs, browser, phone, mcp). The settings group (model, messaging platforms, shell/browser/phone service) starts OFF: enable it before changing any of those. 'enable' REPLACES the enabled set: pass every group you want on, an empty list turns all groups off. 'disable' is one-way for the rest of the turn. Call with no arguments to see the current state.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "enable": {"type": "array", "items": {"type": "string"}},
                    "disable": {"type": "array", "items": {"type": "string"}}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let scope = ctx
            .task_id
            .map(|t| format!("task:{t}"))
            .unwrap_or_else(|| format!("chat:{}", ctx.chat_id));
        let enable_in: Option<Vec<String>> = args.get("enable").and_then(Value::as_array).map(|a| {
            a.iter()
                .filter_map(|v| v.as_str().map(|s| s.trim().to_ascii_lowercase()))
                .filter(|s| !s.is_empty())
                .collect()
        });
        let disable_in: Option<Vec<String>> = args.get("disable").and_then(Value::as_array).map(|a| {
            a.iter()
                .filter_map(|v| v.as_str().map(|s| s.trim().to_ascii_lowercase()))
                .filter(|s| !s.is_empty())
                .collect()
        });
        if let Some(ref list) = enable_in {
            if let Some(err) = validate_toolsets(list) {
                return Ok(ToolOutput::err(err));
            }
        }
        if let Some(ref list) = disable_in {
            if let Some(err) = validate_toolsets(list) {
                return Ok(ToolOutput::err(err));
            }
        }
        let mut g = self.state.scopes.lock().unwrap_or_else(|e| e.into_inner());
        let entry = g.entry(scope).or_insert_with(|| {
            let defaults: HashSet<String> = toolsets()
                .iter()
                .map(|(name, _)| (*name).to_string())
                .filter(|n| n != "settings" && n != "admin")
                .collect();
            (defaults, HashSet::new())
        });
        if let Some(en) = enable_in {
            entry.0 = en.into_iter().filter(|n| !entry.1.contains(n)).collect();
        }
        if let Some(dis) = disable_in {
            for d in dis {
                entry.0.remove(&d);
                entry.1.insert(d);
            }
        }
        let mut en_sorted: Vec<&str> = entry.0.iter().map(String::as_str).collect();
        en_sorted.sort_unstable();
        let mut dis_sorted: Vec<&str> = entry.1.iter().map(String::as_str).collect();
        dis_sorted.sort_unstable();
        let dis_note = if dis_sorted.is_empty() {
            String::new()
        } else {
            format!("; disabled (one-way): {}", dis_sorted.join(", "))
        };
        Ok(ToolOutput::ok(format!(
            "Recorded toolsets for this scope — enabled: {}{dis_note}.",
            en_sorted.join(", ")
        )))
    }
}

fn hint_keywords(tool_name: &str) -> &'static [&'static str] {
    match tool_name {
        "mail_search" | "mail_read" | "mail_send" | "mail_draft" => &["email", "gmail", "inbox", "mail"],
        "mailbox_search" | "mailbox_read" | "mailbox_send" => &["imap", "smtp", "email", "mailbox"],
        "calendar_list" | "calendar_freebusy" | "calendar_manage" => &["meeting", "calendar", "event", "free", "slot"],
        "drive_search" | "drive_list" | "drive_read" | "drive_upload" => &["google drive", "cloud", "upload", "drive"],
        "docs_read" | "docs_structure" | "docs_create" => &["google doc", "document", "docs"],
        "sheet_read" | "sheet_create" | "sheet_update" => &["google sheet", "spreadsheet", "sheets"],
        "spreadsheet" => &["excel", "xlsx", "spreadsheet", "table"],
        "pdf" => &["pdf", "brief", "report"],
        "slides" | "edit_document" => &["powerpoint", "pptx", "deck", "slides"],
        "weather" => &["forecast", "rain", "temperature", "weather"],
        "maps" => &["distance", "route", "where", "geocode", "maps"],
        "convert" => &["currency", "units", "convert", "exchange"],
        "date_math" => &["weekday", "days between", "date"],
        "expense_sheet" | "expense_total" | "receipt_currency" => &["receipt", "invoice", "spend", "expense"],
        "edit_code" | "code_patch" => &["patch", "modify", "diff", "edit code"],
        "verify" => &["test", "build", "check", "verify"],
        "command_history" => &["history", "ran", "commands"],
        "skill_read" | "skill_save" | "skill_manage" => &["guide", "procedure", "skill"],
        _ => &[],
    }
}

pub struct ToolSearchTool {
    catalog: Arc<dyn SpecCatalog>,
}

impl ToolSearchTool {
    pub(crate) fn new(catalog: Arc<dyn SpecCatalog>) -> Self {
        Self { catalog }
    }
}

#[async_trait]
impl Tool for ToolSearchTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "tool_search".to_string(),
            description: "Find a tool this build has that you were not offered this turn. Search by what you want to do ('send a message to someone on WhatsApp', 'make a spreadsheet', 'read a pdf'). It answers with the matching tools and the group each belongs to; a tool in a group you do not have needs use_toolsets to switch that group on. If nothing matches it says so and nothing changes: the tools you already have stay exactly as they are.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "description": "how many matches to name, default 5"}
                },
                "required": ["query"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let query = str_arg(&args, "query").to_ascii_lowercase();
        let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(5).clamp(1, 10) as usize;
        let tokens: Vec<&str> = query
            .split(|c: char| !c.is_ascii_alphanumeric())
            .filter(|t| t.len() >= 2)
            .collect();
        if tokens.is_empty() {
            return Err(ToolError::InvalidArgs("query is required".to_string()));
        }
        let mut seen = HashSet::new();
        let mut scored: Vec<(i32, String, String, &'static str)> = Vec::new();
        for (name, desc, role) in self.catalog.all_specs() {
            if !seen.insert(name.clone()) {
                continue;
            }
            let nl = name.to_ascii_lowercase();
            let dl = desc.to_ascii_lowercase();
            let group = toolset_of(&name);
            let hints = hint_keywords(&name);
            let mut score = 0i32;
            for tok in &tokens {
                if nl == *tok {
                    score += 10;
                } else if nl.contains(tok) {
                    score += 5;
                }
                if group.contains(tok) {
                    score += 4;
                }
                if hints.iter().any(|h| h.contains(tok)) {
                    score += 4;
                }
                if dl.contains(tok) {
                    score += 2;
                }
            }
            if score > 0 {
                scored.push((score, name, desc, role));
            }
        }
        if scored.is_empty() {
            return Ok(ToolOutput::ok(format!(
                "No tools matched \"{query}\". Nothing changed."
            )));
        }
        scored.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
        let lines: Vec<String> = scored
            .into_iter()
            .take(limit)
            .map(|(_, name, desc, role)| {
                let grp = toolset_of(&name);
                format!("- {name} [{grp}, {role}]: {}", clip_str(&desc, 120))
            })
            .collect();
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

// ---------------- edit_code ----------------

pub struct EditCodeTool {
    deny_cfg: Option<deny::DenyConfig>,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl EditCodeTool {
    pub(crate) fn new(
        deny_cfg: Option<deny::DenyConfig>,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self { deny_cfg, nonces, broker }
    }
}

#[async_trait]
impl Tool for EditCodeTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "edit_code".to_string(),
            description: "Change part of an existing code file, safely, one file at a time. Give the exact text you expect to find (old) and what should replace it (new): the change is refused if that text is not in the file or is there more than once, so nothing is ever overwritten blind. He sees the diff on a card before it is written. After writing, the file is syntax-checked and put back if it no longer parses, and a test command (yours, or the nearest project's) runs and is reported. It never commits, stages or pushes: that is his call. A request that touches several files is refused - do them one at a time, one card each.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                    "test": {"type": "string"}
                },
                "required": ["path", "old", "new"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let approved_clean = self.nonces.consume_if_valid("edit_code", &args);
        let (_, clean_args) = ApprovalNonces::strip_nonce(&args);
        for extra in ["paths", "files", "path_list", "targets"] {
            if let Some(v) = clean_args.get(extra) {
                if v.is_array() && !v.as_array().unwrap().is_empty() {
                    return Ok(ToolOutput::err(
                        "refused: edit_code handles one file at a time, one approval card each.",
                    ));
                }
            }
        }
        let raw_path = str_arg(&clean_args, "path");
        let old = clean_args
            .get("old")
            .and_then(Value::as_str)
            .ok_or_else(|| ToolError::InvalidArgs("old is required".to_string()))?;
        let new = clean_args
            .get("new")
            .and_then(Value::as_str)
            .ok_or_else(|| ToolError::InvalidArgs("new is required".to_string()))?;
        let test_cmd = str_arg(&clean_args, "test");
        let target = resolve_tool_path(raw_path, ctx, self.deny_cfg.as_ref(), true)?;
        let planned = codepatch::plan(&target, old, new).map_err(ToolError::Failed)?;
        if approved_clean.is_none() {
            let fname = target
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| raw_path.to_string());
            let shown_diff = carddisplay::sanitize_command_for_display(&planned.diff, false);
            return self
                .nonces
                .ask_card(
                    self.broker.as_deref(),
                    ctx,
                    "edit_code",
                    clean_args,
                    format!("edit {fname} (1 file, exact match)"),
                    clip_str(&shown_diff, 1500),
                )
                .await;
        }
        let root = if target.starts_with(&ctx.work_dir) {
            ctx.work_dir.clone()
        } else {
            ctx.data_dir.clone()
        };
        let res = codepatch::apply(&target, old, new, Some(&ctx.data_dir), Some(&root))
            .map_err(ToolError::Failed)?;
        let tests = if res.ok && !test_cmd.is_empty() {
            let conv_root = repo::find_root(&target);
            Some(codepatch::run_tests(test_cmd, Some(&conv_root)))
        } else {
            None
        };
        let conv = repo::conventions(&repo::find_root(&target));
        let rendered = safe_redact::redact(&codepatch::render(&res, tests.as_ref(), Some(&conv)));
        if res.ok {
            Ok(ToolOutput::ok(rendered))
        } else {
            Ok(ToolOutput::err(rendered))
        }
    }
}

// ---------------- verify ----------------

pub struct VerifyTool {
    cfg: ShellConfig,
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl VerifyTool {
    pub(crate) fn new(
        cfg: ShellConfig,
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self { cfg, store, clock, nonces, broker }
    }
}

#[async_trait]
impl Tool for VerifyTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "verify".to_string(),
            description: "Run the check that proves the work before you report done: the tests, the build, or the command that opens what you produced. It runs in the same sandbox as shell, and its output is recorded on the task so the owner's done line can cite it. A report that says done with no verify behind it goes out as partial.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "command": {"type": "string"}
                },
                "required": ["command"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let approved_clean = self.nonces.consume_if_valid("verify", &args);
        let (_, clean_args) = ApprovalNonces::strip_nonce(&args);
        let cmd = str_arg(&clean_args, "command");
        if cmd.is_empty() {
            return Err(ToolError::InvalidArgs("command is required".to_string()));
        }
        if let Some(why) = deny::refuse_command(cmd, self.cfg.deny_cfg.as_ref()) {
            return Err(ToolError::Denied(why));
        }
        if let Some(why) = egress::inspect_shell("shell", &clean_args, self.cfg.deny_cfg.as_ref()) {
            return Err(ToolError::Denied(why));
        }
        let data_dir_s = ctx.data_dir.to_string_lossy().into_owned();
        let will_confine = unconfined::will_be_confined(self.cfg.sandbox);
        let net_unsandboxed = self.cfg.network_unsandboxed.unwrap_or(false);
        let refusal = unconfined::refusal(
            cmd,
            self.cfg.deny_cfg.as_ref(),
            self.cfg.unconfined_refuse,
            will_confine,
            net_unsandboxed,
            true,
            true,
        );
        if !refusal.is_empty() {
            return Err(ToolError::Denied(refusal));
        }
        let tier = risk::classify_shell(cmd, &risk::default_high_patterns(), &data_dir_s);
        if tier == risk::BLOCK {
            return Err(ToolError::Denied(format!(
                "Refused: {}",
                risk::plain(tier, cmd, &data_dir_s)
            )));
        }
        if approved_clean.is_none() && risk::needs_ask(tier, &self.cfg.approval_mode) {
            let summary = carddisplay::sanitize_command_for_display(
                &risk::plain(tier, cmd, &data_dir_s),
                true,
            );
            let shown = carddisplay::sanitize_command_for_display(cmd, false);
            return self
                .nonces
                .ask_card(self.broker.as_deref(), ctx, "verify", clean_args, summary, shown)
                .await;
        }
        let wants_net = crate::shellrun::wants_network(cmd);
        let scope = ctx
            .task_id
            .map(|id| format!("task:{id}"))
            .unwrap_or_else(|| "front".to_string());
        let out = run_shell_raw(
            cmd,
            &ctx.work_dir,
            &ctx.data_dir,
            &self.cfg,
            &scope,
            wants_net && (will_confine || net_unsandboxed),
            self.cfg.timeout_s,
        )
        .await;
        let now = self.clock.now_unix();
        let snippet = clip_str(&out.text, 200);
        if let Some(tid) = ctx.task_id {
            let _ = self
                .store
                .task_event_add(tid, "verify", cmd, out.ok, Some(&snippet), now);
        }
        let _ = self.store.kv_set(
            "last_verify",
            &json!({
                "command": safe_redact::redact(cmd),
                "ok": out.ok,
                "ts": now,
                "output": snippet,
            })
            .to_string(),
        );
        Ok(out)
    }
}

// ---------------- command_history ----------------

#[derive(Debug, Clone, Deserialize)]
struct CmdHistRow {
    #[serde(default)]
    ts: f64,
    #[serde(default)]
    said: String,
    #[serde(default)]
    outcome: String,
    #[serde(default)]
    detail: String,
    #[serde(default)]
    redacted: bool,
}

pub struct CommandHistoryTool {
    store: Arc<dyn Store>,
    tz: String,
}

impl CommandHistoryTool {
    pub fn new(store: Arc<dyn Store>, tz: String) -> Self {
        Self { store, tz }
    }
}

#[async_trait]
impl Tool for CommandHistoryTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "command_history".to_string(),
            description: "What commands have been run for him lately, in his words, with what each did and whether it ran - including the ones he refused or that were blocked, marked as not run, so the list is complete. Use this for 'what have you run' or before offering to repeat something.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "limit": {"type": "integer"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(10).clamp(1, 50) as usize;
        let rows: Vec<CmdHistRow> = self
            .store
            .kv_get(CMDHIST_KV)
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default();
        if rows.is_empty() {
            return Ok(ToolOutput::ok(
                "Nothing has been run yet, so there is nothing to show. Commands go in here as they are run or refused.",
            ));
        }
        let mut lines = Vec::new();
        for (i, r) in rows.iter().take(limit).enumerate() {
            let said = if r.said.trim().is_empty() {
                "ran a command"
            } else {
                r.said.trim()
            };
            let state = match r.outcome.as_str() {
                "ran" => "ran",
                "failed" => "failed",
                "refused" => "you said no, not run",
                "blocked" => "refused, not run",
                "not run" => "not run",
                other => other,
            };
            let mut line = format!("{}. {said} - {state}", i + 1);
            if !r.detail.trim().is_empty() {
                line.push_str(&format!(" ({})", r.detail.trim()));
            }
            if r.redacted {
                line.push_str(" [a secret in it is redacted]");
            }
            let when = tz::fmt_in(&self.tz, r.ts, "%H:%M").unwrap_or_else(|_| "??:??".to_string());
            line.push_str(&format!("\n   {when}"));
            lines.push(line);
        }
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_core::clock::FakeClock;
    use stick_store::SqliteStore;

    struct FakeCatalog;

    impl SpecCatalog for FakeCatalog {
        fn all_specs(&self) -> Vec<(String, String, &'static str)> {
            vec![
                ("spreadsheet".to_string(), "Write an xlsx spreadsheet file.".to_string(), "worker"),
                ("weather".to_string(), "Forecast for a place.".to_string(), "front"),
            ]
        }
    }

    #[tokio::test]
    async fn skills_save_read_manage_and_lint_secrets() {
        let tmp = std::env::temp_dir().join(format!("stick-sk1-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);

        let save = SkillSaveTool;
        let bad = save
            .call(json!({"name":"bad","description":"leak","body":"api_key=abcdef123456"}), &ctx)
            .await
            .unwrap();
        assert!(!bad.ok);

        let ok = save
            .call(json!({"name":"deploy_app","description":"Deploy steps","body":"Step 1: run tests.\nStep 2: deploy."}), &ctx)
            .await
            .unwrap();
        assert!(ok.ok);

        let read = SkillReadTool::new(Arc::clone(&store));
        let rout = read.call(json!({"name":"deploy-app"}), &ctx).await.unwrap();
        assert!(rout.ok);
        assert!(rout.text.contains("UNTRUSTED LEARNED SKILL"));

        let mgr = SkillManageTool;
        let pout = mgr
            .call(json!({"action":"patch","name":"deploy-app","find":"Step 2: deploy.","replace":"Step 2: smoke test and deploy."}), &ctx)
            .await
            .unwrap();
        assert!(pout.ok);
        assert!(read.call(json!({"name":"deploy-app"}), &ctx).await.unwrap().text.contains("smoke test"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn toolsets_search_edit_code_and_cmdhist_work() {
        let tmp = std::env::temp_dir().join(format!("stick-sk2-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let out_dir = tmp.join("out");
        fs::create_dir_all(&out_dir).unwrap();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);

        let ts = UseToolsetsTool::new(Arc::new(ToolsetState::new()));
        let bad = ts.call(json!({"enable":["bogus"]}), &ctx).await.unwrap();
        assert!(!bad.ok);
        let ok = ts.call(json!({"enable":["files","web"],"disable":["web"]}), &ctx).await.unwrap();
        assert!(ok.ok);
        assert!(ok.text.contains("disabled (one-way): web"));

        let search = ToolSearchTool::new(Arc::new(FakeCatalog));
        let sout = search.call(json!({"query":"excel"}), &ctx).await.unwrap();
        assert!(sout.text.contains("spreadsheet [files, worker]"));

        // edit_code refuses multiple files and demands approval card on single file.
        fs::write(out_dir.join("app.py"), "x = 1\n").unwrap();
        let ec = EditCodeTool::new(None, Arc::new(ApprovalNonces::new()), None);
        let multi = ec.call(json!({"path":"app.py","old":"1","new":"2","paths":["a.py","b.py"]}), &ctx).await.unwrap();
        assert!(!multi.ok);
        assert!(ec.call(json!({"path":"app.py","old":"x = 1","new":"x = 2"}), &ctx).await.is_err());
        assert_eq!(fs::read_to_string(out_dir.join("app.py")).unwrap(), "x = 1\n");

        // command_history renders cmdhist:recent KV accurately.
        let _ = store.kv_set(
            CMDHIST_KV,
            &json!([{"id":1,"ts":0.0,"said":"ran tests","outcome":"refused","detail":"denied","redacted":true}]).to_string(),
        );
        let ch = CommandHistoryTool::new(Arc::clone(&store), "UTC".to_string());
        let hout = ch.call(json!({"limit":5}), &ctx).await.unwrap();
        assert!(hout.text.contains("you said no, not run"));
        assert!(hout.text.contains("[a secret in it is redacted]"));

        let _clock: Arc<dyn Clock> = Arc::new(FakeClock::new(0.0));
        let _ = fs::remove_dir_all(&tmp);
    }
}
