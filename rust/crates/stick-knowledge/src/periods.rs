//! The day and week fold, derived and never destructive, ported from
//! `backend/stick/periods.py`.

use crate::open_db;
use std::future::Future;
use stick_core::Store;
use stick_safety::crypto::{hex_encode, sha256};

pub const CALLS: u32 = 8;
pub const INPUT_TOKENS: u64 = 60_000;
pub const MAX_CALLS: u32 = 24;
pub const MAX_INPUT_TOKENS: u64 = 240_000;
pub const RAISES: u32 = 2;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FoldError {
    NightCeiling(String),
    UnknownUsage(String),
}

#[derive(Debug, Clone)]
pub struct NightGate {
    pub calls: u32,
    pub tokens: u64,
    pub raises: u32,
    pub unknown: bool,
    pub limit_calls: u32,
    pub limit_tokens: u64,
}

impl Default for NightGate {
    fn default() -> Self {
        Self {
            calls: 0,
            tokens: 0,
            raises: 0,
            unknown: false,
            limit_calls: CALLS,
            limit_tokens: INPUT_TOKENS,
        }
    }
}

pub fn estimate_tokens(text: &str) -> u64 {
    std::cmp::max(1, (text.as_bytes().len() / 3) as u64)
}

/// Midnight to midnight for YYYY-MM-DD (UTC-based day bounds; the owner-day
/// label comes from the configured timezone at call sites).
pub fn day_bounds(day: &str) -> Result<(f64, f64), String> {
    let p: Vec<i64> = day
        .split('-')
        .map(|s| s.parse().map_err(|_| format!("bad day: {day}")))
        .collect::<Result<_, _>>()?;
    if p.len() != 3 {
        return Err(format!("bad day: {day}"));
    }
    let start = stick_core::dates::days_from_civil(p[0], p[1] as u32, p[2] as u32) as f64 * 86_400.0;
    Ok((start, start + 86_400.0))
}

pub fn week_days(day: &str) -> Result<Vec<String>, String> {
    let p: Vec<i64> = day
        .split('-')
        .map(|s| s.parse().map_err(|_| format!("bad day: {day}")))
        .collect::<Result<_, _>>()?;
    if p.len() != 3 {
        return Err(format!("bad day: {day}"));
    }
    let (y, m, d) = (p[0], p[1] as u32, p[2] as u32);
    // Monday=1..Sunday=7, Sunday is 0 in weekday_sun0
    let wd = stick_core::dates::weekday_sun0(y, m, d);
    let mon_back = if wd == 0 { 6 } else { wd - 1 };
    let mon = stick_core::dates::days_from_civil(y, m, d) - mon_back as i64;
    Ok((0..7)
        .map(|i| {
            let (yy, mm, dd) = stick_core::dates::civil_from_days(mon + i);
            format!("{yy:04}-{mm:02}-{dd:02}")
        })
        .collect())
}

pub fn input_hash(rows: &[(i64, String, String)]) -> String {
    let mut data = Vec::new();
    for (id, role, content) in rows {
        data.extend_from_slice(format!("{id}\x1f{role}\x1f{content}\n").as_bytes());
    }
    hex_encode(&sha256(&data))[..32].to_string()
}

pub fn transcript(rows: &[(i64, String, String)], cap: usize) -> String {
    let mut lines = Vec::new();
    let mut used = 0usize;
    for (_id, role, content) in rows {
        let who = if role == "user" { "him" } else { "me" };
        let line = format!("{who}: {}", content.trim());
        if used + line.chars().count() > cap {
            lines.push("... (the rest of the day is in the record)".to_string());
            break;
        }
        used += line.chars().count();
        lines.push(line);
    }
    lines.join("\n")
}

