//! Page watches wired to `stick_web::pagewatch`, `stick_web::webread`, and
//! `stick_core::Store` (`watches` table), plus deterministic `"stop watching ..."`
//! interception before any model call.

use async_trait::async_trait;
use serde_json::{json, Value};
use std::sync::Arc;
use std::time::Duration;
use stick_core::clock::Clock;
use stick_core::{AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec, WatchRow};
use stick_web::egress::Egress;
use stick_web::pagewatch::{self, FOCUS_MAX, IGNORE_MAX, TEXT_MAX};
use stick_web::webread::{read_page, ReadOptions};

/// Match deterministic plain-word `"stop watching <target>"` requests.
pub fn match_stop_watch(text: &str, is_forwarded: bool) -> Option<String> {
    if is_forwarded {
        return None;
    }
    let trimmed = text.trim();
    let low = trimmed.to_ascii_lowercase();
    for prefix in [
        "stop watching ",
        "cancel watch ",
        "remove watch ",
        "delete watch ",
        "unwatch ",
    ] {
        if let Some(rest) = low.strip_prefix(prefix) {
            let target = trimmed[prefix.len()..]
                .trim()
                .trim_end_matches(['.', '!', '?'])
                .trim();
            let _ = rest;
            if !target.is_empty() {
                return Some(target.to_string());
            }
        }
    }
    None
}

/// What to say when nothing matched what he asked to stop watching.
pub fn nothing_matched(store: &dyn Store, target: &str) -> String {
    let names: Vec<String> = store
        .watches_active()
        .unwrap_or_default()
        .iter()
        .map(|w| w.topic.clone().unwrap_or_else(|| w.url.clone()))
        .collect();
    if names.is_empty() {
        return "I am not watching anything.".to_string();
    }
    format!(
        "Nothing I am watching matches '{target}'. I am watching: {}.",
        names.join(", ")
    )
}

/// Stop matching active watches by numeric ID, URL substring, or topic overlap.
pub fn stop_matching_watches(store: &dyn Store, target: &str) -> Vec<WatchRow> {
    let active = store.watches_active().unwrap_or_default();
    let low = target.trim().to_ascii_lowercase();
    let id_target = low
        .strip_prefix('#')
        .unwrap_or(&low)
        .parse::<i64>()
        .ok();
    // "Stop watching that" is clear when there is only one thing.
    let only_one = active.len() == 1 && matches!(low.as_str(), "that" | "it" | "this");
    let mut stopped = Vec::new();
    for w in active {
        let hit = if only_one {
            true
        } else if let Some(tid) = id_target {
            w.id == tid
        } else if low == "all" || low == "everything" {
            true
        } else {
            w.url.to_ascii_lowercase().contains(&low)
                || w.topic
                    .as_deref()
                    .map(|t| t.to_ascii_lowercase().contains(&low))
                    .unwrap_or(false)
                || w.pattern
                    .as_deref()
                    .map(|p| p.to_ascii_lowercase().contains(&low))
                    .unwrap_or(false)
        };
        if hit && store.watch_stop(w.id).unwrap_or(false) {
            stopped.push(w);
        }
    }
    stopped
}

