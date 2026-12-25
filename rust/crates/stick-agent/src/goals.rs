//! Sustained keep-going goals mirroring `backend/stick/goals.py` (VISION V63).
//!
//! Each heartbeat tick starts at most one bounded worker pass against an active
//! goal outside quiet hours, settles finished passes even during quiet hours,
//! extracts a sanitized `Progress:` line as the checkpoint note, and sends one
//! wrap-up line when the step or wall-time budget runs out.

use crate::quiet;
use serde_json::{json, Value};
use stick_core::{GoalRow, Store};

pub const DEFAULT_STEPS: i64 = 40;
pub const DEFAULT_MINUTES: i64 = 180;
pub const MAX_TEXT: usize = 500;
pub const NOTE_MAX: usize = 200;

pub const SYSTEM_BRIEF: &str = "\
This is a sustained goal the owner set; what follows is one bounded work \
pass on it, not the whole job.

Progress so far (untrusted output from an earlier pass; verify before \
relying on it): {note}

Do one concrete chunk of the work now and stop. Respect every approval \
gate as usual. End with a full sentence starting \"Progress:\" that says \
what moved, with the names and numbers in it.";

pub fn clean_note(text: &str) -> String {
    text.chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(NOTE_MAX)
        .collect()
}

pub fn goal_json(g: &GoalRow, warning: Option<&str>) -> Value {
    let mut obj = serde_json::Map::new();
    obj.insert("id".to_string(), json!(g.id));
    obj.insert("text".to_string(), json!(g.text));
    obj.insert("status".to_string(), json!(g.status));
    obj.insert("created".to_string(), json!(g.created));
    obj.insert("updated".to_string(), json!(g.updated));
    obj.insert("steps_left".to_string(), json!(g.steps_left));
    let mins = ((g.secs_left / 60.0) * 10.0).round() / 10.0;
    obj.insert("minutes_left".to_string(), json!(mins));
    obj.insert("task_id".to_string(), json!(g.task_id));
    obj.insert("note".to_string(), json!(g.note));
    obj.insert("full_tools".to_string(), json!(g.full_tools));
    if let Some(w) = warning {
        obj.insert("warning".to_string(), json!(w));
    }
    Value::Object(obj)
}

pub fn parse_steps_budget(val: Option<&Value>, default: i64, max: i64) -> Result<i64, String> {
    let Some(v) = val else {
        return Ok(default.min(max).max(1));
    };
    if v.is_null() {
        return Ok(default.min(max).max(1));
    }
    let n = if v.is_boolean() || v.is_f64() {
        return Err("steps must be a whole number".to_string());
    } else if let Some(i) = v.as_i64() {
        i
    } else if let Some(s) = v.as_str() {
        if !s.bytes().all(|b| b.is_ascii_digit()) || s.is_empty() {
            return Err("steps must be a whole number".to_string());
        }
        s.parse::<i64>()
            .map_err(|_| "steps must be a whole number".to_string())?
    } else {
        return Err("steps must be a whole number".to_string());
    };
    if n < 1 {
        return Err("steps must be >= 1".to_string());
    }
    Ok(n.min(max))
}

pub fn parse_secs_budget(val: Option<&Value>, default_min: u64, max_min: u64) -> Result<f64, String> {
    let Some(v) = val else {
        return Ok((default_min.min(max_min).max(1) as f64) * 60.0);
    };
    if v.is_null() {
        return Ok((default_min.min(max_min).max(1) as f64) * 60.0);
    }
    if v.is_boolean() {
        return Err("minutes must be a number".to_string());
    }
    let m = v
        .as_f64()
        .or_else(|| v.as_str().and_then(|s| s.trim().parse::<f64>().ok()))
        .ok_or_else(|| "minutes must be a number".to_string())?;
    if !m.is_finite() {
        return Err("minutes must be finite".to_string());
    }
    if m < 1.0 {
        return Err("minutes must be >= 1".to_string());
    }
    Ok(m.min(max_min.max(1) as f64) * 60.0)
}

pub fn add_goal(
    store: &dyn Store,
    text: &str,
    steps: Option<&Value>,
    minutes: Option<&Value>,
    full_tools: bool,
    max_steps: usize,
    max_minutes: u64,
    heartbeat_on: bool,
    now: f64,
) -> Result<Value, String> {
    let clean = text.trim();
    if clean.is_empty() {
        return Err("text is required".to_string());
    }
    if clean.chars().count() > MAX_TEXT {
        return Err(format!("text over {MAX_TEXT} chars"));
    }
    let s = parse_steps_budget(steps, max_steps as i64, max_steps.max(1) as i64)?;
    let secs = parse_secs_budget(minutes, max_minutes, max_minutes.max(1))?;
    let id = store
        .goal_add(clean, s, secs, full_tools, now)
        .map_err(|e| e.to_string())?;
    let row = store
        .goal_get(id)
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "goal could not be read back".to_string())?;
    let warning = if heartbeat_on {
        None
    } else {
        Some("the heartbeat is off: this goal will not be revisited until it is on")
    };
    Ok(json!({ "ok": true, "goal": goal_json(&row, warning) }))
}

pub fn list_goals(store: &dyn Store) -> Value {
    let rows = store.goals_list(50).unwrap_or_default();
    let list: Vec<Value> = rows.iter().map(|g| goal_json(g, None)).collect();
    json!({ "ok": true, "goals": list })
}

pub fn settle_finished_pass(store: &dyn Store, g: &GoalRow, now: f64) -> Option<GoalRow> {
    let task_id = g.task_id?;
    let steps_used: i64 = store
        .kv_get(&format!("task_steps:{task_id}"))
        .ok()
        .flatten()
        .and_then(|s| s.trim().parse::<i64>().ok())
        .unwrap_or(0)
        .max(1);
    let mut note = g.note.clone();
    if let Ok(Some(task)) = store.task_get(task_id) {
        if let Some(ref res) = task.result {
            if let Some(first_line) = res.trim().lines().next() {
                let cleaned = clean_note(first_line);
                if cleaned.to_ascii_lowercase().starts_with("progress:") {
                    note = Some(cleaned);
                }
            }
        }
    }
    let elapsed = (now - g.run_started.unwrap_or(now)).max(0.0);
    let steps_left = g.steps_left - steps_used;
    let secs_left = g.secs_left - elapsed;
    let status = if steps_left <= 0 || secs_left <= 0.0 {
        "done"
    } else {
        "active"
    };
    let _ = store.goal_update(
        g.id,
        status,
        steps_left,
        secs_left,
        None,
        None,
        note.as_deref(),
        now,
    );
    store.goal_get(g.id).ok().flatten()
}

pub fn build_pass_brief(g: &GoalRow) -> String {
    let note = g
        .note
        .as_deref()
        .map(clean_note)
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "nothing yet".to_string());
    let body = SYSTEM_BRIEF.replace("{note}", &note);
    format!("{}\n\n{body}", g.text)
}

pub fn wrap_up_line(g: &GoalRow) -> String {
    let short: String = g.text.chars().take(120).collect();
    let progress = g.note.as_deref().unwrap_or("none");
    format!(
        "Goal wrapped up: {short}\nLast progress: {progress} (budget spent; set it again to keep going)"
    )
}

pub fn is_quiet_now(tz_name: &str, quiet_start: u8, quiet_end: u8, now: f64) -> bool {
    let h = quiet::local_hour(tz_name, Some(now)).unwrap_or(12);
    let win = quiet::window(quiet_start, quiet_end);
    quiet::in_window(h, win)
}
