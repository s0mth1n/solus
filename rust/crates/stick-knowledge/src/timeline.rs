//! What it learned in a period, in the owner's words, ported from
//! `backend/stick/timeline.py`.

use crate::open_db;
use regex::Regex;
use stick_core::Store;

pub const LIMIT: usize = 40;

fn safe(text: &str) -> String {
    stick_safety::redact::redact(text)
}

fn day_of(ts: f64, tz: &str) -> String {
    if ts <= 0.0 {
        "no date".to_string()
    } else {
        stick_core::tz::day_in(tz, ts).unwrap_or_else(|_| "no date".to_string())
    }
}

fn days_from_civil(y: i64, m: u32, d: u32, tz: &str) -> f64 {
    let zone = stick_core::tz::resolve_zone(tz).unwrap_or_else(|_| stick_core::tz::Zone::utc());
    zone.to_unix(y, m, d, 0, 0, 0)
}

fn format_when(ts: f64, tz: &str) -> String {
    if ts <= 0.0 {
        return "no date".to_string();
    }
    let zone = stick_core::tz::resolve_zone(tz).unwrap_or_else(|_| stick_core::tz::Zone::utc());
    let ldt = zone.local_datetime(ts);
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}",
        ldt.year, ldt.month, ldt.day, ldt.hour, ldt.minute
    )
}

pub fn export_stamp(now: f64, tz: &str) -> String {
    let zone = stick_core::tz::resolve_zone(tz).unwrap_or_else(|_| stick_core::tz::Zone::utc());
    let ldt = zone.local_datetime(now);
    format!(
        "{:04}{:02}{:02}-{:02}{:02}{:02}",
        ldt.year, ldt.month, ldt.day, ldt.hour, ldt.minute, ldt.second
    )
}

fn export_redact(text: &str) -> (String, Vec<&'static str>) {
    let cred = Regex::new(
        r"(?i)\b(?:sk-[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9]{10,}|xox[baprs]-[a-z0-9-]{8,}|akia[0-9a-z]{12,}|aiza[0-9a-z_-]{20,}|nvapi-[a-z0-9_-]{8,}|gsk_[a-z0-9]{8,}|[a-z0-9+/]{40,}={0,2})\b",
    )
    .unwrap();
    let numbery = Regex::new(r"\b(?:\d[ -]?){12,19}\b").unwrap();
    let cred_word = Regex::new(
        r"(?i)\b(password|passcode|passwd|pin|api[ _-]?key|token|secret|cvv|card number|account number|routing number|ssn)\b(\s*[:=]\s*)\S+",
    )
    .unwrap();
    let mut found = Vec::new();
    let out = cred.replace_all(text, |_: &regex::Captures<'_>| {
        found.push("credential");
        "[redacted credential]"
    });
    let out = numbery.replace_all(&out, |_: &regex::Captures<'_>| {
        found.push("long number");
        "[redacted long number]"
    });
    let out = cred_word.replace_all(&out, |caps: &regex::Captures<'_>| {
        found.push("credential");
        format!("{} [redacted]", &caps[1])
    });
    (safe(&out), found)
}