/// Evaluate one fetched page body against a `WatchRow` using `stick_web::pagewatch`.
/// Returns `Some(alert_message)` only when a real (non-noise) change or rule hit fires.
pub fn evaluate_watch(w: &WatchRow, status: u16, raw_body: &str, now: f64) -> (Option<String>, String, String, bool) {
    let ignore = w
        .ignore_text
        .as_deref()
        .map(|s| pagewatch::phrases_str(s, IGNORE_MAX))
        .unwrap_or_default();
    let focus = w
        .focus_text
        .as_deref()
        .map(|s| s.chars().take(FOCUS_MAX).collect::<String>())
        .unwrap_or_default();
    let visible = pagewatch::view(raw_body, &ignore, &focus).join("\n");
    let clipped: String = visible.chars().take(TEXT_MAX).collect();
    let fp = pagewatch::fingerprint(&clipped);
    let label = w
        .topic
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or(&w.url);

    // First baseline check records state without alerting.
    let Some(prev_fp) = w.state.as_deref() else {
        return (None, fp, clipped, false);
    };

    let cooldown_ok = w.cooldown_seconds <= 0 || (now - w.last_fired) >= w.cooldown_seconds as f64;
    if w.mode == "rule" {
        if let Some(cond) = w.pattern.as_deref() {
            if let Some(rule) = pagewatch::rule(cond) {
                if let Some(judged) = pagewatch::judge(&rule, &clipped) {
                    if judged.met && cooldown_ok {
                        let desc = pagewatch::describe(&rule);
                        let msg = format!(
                            "Watch triggered for {label}: {desc} (value: {}).",
                            judged.value
                        );
                        return (Some(msg), fp, clipped, true);
                    }
                    return (None, fp, clipped, false);
                }
            }
        }
    }

    if fp == prev_fp {
        return (None, fp, clipped, false);
    }
    if !cooldown_ok {
        return (None, fp, clipped, false);
    }
    let old_text = w.last_text.as_deref().unwrap_or("");
    let changed = pagewatch::diff(old_text, &clipped, 3);
    if changed.is_empty() {
        return (None, fp, clipped, false);
    }
    let _ = status;
    let msg = format!("Change on {label}: {changed}");
    (Some(msg), fp, clipped, true)
}

/// Poll all due watches through `egress` and return `(watch_id, alert_text)` pairs.
pub async fn tick_watches(
    store: &dyn Store,
    egress: &Egress,
    allowed_hosts: &[String],
    now: f64,
) -> Vec<(i64, String)> {
    let due = store.watches_due(now).unwrap_or_default();
    let mut alerts = Vec::new();
    let opts = ReadOptions {
        timeout: Duration::from_secs(15),
        readable: false, // pagewatch::view parses block HTML directly
        allowed: allowed_hosts.to_vec(),
    };
    for w in due {
        let page = read_page(egress, &w.url, &opts).await;
        if !page.ok {
            let fails = w.failures + 1;
            let backoff = (w.every_seconds as f64 * (2f64.powi((fails - 1).min(5) as i32)))
                .min(86_400.0);
            let _ = store.watch_update_state(
                w.id,
                w.state.as_deref(),
                w.last_text.as_deref(),
                page.status as i64,
                fails,
                now + backoff,
                None,
            );
            continue;
        }
        let (alert, fp, clipped, fired) = evaluate_watch(&w, page.status, &page.text, now);
        let lf = if fired { Some(now) } else { None };
        let _ = store.watch_update_state(
            w.id,
            Some(&fp),
            Some(&clipped),
            page.status as i64,
            0,
            now + w.every_seconds.max(60) as f64,
            lf,
        );
        if let Some(msg) = alert {
            alerts.push((w.id, msg));
        }
    }
    alerts
}