pub const PROMPT: &str = "Summarise ONE day of a chat between an owner and his agent, for a rollup that will be read later instead of the whole day. Write only what happened in these messages. Keep every name, number, date, code and ID exactly as written. Keep his uncertainty: if he said might, maybe, I think or not sure, the claim keeps that word and is not written as fact. Keep a negation with what it forbids and a condition with what it qualifies. No next steps, to-dos or plans. Under 200 words, plain text.";
pub const WEEK_PROMPT: &str = "Summarise ONE week of a chat between an owner and his agent, from that week's day summaries, for a rollup that will be read later instead of the days. Write only what happened. Keep every name, number, date, code and ID exactly as written. Keep his uncertainty: might, maybe, I think, not sure stay in the claim. Keep a negation with what it forbids and a condition with what it qualifies. No next steps, to-dos or plans. Under 250 words, plain text.";

fn day_rows(store: &dyn Store, start: f64, end: f64) -> Vec<(i64, String, String)> {
    let Ok(conn) = open_db(store) else {
        return Vec::new();
    };
    let Ok(mut stmt) = conn.prepare(
        "SELECT id, role, content FROM messages WHERE session='chat' AND ts>=? AND ts<=? ORDER BY id",
    ) else {
        return Vec::new();
    };
    stmt.query_map(rusqlite::params![start, end], |r| {
        Ok((r.get(0)?, r.get(1)?, r.get(2)?))
    })
    .map(|rows| rows.filter_map(Result::ok).collect())
    .unwrap_or_default()
}

fn period_get(store: &dyn Store, kind: &str, key: &str) -> Option<(i64, String, String, String, i64, String)> {
    let conn = open_db(store).ok()?;
    conn.query_row(
        "SELECT id, body, source_ids, input_hash, tokens, model FROM memory_periods WHERE kind=? AND key=?",
        rusqlite::params![kind, key],
        |r| {
            Ok((
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
            ))
        },
    )
    .ok()
}

fn period_put(
    store: &dyn Store,
    kind: &str,
    key: &str,
    body: &str,
    source_ids: &[i64],
    hash: &str,
    tokens: u64,
    model: &str,
    now: f64,
) -> Result<(), String> {
    let conn = open_db(store)?;
    let ids = serde_json::to_string(source_ids).unwrap_or_else(|_| "[]".to_string());
    conn.execute(
        "INSERT INTO memory_periods(kind, key, body, source_ids, input_hash, tokens, model, created) \
         VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(kind, key) DO UPDATE SET \
         body=excluded.body, source_ids=excluded.source_ids, input_hash=excluded.input_hash, \
         tokens=excluded.tokens, model=excluded.model, created=excluded.created",
        rusqlite::params![kind, key, body, ids, hash, tokens as i64, model, now],
    )
    .map_err(|e| e.to_string())?;
    Ok(())
}

/// Check the pre-call ceiling; returns the estimate or a typed refusal.
pub fn gate_check(gate: &mut NightGate, prompt: &str, text: &str, label: &str) -> Result<u64, FoldError> {
    if gate.unknown {
        return Err(FoldError::UnknownUsage(
            "the provider did not report usage, so the night stopped rather than spend blind".to_string(),
        ));
    }
    let est = estimate_tokens(prompt) + estimate_tokens(text);
    let raised = gate.limit_calls > CALLS || gate.limit_tokens > INPUT_TOKENS;
    let mut over = gate.calls + 1 > gate.limit_calls || gate.tokens + est > gate.limit_tokens;
    if over && gate.raises < RAISES {
        if gate.calls + 1 <= MAX_CALLS && gate.tokens + est <= MAX_INPUT_TOKENS {
            gate.raises += 1;
            gate.limit_calls = MAX_CALLS;
            gate.limit_tokens = MAX_INPUT_TOKENS;
            over = false;
        }
    }
    if over {
        let ceiling_refused = gate.calls + 1 > MAX_CALLS || gate.tokens + est > MAX_INPUT_TOKENS;
        let (where_, caps) = if raised || ceiling_refused {
            ("ceiling", (MAX_CALLS, MAX_INPUT_TOKENS))
        } else {
            ("limit", (gate.limit_calls, gate.limit_tokens))
        };
        return Err(FoldError::NightCeiling(format!(
            "the night hit its {where_} before {label}: {} calls and {} input tokens spent, and this call would add {est} (the {where_} is {} calls, {} input tokens)",
            gate.calls, gate.tokens, caps.0, caps.1
        )));
    }
    gate.calls += 1;
    gate.tokens += est;
    Ok(est)
}