/// Build the full owner-readable export matching `backend/stick/export.py`.
/// Returns `(markdown, counts_json, redacted_count)`.
pub fn build_export(
    store: &dyn Store,
    now: f64,
    tz: &str,
) -> Result<(String, serde_json::Value, usize), String> {
    let conn = open_db(store)?;
    let mut redacted: Vec<&'static str> = Vec::new();
    let mut lines: Vec<String> = vec![
        "# What I hold about you".to_string(),
        String::new(),
        format!(
            "Written {}. Everything below is what is in my store right now; nothing is summarised or inferred for this file.",
            format_when(now, tz)
        ),
        String::new(),
    ];

    let mut live_facts = Vec::new();
    let mut retired_facts = Vec::new();
    let mut notes_in_memory = Vec::new();
    if let Ok(mut stmt) = conn.prepare(
        "SELECT kind, status, text, ts, source, source_message_id, superseded_by, valid_to \
         FROM memory ORDER BY ts DESC, id DESC",
    ) {
        let rows = stmt
            .query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, f64>(3)?,
                    r.get::<_, Option<String>>(4)?,
                    r.get::<_, Option<i64>>(5)?,
                    r.get::<_, Option<i64>>(6)?,
                    r.get::<_, Option<f64>>(7)?,
                ))
            })
            .map(|it| it.filter_map(Result::ok).collect::<Vec<_>>())
            .unwrap_or_default();
        for row in rows {
            if row.0 == "note" && row.6.is_none() {
                notes_in_memory.push(row);
            } else if row.0 != "note" {
                if row.6.is_none() {
                    live_facts.push(row);
                } else {
                    retired_facts.push(row);
                }
            }
        }
    }

    lines.push(format!("## Facts ({} live)", live_facts.len()));
    lines.push(String::new());
    if live_facts.is_empty() {
        lines.push("- none".to_string());
    }
    for (kind, status, text, ts, source, msg, _, _) in &live_facts {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        let src = source.as_deref().filter(|s| !s.is_empty()).unwrap_or("no recorded source");
        let where_s = match msg {
            Some(m) => format!("from {src}, message #{m}"),
            None => format!("from {src}"),
        };
        let st = if status.is_empty() { "confirmed" } else { status.as_str() };
        lines.push(format!(
            "- {safe_t} - you told me {} ({where_s}; {st}; {kind})",
            format_when(*ts, tz)
        ));
    }
    lines.push(String::new());

    lines.push(format!(
        "## Retired facts ({}) - no longer current",
        retired_facts.len()
    ));
    lines.push(String::new());
    if retired_facts.is_empty() {
        lines.push("- none".to_string());
    }
    for (_, _, text, ts, _, _, _, valid_to) in &retired_facts {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        lines.push(format!(
            "- [retired] {safe_t} - said {}, retired {}",
            format_when(*ts, tz),
            format_when(valid_to.unwrap_or(0.0), tz)
        ));
    }
    lines.push(String::new());

    let daily_notes: Vec<(String, String, f64)> = conn
        .prepare("SELECT day, text, ts FROM daily_notes ORDER BY ts DESC")
        .ok()
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .map(|it| it.filter_map(Result::ok).collect())
                .ok()
        })
        .unwrap_or_default();
    let notes_count = daily_notes.len() + notes_in_memory.len();
    lines.push(format!("## Notes ({notes_count})"));
    lines.push(String::new());
    if notes_count == 0 {
        lines.push("- none".to_string());
    }
    for (day, text, ts) in &daily_notes {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        let label = if day.is_empty() {
            format_when(*ts, tz)
        } else {
            day.clone()
        };
        lines.push(format!("- {label}: {safe_t}"));
    }
    for (_, _, text, ts, source, _, _, _) in &notes_in_memory {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        let src = source.as_deref().filter(|s| !s.is_empty()).unwrap_or("chat");
        lines.push(format!("- {}: {safe_t} (from {src})", format_when(*ts, tz)));
    }
    lines.push(String::new());

    let commits: Vec<(String, Option<f64>, String, Option<String>)> = conn
        .prepare("SELECT text, due, status, origin FROM commitments ORDER BY created_at DESC")
        .ok()
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))
                .map(|it| it.filter_map(Result::ok).collect())
                .ok()
        })
        .unwrap_or_default();
    lines.push(format!("## Commitments ({})", commits.len()));
    lines.push(String::new());
    if commits.is_empty() {
        lines.push("- none".to_string());
    }
    for (text, due, status, origin) in &commits {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        let due_s = due
            .filter(|d| *d > 0.0)
            .map(|d| format!(", due {}", format_when(d, tz)))
            .unwrap_or_default();
        let src = origin.as_deref().filter(|s| !s.is_empty()).unwrap_or("chat");
        lines.push(format!("- {safe_t} - {status}{due_s} (from {src})"));
    }
    lines.push(String::new());

    let cons: Vec<(String, f64, i64)> = conn
        .prepare("SELECT text, created_at, active FROM constraints ORDER BY created_at DESC")
        .ok()
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .map(|it| it.filter_map(Result::ok).collect())
                .ok()
        })
        .unwrap_or_default();
    lines.push(format!("## Rules you set ({})", cons.len()));
    lines.push(String::new());
    if cons.is_empty() {
        lines.push("- none".to_string());
    }
    for (text, created_at, active) in &cons {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        lines.push(format!(
            "- {safe_t} - {} (set {})",
            if *active != 0 { "active" } else { "off" },
            format_when(*created_at, tz)
        ));
    }
    lines.push(String::new());

    let people: Vec<(String, Option<String>, Option<String>, Option<String>, f64)> = conn
        .prepare("SELECT name, relation, notes, source, created FROM people ORDER BY name")
        .ok()
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)))
                .map(|it| it.filter_map(Result::ok).collect())
                .ok()
        })
        .unwrap_or_default();
    lines.push(format!("## People ({})", people.len()));
    lines.push(String::new());
    if people.is_empty() {
        lines.push("- none".to_string());
    }
    for (name, rel, notes, source, created) in &people {
        let (safe_n, _) = export_redact(name);
        let rel_s = rel
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(|r| format!(" ({r})"))
            .unwrap_or_default();
        let note_s = if let Some(n) = notes.as_deref().filter(|s| !s.is_empty()) {
            let (sn, mut red) = export_redact(n);
            redacted.append(&mut red);
            format!(": {sn}")
        } else {
            String::new()
        };
        let src = source.as_deref().filter(|s| !s.is_empty()).unwrap_or("chat");
        lines.push(format!(
            "- {safe_n}{rel_s}{note_s} - {src}, first seen {}",
            format_when(*created, tz)
        ));
    }
    lines.push(String::new());

    let rems: Vec<(f64, String, i64)> = conn
        .prepare("SELECT due, text, fired FROM reminders ORDER BY due")
        .ok()
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .map(|it| it.filter_map(Result::ok).collect())
                .ok()
        })
        .unwrap_or_default();
    lines.push(format!("## Reminders ({})", rems.len()));
    lines.push(String::new());
    if rems.is_empty() {
        lines.push("- none".to_string());
    }
    for (due, text, fired) in &rems {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        lines.push(format!(
            "- {}: {safe_t}{}",
            format_when(*due, tz),
            if *fired != 0 { " (already fired)" } else { "" }
        ));
    }
    lines.push(String::new());

    let scheds: Vec<(String, Option<i64>, f64, i64, Option<String>)> = conn
        .prepare("SELECT text, every_seconds, next_due, active, cron FROM schedules ORDER BY next_due")
        .ok()
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)))
                .map(|it| it.filter_map(Result::ok).collect())
                .ok()
        })
        .unwrap_or_default();
    lines.push(format!("## Scheduled work ({})", scheds.len()));
    lines.push(String::new());
    if scheds.is_empty() {
        lines.push("- none".to_string());
    }
    for (text, every, next_due, active, cron) in &scheds {
        let (safe_t, mut red) = export_redact(text);
        redacted.append(&mut red);
        let when = if let Some(ev) = every.filter(|v| *v > 0) {
            format!("every {:.1}h", (ev as f64) / 3600.0)
        } else if let Some(c) = cron.as_deref().filter(|s| !s.is_empty()) {
            format!("cron {c}")
        } else {
            "one-shot".to_string()
        };
        lines.push(format!(
            "- {safe_t} - {when}, next {}{}",
            format_when(*next_due, tz),
            if *active != 0 { "" } else { " (off)" }
        ));
    }
    lines.push(String::new());

    lines.push("## What is not in this file".to_string());
    lines.push(String::new());
    lines.push("- your chat history and the message text a fact came from (only the fact and the message id are here)".to_string());
    lines.push("- the key store, tokens and passwords: never exported, and anything that looked like one above is marked [redacted]".to_string());
    lines.push("- files, pages and search results: they are not mine to copy".to_string());

    let redacted_count = redacted.len();
    if redacted_count > 0 {
        let mut kinds: Vec<&'static str> = redacted.into_iter().collect();
        kinds.sort_unstable();
        kinds.dedup();
        lines.push(String::new());
        lines.push(format!(
            "Redacted in this export: {redacted_count} ({}). The line says a value was there; the value is not in this file.",
            kinds.join(", ")
        ));
    }
    lines.push(String::new());

    let counts = serde_json::json!({
        "facts": live_facts.len(),
        "retired": retired_facts.len(),
        "notes": notes_count,
        "commitments": commits.len(),
        "constraints": cons.len(),
        "people": people.len(),
        "reminders": rems.len(),
        "schedules": scheds.len(),
        "redacted": redacted_count,
    });
    Ok((safe(&lines.join("\n")), counts, redacted_count))
}