pub struct WatchAddTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl WatchAddTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for WatchAddTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "watch_add".to_string(),
            description: "Watch a web page for real changes or a plain condition (e.g. 'price below 2000', '\"Sold out\" disappears'), ignoring clocks and noise.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "url": { "type": "string" },
                    "topic": { "type": "string" },
                    "condition": { "type": "string" },
                    "every_minutes": { "type": "integer", "minimum": 1 },
                    "cooldown_minutes": { "type": "integer", "minimum": 0 },
                    "focus": { "type": "string" },
                    "ignore": { "type": "string" }
                },
                "required": ["url"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let url = args
            .get("url")
            .and_then(Value::as_str)
            .ok_or_else(|| ToolError::InvalidArgs("missing url".to_string()))?;
        let cond = args.get("condition").and_then(Value::as_str).map(str::trim);
        let (mode, pattern) = match cond.filter(|s| !s.is_empty()) {
            Some(c) if pagewatch::rule(c).is_some() => ("rule", Some(c)),
            Some(c) => ("change", Some(c)),
            None => ("change", None),
        };
        let every_s = args
            .get("every_minutes")
            .and_then(Value::as_i64)
            .unwrap_or(60)
            .max(1)
            * 60;
        let cooldown_s = args
            .get("cooldown_minutes")
            .and_then(Value::as_i64)
            .unwrap_or(60)
            .max(0)
            * 60;
        let topic = args.get("topic").and_then(Value::as_str);
        let focus = args.get("focus").and_then(Value::as_str);
        let ignore = args.get("ignore").and_then(Value::as_str);
        let now = self.clock.now_unix();
        let id = self
            .store
            .watch_add(
                url,
                mode,
                pattern,
                every_s,
                now,
                None,
                cooldown_s,
                false,
                "url",
                topic,
                ignore,
                focus,
                now,
            )
            .map_err(|e| ToolError::Failed(e.to_string()))?;
        let label = topic.unwrap_or(url);
        let rule_note = pattern
            .and_then(pagewatch::rule)
            .map(|r| format!(" (rule: {})", pagewatch::describe(&r)))
            .unwrap_or_default();
        Ok(ToolOutput::ok(format!(
            "Watching {label} every {} min{rule_note} (watch #{id}).",
            every_s / 60
        )))
    }
}

pub struct WatchListTool {
    store: Arc<dyn Store>,
}

impl WatchListTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for WatchListTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "watch_list".to_string(),
            description: "List active page watches.".to_string(),
            parameters: json!({ "type": "object", "properties": {} }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let rows = self.store.watches_active().unwrap_or_default();
        if rows.is_empty() {
            return Ok(ToolOutput::ok("No active watches."));
        }
        let lines: Vec<String> = rows
            .iter()
            .map(|w| {
                let label = w.topic.as_deref().filter(|s| !s.is_empty()).unwrap_or(&w.url);
                let pat = w
                    .pattern
                    .as_deref()
                    .filter(|s| !s.is_empty())
                    .map(|p| format!(" [{p}]"))
                    .unwrap_or_default();
                format!("- {} (every {} min){pat}", label, w.every_seconds / 60)
            })
            .collect();
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

pub struct WatchStopTool {
    store: Arc<dyn Store>,
}

impl WatchStopTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for WatchStopTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "watch_stop".to_string(),
            description: "Stop an active watch by ID, URL, or topic.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "target": { "type": "string" }
                },
                "required": ["target"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let target = args
            .get("target")
            .and_then(Value::as_str)
            .ok_or_else(|| ToolError::InvalidArgs("missing target".to_string()))?;
        let stopped = stop_matching_watches(self.store.as_ref(), target);
        if stopped.is_empty() {
            Ok(ToolOutput::ok(nothing_matched(self.store.as_ref(), target)))
        } else {
            let names: Vec<String> = stopped
                .iter()
                .map(|w| w.topic.clone().unwrap_or_else(|| w.url.clone()))
                .collect();
            Ok(ToolOutput::ok(format!("Stopped watching: {}.", names.join(", "))))
        }
    }
}

#[cfg(test)]
mod wording_tests {
    use super::*;

    #[test]
    fn stopping_a_watch_is_answered_in_plain_words() {
        let dir = std::env::temp_dir().join(format!("stick-watchwords-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let store = stick_store::SqliteStore::open(&dir).unwrap();
        assert!(stop_matching_watches(&store, "that").is_empty());
        assert_eq!(nothing_matched(&store, "that"), "I am not watching anything.");
        store
            .watch_add("https://example.com/a", "change", None, 600, 1.0, None, 0, false, "page", Some("rail fares"), None, None, 1.0)
            .unwrap();
        assert!(nothing_matched(&store, "buses").contains("I am watching: "));
        assert_eq!(stop_matching_watches(&store, "it").len(), 1);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
