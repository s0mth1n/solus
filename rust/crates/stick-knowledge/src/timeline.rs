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

fn days_from_civil(y: i64, m: u32, d: u32) -> f64 {
    stick_core::dates::days_from_civil(y, m, d) as f64 * 86_400.0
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
        let start = days_from_civil(yy, mm, 1);
        let (ny, nm) = if mm == 12 { (yy + 1, 1) } else { (yy, mm + 1) };
        return Some((start, days_from_civil(ny, nm, 1), text.to_string()));
    }
    if low.contains("last week") || low.contains("this week") {
        let start_of_day = days_from_civil(y, mo, d);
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
        let start = days_from_civil(y, mo, d) - 86_400.0;
        return Some((start, start + 86_400.0, text.to_string()));
    }
    if low.contains("today") {
        let start = days_from_civil(y, mo, d);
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
            let start = days_from_civil(yy, mm, dd);
            return Some((start, start + 86_400.0, text.to_string()));
        }
        let start = days_from_civil(yy, mm, 1);
        let (ny, nm) = if mm == 12 { (yy + 1, 1) } else { (yy, mm + 1) };
        return Some((start, days_from_civil(ny, nm, 1), text.to_string()));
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