/// -> (start, end, label) for what he asked, or None.
pub fn period(text: &str, now: f64, tz: &str) -> Option<(f64, f64, String)> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    let low = text.to_ascii_lowercase();
    let today = stick_core::tz::day_in(tz, now).unwrap_or_else(|_| "1970-01-01".to_string());
    let (y, mo, d): (i64, u32, u32) = {
        let p: Vec<i64> = today.split('-').filter_map(|s| s.parse().ok()).collect();
        if p.len() == 3 {
            (p[0], p[1] as u32, p[2] as u32)
        } else {
            (1970, 1, 1)
        }
    };
    if low.contains("last month") || low.contains("this month") {
        let (yy, mm) = if low.contains("last") {
            if mo == 1 {
                (y - 1, 12)
            } else {
                (y, mo - 1)
            }
        } else {
            (y, mo)
        };
        let start = days_from_civil(yy, mm, 1, tz);
        let (ny, nm) = if mm == 12 { (yy + 1, 1) } else { (yy, mm + 1) };
        return Some((start, days_from_civil(ny, nm, 1, tz), text.to_string()));
    }
    if low.contains("last week") || low.contains("this week") {
        let start_of_day = days_from_civil(y, mo, d, tz);
        let wd = stick_core::dates::weekday_sun0(y, mo, d) as i64; // 0=Sunday
        let mon_offset = if wd == 0 { 6 } else { wd - 1 };
        let this_mon = start_of_day - mon_offset as f64 * 86_400.0;
        let start = if low.contains("last") {
            this_mon - 7.0 * 86_400.0
        } else {
            this_mon
        };
        return Some((start, start + 7.0 * 86_400.0, text.to_string()));
    }
    if low.contains("yesterday") {
        let start = days_from_civil(y, mo, d, tz) - 86_400.0;
        return Some((start, start + 86_400.0, text.to_string()));
    }
    if low.contains("today") {
        let start = days_from_civil(y, mo, d, tz);
        return Some((start, start + 86_400.0, text.to_string()));
    }
    let re = Regex::new(r"(\d{4})-(\d{2})(?:-(\d{2}))?").unwrap();
    if let Some(c) = re.captures(text) {
        let yy: i64 = c[1].parse().ok()?;
        let mm: u32 = c[2].parse().ok()?;
        if !(1..=12).contains(&mm) {
            return None;
        }
        if let Some(dm) = c.get(3) {
            let dd: u32 = dm.as_str().parse().ok()?;
            let start = days_from_civil(yy, mm, dd, tz);
            return Some((start, start + 86_400.0, text.to_string()));
        }
        let start = days_from_civil(yy, mm, 1, tz);
        let (ny, nm) = if mm == 12 { (yy + 1, 1) } else { (yy, mm + 1) };
        return Some((start, days_from_civil(ny, nm, 1, tz), text.to_string()));
    }
    None
}