pub fn gate_record_usage(gate: &mut NightGate, est: u64, got: Option<u64>) -> Result<(), FoldError> {
    match got {
        Some(g) if g > 0 => {
            gate.tokens = gate.tokens.saturating_sub(est).saturating_add(g);
            Ok(())
        }
        _ => {
            gate.unknown = true;
            Err(FoldError::UnknownUsage(
                "the provider returned no usage for this call".to_string(),
            ))
        }
    }
}

/// Fold one day. -> (status, note): folded | skipped | refused | failed.
pub async fn fold_day<F, Fut>(
    store: &dyn Store,
    day: Option<&str>,
    tz: &str,
    now: f64,
    gate: &mut NightGate,
    model: &str,
    chat: F,
) -> (String, String)
where
    F: Fn(String, String) -> Fut,
    Fut: Future<Output = Result<(String, Option<u64>), String>>,
{
    let day_owned = match day {
        Some(d) => d.to_string(),
        None => stick_core::tz::day_offset(tz, now, 1).unwrap_or_else(|_| "1970-01-01".to_string()),
    };
    let day = day_owned.as_str();
    let Ok((start, end)) = day_bounds(day) else {
        return ("failed".to_string(), format!("bad day {day}"));
    };
    let rows = day_rows(store, start, end);
    if rows.is_empty() {
        return ("skipped".to_string(), format!("nothing was said on {day}"));
    }
    let digest = input_hash(&rows);
    if let Some(existing) = period_get(store, "day", day) {
        if existing.3 == digest {
            return (
                "skipped".to_string(),
                format!("{day} is already folded and the day has not changed"),
            );
        }
    }
    let text = transcript(&rows, 12_000);
    let est = match gate_check(gate, PROMPT, &text, day) {
        Ok(e) => e,
        Err(FoldError::NightCeiling(m)) | Err(FoldError::UnknownUsage(m)) => {
            return ("limited".to_string(), m)
        }
    };
    let (body, got) = match chat(PROMPT.to_string(), text.clone()).await {
        Ok(v) => v,
        Err(e) => {
            return ("failed".to_string(), format!("the model call failed for {day}: {e}"));
        }
    };
    if let Err(e) = gate_record_usage(gate, est, got) {
        let m = match e {
            FoldError::NightCeiling(m) | FoldError::UnknownUsage(m) => m,
        };
        return ("limited".to_string(), m);
    }
    if body.trim().is_empty() {
        return ("failed".to_string(), format!("the model answered nothing for {day}"));
    }
    if input_hash(&day_rows(store, start, end)) != digest {
        return (
            "refused".to_string(),
            format!("{day} changed while it was being folded, so nothing was written; the day is intact and the next night will fold it"),
        );
    }
    let ids: Vec<i64> = rows.iter().map(|r| r.0).collect();
    let spent = got.unwrap_or(0);
    if let Err(e) = period_put(store, "day", day, body.trim(), &ids, &digest, spent, model, now) {
        return ("failed".to_string(), e);
    }
    (
        "folded".to_string(),
        format!("{day}: {} messages, {spent} tokens", rows.len()),
    )
}