/// -> {ok, period, entries, total, shown, left_out, empty, text...}.
pub fn learned(
    store: &dyn Store,
    text: &str,
    now: f64,
    tz: &str,
    limit: usize,
) -> serde_json::Value {
    let label_in = if text.trim().is_empty() { "last month" } else { text };
    let Some((start, end, label)) = period(label_in, now, tz) else {
        return serde_json::json!({
            "ok": false,
            "why": format!("I cannot read {label_in:?} as a period"),
            "entries": [],
            "text": "",
        });
    };
    let conn = match open_db(store) {
        Ok(c) => c,
        Err(e) => {
            return serde_json::json!({"ok": false, "why": e, "entries": [], "text": ""});
        }
    };
    let mut entries: Vec<serde_json::Value> = Vec::new();
    if let Ok(mut stmt) = conn.prepare(
        "SELECT id, kind, text, ts, source, source_message_id, superseded_by, valid_to \
         FROM memory WHERE ts >= ? AND ts <= ? ORDER BY ts DESC, id DESC",
    ) {
        let rows = stmt
            .query_map(rusqlite::params![start, end], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, f64>(3)?,
                    r.get::<_, Option<String>>(4)?,
                    r.get::<_, Option<i64>>(5)?,
                    r.get::<_, Option<i64>>(6)?,
                    r.get::<_, Option<f64>>(7)?,
                ))
            })
            .map(|rows| rows.filter_map(Result::ok).collect::<Vec<_>>())
            .unwrap_or_default();
        for (_id, kind, t, ts, source, msg, sup, valid_to) in rows {
            let mut e = serde_json::json!({
                "kind": kind,
                "ts": ts,
                "when": day_of(ts, tz),
                "text": safe(&t),
                "source": source,
                "message": msg,
                "corrected": sup.is_some(),
                "corrected_on": null,
                "replaced_by": null,
            });
            if let Some(new_id) = sup {
                e["corrected_on"] = serde_json::json!(if valid_to.unwrap_or(0.0) > 0.0 {
                    day_of(valid_to.unwrap_or(0.0), tz)
                } else {
                    "no date".to_string()
                });
                if let Ok((nt, nts)) = conn.query_row(
                    "SELECT text, ts FROM memory WHERE id=?",
                    rusqlite::params![new_id],
                    |r| Ok((r.get::<_, String>(0)?, r.get::<_, f64>(1)?)),
                ) {
                    e["replaced_by"] = serde_json::json!(safe(&nt));
                    e["replaced_on"] = serde_json::json!(day_of(nts, tz));
                }
            }
            entries.push(e);
        }
    }
    if let Ok(mut stmt) = conn.prepare(
        "SELECT text, due, status, created_at, origin FROM commitments \
         WHERE created_at >= ? AND created_at <= ? ORDER BY created_at DESC",
    ) {
        let rows = stmt
            .query_map(rusqlite::params![start, end], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, Option<f64>>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, f64>(3)?,
                    r.get::<_, Option<String>>(4)?,
                ))
            })
            .map(|rows| rows.filter_map(Result::ok).collect::<Vec<_>>())
            .unwrap_or_default();
        for (t, due, status, created, origin) in rows {
            entries.push(serde_json::json!({
                "kind": "commitment",
                "ts": created,
                "when": day_of(created, tz),
                "text": safe(&t),
                "source": origin,
                "message": null,
                "corrected": false,
                "due": due.map(|d| day_of(d, tz)),
                "status": status,
            }));
        }
    }
    entries.sort_by(|a, b| {
        let at = a["ts"].as_f64().unwrap_or(0.0);
        let bt = b["ts"].as_f64().unwrap_or(0.0);
        bt.partial_cmp(&at).unwrap_or(std::cmp::Ordering::Equal)
    });
    let total = entries.len();
    let shown: Vec<serde_json::Value> = entries.into_iter().take(limit).collect();
    serde_json::json!({
        "ok": true,
        "start": start,
        "end": end,
        "label": label,
        "entries": shown,
        "total": total,
        "shown": shown.len(),
        "left_out": total.saturating_sub(shown.len()),
        "empty": total == 0,
    })
}