/// Fold one week from its day folds.
pub async fn fold_week<F, Fut>(
    store: &dyn Store,
    day: Option<&str>,
    tz: &str,
    now: f64,
    gate: &mut NightGate,
    model: &str,
    chat: F,
) -> (String, String)
where
    F: Fn(String, String) -> Fut,
    Fut: Future<Output = Result<(String, Option<u64>), String>>,
{
    let day_owned = match day {
        Some(d) => d.to_string(),
        None => stick_core::tz::day_offset(tz, now, 1).unwrap_or_else(|_| "1970-01-01".to_string()),
    };
    let day = day_owned.as_str();
    let Ok(days) = week_days(day) else {
        return ("failed".to_string(), format!("bad day {day}"));
    };
    let mut folded = Vec::new();
    for k in &days {
        if let Some(row) = period_get(store, "day", k) {
            if !row.1.trim().is_empty() {
                folded.push((k.clone(), row.0, row.1));
            }
        }
    }
    if folded.is_empty() {
        return (
            "skipped".to_string(),
            format!("no day in the week of {day} was folded"),
        );
    }
    let text = folded
        .iter()
        .map(|(k, _, body)| format!("{k}: {body}"))
        .collect::<Vec<_>>()
        .join("\n\n");
    let hash_input = folded
        .iter()
        .map(|(k, _, body)| format!("{k}\x1f{body}"))
        .collect::<Vec<_>>()
        .join("\n");
    let digest = hex_encode(&sha256(hash_input.as_bytes()))[..32].to_string();
    let key = &days[0];
    if let Some(existing) = period_get(store, "week", key) {
        if existing.3 == digest {
            return (
                "skipped".to_string(),
                format!("the week of {key} is already folded and unchanged"),
            );
        }
    }
    let est = match gate_check(gate, WEEK_PROMPT, &text, key) {
        Ok(e) => e,
        Err(FoldError::NightCeiling(m)) | Err(FoldError::UnknownUsage(m)) => {
            return ("limited".to_string(), m)
        }
    };
    let (body, got) = match chat(WEEK_PROMPT.to_string(), text.clone()).await {
        Ok(v) => v,
        Err(e) => {
            return ("failed".to_string(), format!("the model call failed for week of {key}: {e}"));
        }
    };
    if let Err(FoldError::NightCeiling(m) | FoldError::UnknownUsage(m)) = gate_record_usage(gate, est, got) {
        return ("limited".to_string(), m);
    }
    if body.trim().is_empty() {
        return (
            "failed".to_string(),
            format!("the model answered nothing for the week of {key}"),
        );
    }
    // re-hash the folded days
    let mut now_input = Vec::new();
    for (k, _, _) in &folded {
        let b = period_get(store, "day", k).map(|r| r.1).unwrap_or_default();
        now_input.push(format!("{k}\x1f{b}"));
    }
    let now_digest = hex_encode(&sha256(now_input.join("\n").as_bytes()))[..32].to_string();
    if now_digest != digest {
        return (
            "refused".to_string(),
            format!("the week of {key} changed while it was being folded, so nothing was written; the days are intact"),
        );
    }
    let ids: Vec<i64> = folded.iter().map(|(_, id, _)| *id).collect();
    let spent = got.unwrap_or(0);
    if let Err(e) = period_put(store, "week", key, body.trim(), &ids, &digest, spent, model, now) {
        return ("failed".to_string(), e);
    }
    (
        "folded".to_string(),
        format!("week of {key}: {} days, {spent} tokens", folded.len()),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn day_bounds_hash_week_and_gate_fail_closed() {
        assert_eq!(estimate_tokens(""), 1);
        assert_eq!(estimate_tokens(&"a".repeat(300)), 100);
        let (s, e) = day_bounds("2025-12-25").unwrap();
        assert_eq!(e - s, 86400.0);
        let h1 = input_hash(&[(1, "user".into(), "hi".into())]);
        let h2 = input_hash(&[(1, "user".into(), "hi".into())]);
        assert_eq!(h1, h2);
        assert_eq!(h1.len(), 32);
        let week = week_days("2025-12-25").unwrap();
        assert_eq!(week[0], "2025-12-22");
        assert_eq!(week[6], "2025-12-28");

        let mut gate = NightGate::default();
        let est = gate_check(&mut gate, "p", "text", "day").unwrap();
        assert_eq!(gate.calls, 1);
        // unknown usage closes the gate
        assert!(matches!(
            gate_record_usage(&mut gate, est, None),
            Err(FoldError::UnknownUsage(_))
        ));
        assert!(matches!(
            gate_check(&mut gate, "p", "text", "next"),
            Err(FoldError::UnknownUsage(_))
        ));
        // the ceiling is checked before the call and a raise never exceeds it
        let mut g2 = NightGate::default();
        g2.calls = MAX_CALLS;
        g2.limit_calls = MAX_CALLS;
        assert!(matches!(
            gate_check(&mut g2, "p", "text", "x"),
            Err(FoldError::NightCeiling(_))
        ));
    }
}