/// The answer he reads: newest first, bounded, honest when empty.
pub fn render(res: &serde_json::Value, tz: &str) -> String {
    if res["ok"].as_bool() != Some(true) {
        return format!(
            "error: {}",
            res["why"].as_str().unwrap_or("unknown period")
        );
    }
    let start = res["start"].as_f64().unwrap_or(0.0);
    let end = res["end"].as_f64().unwrap_or(0.0);
    let label = res["label"].as_str().unwrap_or("");
    let span = format!("{} to {}", day_of(start, tz), day_of(end, tz));
    if res["empty"].as_bool() == Some(true) {
        return format!(
            "nothing was learned between {span} ({label}): no facts, notes or commitments from that time. I looked at facts, notes and commitments only, and I did not reach for the nearest thing instead."
        );
    }
    let mut out = vec![format!(
        "what I learned between {span} ({label}), newest first:"
    )];
    let empty = Vec::new();
    for e in res["entries"].as_array().unwrap_or(&empty) {
        let when = e["when"].as_str().unwrap_or("no date");
        let kind = e["kind"].as_str().unwrap_or("fact");
        let text = e["text"].as_str().unwrap_or("");
        let mut tail = String::new();
        let mut where_bits = Vec::new();
        if let Some(s) = e["source"].as_str() {
            if !s.is_empty() {
                where_bits.push(format!("from {s}"));
            }
        }
        if let Some(m) = e["message"].as_i64() {
            where_bits.push(format!("message #{m}"));
        }
        if !where_bits.is_empty() {
            tail = format!(" ({})", where_bits.join(", "));
        }
        if e["corrected"].as_bool() == Some(true) {
            out.push(format!(
                "- {when} [{kind}] {text}{tail} - corrected {}: replaced by {}",
                e["corrected_on"].as_str().unwrap_or(""),
                e["replaced_by"].as_str().unwrap_or("a later value")
            ));
        } else if kind == "commitment" {
            let due = e["due"]
                .as_str()
                .map(|d| format!(", due {d}"))
                .unwrap_or_default();
            out.push(format!(
                "- {when} [commitment] {text}{due} ({})",
                e["status"].as_str().unwrap_or("open")
            ));
        } else {
            out.push(format!("- {when} [{kind}] {text}{tail}"));
        }
    }
    let total = res["total"].as_u64().unwrap_or(0);
    let shown = res["shown"].as_u64().unwrap_or(0);
    let left = res["left_out"].as_u64().unwrap_or(0);
    if left > 0 {
        out.push(format!(
            "showing {shown} of {total}; {left} older entries were left out."
        ));
    } else {
        out.push(format!("{total} entries, none left out."));
    }
    out.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn period_parses_last_month_and_iso_and_render_is_honest_when_empty() {
        let now = 1_766_000_000.0; // 2025-12-15 UTC
        let (s, e, _l) = period("last month", now, "UTC").unwrap();
        assert_eq!(day_of(s, "UTC"), "2025-11-01");
        assert_eq!(day_of(e, "UTC"), "2025-12-01");
        let (s, e, _) = period("2025-12-10", now, "UTC").unwrap();
        assert_eq!(day_of(s, "UTC"), "2025-12-10");
        assert_eq!(day_of(e, "UTC"), "2025-12-11");
        assert!(period("sometime soon", now, "UTC").is_none());
        let empty = serde_json::json!({
            "ok": true, "start": s, "end": e, "label": "2025-12-10",
            "entries": [], "total": 0, "shown": 0, "left_out": 0, "empty": true
        });
        let txt = render(&empty, "UTC");
        assert!(txt.contains("nothing was learned between 2025-12-10 to 2025-12-11"));
        assert!(txt.contains("did not reach for the nearest thing"));
    }
}
