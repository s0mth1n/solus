//! Google Calendar wrapper mirroring `backend/stick/gcal.py`.
//! Fixes `_notify` lowercasing (`externalOnly`), keeps `FREQ=` in `_cut_rule`,
//! formats `_until_before` in UTC `Z`, preserves duration in `_kept_end`, and
//! requires explicit `scope` (`one|following|all`) for recurring edits/deletes.

use crate::google::auth::GoogleAuth;
use chrono::{DateTime, Duration as ChronoDuration, NaiveDate, NaiveDateTime, Utc};
use serde_json::{json, Value};
use std::time::Duration;

pub const DEFAULT_BASE_URL: &str = "https://www.googleapis.com/calendar/v3";

/// Normalize `sendUpdates` notifications (fixes lowercase `"externalonly"` -> `"externalOnly"`).
pub fn normalize_notify(raw: &str) -> &'static str {
    match raw.trim().to_ascii_lowercase().as_str() {
        "all" => "all",
        "externalonly" | "external_only" | "external" => "externalOnly",
        _ => "none",
    }
}

pub fn notify_words(raw: &str) -> &'static str {
    match normalize_notify(raw) {
        "all" => "everyone invited",
        "externalOnly" => "guests outside your organization",
        _ => "nobody",
    }
}

pub fn scope_words(scope: &str) -> &'static str {
    match scope.trim().to_ascii_lowercase().as_str() {
        "one" => "only this occurrence",
        "following" => "this and future occurrences",
        "all" => "the entire series",
        _ => "unspecified scope",
    }
}

/// Trim `COUNT=` and `UNTIL=` from an RRULE while keeping `FREQ=` and all other rules.
pub fn cut_rule(rrule: &str, until_token: &str) -> String {
    let body = rrule
        .trim()
        .strip_prefix("RRULE:")
        .unwrap_or(rrule.trim());
    let mut parts: Vec<String> = body
        .split(';')
        .map(str::trim)
        .filter(|p| {
            let up = p.to_ascii_uppercase();
            !p.is_empty() && !up.starts_with("COUNT=") && !up.starts_with("UNTIL=")
        })
        .map(ToString::to_string)
        .collect();
    if !until_token.trim().is_empty() {
        parts.push(format!("UNTIL={}", until_token.trim()));
    }
    format!("RRULE:{}", parts.join(";"))
}

/// Format an `UNTIL` boundary immediately before `start`:
/// - timed RFC3339 -> UTC `YYYYMMDDTHHMMSSZ` minus 1 second
/// - date `YYYY-MM-DD` -> `YYYYMMDD` minus 1 day
pub fn until_before(start: &str) -> Option<String> {
    let s = start.trim();
    if s.len() == 10 && s.chars().filter(|&c| c == '-').count() == 2 {
        let d = NaiveDate::parse_from_str(s, "%Y-%m-%d").ok()?;
        let prev = d.pred_opt()?;
        return Some(prev.format("%Y%m%d").to_string());
    }
    let dt: DateTime<Utc> = DateTime::parse_from_rfc3339(s).ok()?.with_timezone(&Utc);
    let prev = dt - ChronoDuration::seconds(1);
    Some(prev.format("%Y%m%dT%H%M%SZ").to_string())
}

/// Keep the original event duration when only `new_start` is supplied.
pub fn kept_end(old_start: &str, old_end: &str, new_start: &str) -> Option<String> {
    if old_start.len() == 10 && old_end.len() == 10 && new_start.len() == 10 {
        let os = NaiveDate::parse_from_str(old_start, "%Y-%m-%d").ok()?;
        let oe = NaiveDate::parse_from_str(old_end, "%Y-%m-%d").ok()?;
        let ns = NaiveDate::parse_from_str(new_start, "%Y-%m-%d").ok()?;
        let days = (oe - os).num_days().max(1);
        return Some((ns + ChronoDuration::days(days)).format("%Y-%m-%d").to_string());
    }
    let os = DateTime::parse_from_rfc3339(old_start).ok()?;
    let oe = DateTime::parse_from_rfc3339(old_end).ok()?;
    let ns = DateTime::parse_from_rfc3339(new_start).ok()?;
    let dur = oe.signed_duration_since(os);
    Some((ns + dur).to_rfc3339())
}

pub fn format_time(ev: &Value) -> String {
    if ev.get("status").and_then(Value::as_str) == Some("cancelled") {
        let orig = ev
            .get("originalStartTime")
            .and_then(|o| o.get("dateTime").or_else(|| o.get("date")))
            .and_then(Value::as_str)
            .unwrap_or("unknown time");
        return format!("cancelled ({orig})");
    }
    let start = ev
        .get("start")
        .and_then(|s| s.get("dateTime").or_else(|| s.get("date")))
        .and_then(Value::as_str)
        .unwrap_or("unknown");
    let end = ev
        .get("end")
        .and_then(|s| s.get("dateTime").or_else(|| s.get("date")))
        .and_then(Value::as_str)
        .unwrap_or("");
    if end.is_empty() {
        start.to_string()
    } else {
        format!("{start} -> {end}")
    }
}

pub async fn calendar_list(
    auth: &GoogleAuth,
    base_url: &str,
    time_min: &str,
    time_max: &str,
    max_results: usize,
) -> Result<String, String> {
    let base = base_url.trim_end_matches('/');
    let tmin: String = url::form_urlencoded::byte_serialize(time_min.as_bytes()).collect();
    let tmax: String = url::form_urlencoded::byte_serialize(time_max.as_bytes()).collect();
    let url = format!(
        "{base}/calendars/primary/events?singleEvents=true&orderBy=startTime&timeMin={tmin}&timeMax={tmax}&maxResults={}",
        max_results.clamp(1, 50)
    );
    let (status, body) = auth.call("GET", &url, None, Duration::from_secs(12)).await?;
    if !(200..300).contains(&status) {
        return Err(format!("Calendar list failed (HTTP {status})"));
    }
    let Some(items) = body.get("items").and_then(Value::as_array) else {
        return Ok("No calendar events in that range.".to_string());
    };
    if items.is_empty() {
        return Ok("No calendar events in that range.".to_string());
    }
    let mut lines = Vec::new();
    for ev in items {
        let id = ev.get("id").and_then(Value::as_str).unwrap_or("");
        let title = ev
            .get("summary")
            .and_then(Value::as_str)
            .unwrap_or("(untitled)");
        lines.push(format!("- [{id}] {} | {title}", format_time(ev)));
    }
    Ok(lines.join("\n"))
}

#[allow(clippy::too_many_arguments)]
pub async fn calendar_manage(
    auth: &GoogleAuth,
    base_url: &str,
    op: &str,
    event_id: Option<&str>,
    summary: Option<&str>,
    start: Option<&str>,
    end: Option<&str>,
    scope: Option<&str>,
    send_updates: &str,
) -> Result<String, String> {
    if let Some(why) = auth.write_refusal(&format!("{op} a calendar event")) {
        return Err(why);
    }
    let base = base_url.trim_end_matches('/');
    let notify = normalize_notify(send_updates);
    let op_l = op.trim().to_ascii_lowercase();
    match op_l.as_str() {
        "create" => {
            let s = start.ok_or_else(|| "missing start time".to_string())?;
            let e = end.ok_or_else(|| "missing end time".to_string())?;
            let title = summary.unwrap_or("Event");
            let is_date = s.len() == 10;
            let payload = if is_date {
                json!({ "summary": title, "start": { "date": s }, "end": { "date": e } })
            } else {
                json!({ "summary": title, "start": { "dateTime": s }, "end": { "dateTime": e } })
            };
            let url = format!("{base}/calendars/primary/events?sendUpdates={notify}");
            let (status, created) = auth
                .call("POST", &url, Some(&payload), Duration::from_secs(12))
                .await?;
            if !(200..300).contains(&status) {
                return Err(format!("Calendar create failed (HTTP {status})"));
            }
            let id = created
                .get("id")
                .and_then(Value::as_str)
                .ok_or_else(|| "Calendar create response missing id".to_string())?;
            Ok(format!(
                "Created \"{title}\" ({s} -> {e}, id: {id}, notified: {}).",
                notify_words(notify)
            ))
        }
        "update" | "delete" => {
            let id = event_id
                .filter(|s| !s.trim().is_empty())
                .ok_or_else(|| "missing event_id".to_string())?;
            let get_url = format!("{base}/calendars/primary/events/{id}");
            let (gs, existing) = auth
                .call("GET", &get_url, None, Duration::from_secs(12))
                .await?;
            if !(200..300).contains(&gs) {
                return Err(format!("Could not fetch event {id} (HTTP {gs})"));
            }
            let is_recurring = existing.get("recurrence").is_some()
                || existing.get("recurringEventId").is_some();
            if is_recurring {
                let sc = scope.unwrap_or("").trim().to_ascii_lowercase();
                if !matches!(sc.as_str(), "one" | "following" | "all") {
                    return Err(
                        "That event is recurring. Specify scope: one, following, or all."
                            .to_string(),
                    );
                }
            }
            if op_l == "delete" {
                let del_url = format!("{base}/calendars/primary/events/{id}?sendUpdates={notify}");
                let (ds, _) = auth
                    .call("DELETE", &del_url, None, Duration::from_secs(12))
                    .await?;
                if !(200..300).contains(&ds) && ds != 204 {
                    return Err(format!("Calendar delete failed (HTTP {ds})"));
                }
                return Ok(format!(
                    "Deleted event {id} (notified: {}).",
                    notify_words(notify)
                ));
            }
            let mut patch = json!({});
            if let Some(t) = summary {
                patch["summary"] = json!(t);
            }
            if let Some(ns) = start {
                let old_s = existing
                    .get("start")
                    .and_then(|x| x.get("dateTime").or_else(|| x.get("date")))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                let old_e = existing
                    .get("end")
                    .and_then(|x| x.get("dateTime").or_else(|| x.get("date")))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                let ne = end
                    .map(ToString::to_string)
                    .or_else(|| kept_end(old_s, old_e, ns))
                    .unwrap_or_else(|| ns.to_string());
                if ns.len() == 10 {
                    patch["start"] = json!({ "date": ns });
                    patch["end"] = json!({ "date": ne });
                } else {
                    patch["start"] = json!({ "dateTime": ns });
                    patch["end"] = json!({ "dateTime": ne });
                }
            } else if let Some(ne) = end {
                patch["end"] = if ne.len() == 10 {
                    json!({ "date": ne })
                } else {
                    json!({ "dateTime": ne })
                };
            }
            let patch_url = format!("{base}/calendars/primary/events/{id}?sendUpdates={notify}");
            let (ps, _) = auth
                .call("PATCH", &patch_url, Some(&patch), Duration::from_secs(12))
                .await?;
            if !(200..300).contains(&ps) {
                return Err(format!("Calendar update failed (HTTP {ps})"));
            }
            Ok(format!(
                "Updated event {id} (notified: {}).",
                notify_words(notify)
            ))
        }
        other => Err(format!("unsupported calendar operation: {other}")),
    }
}

/// Compute free gaps in `[time_min, time_max]` and warn if any calendar returned errors.
pub fn compute_free_gaps(
    time_min: &str,
    time_max: &str,
    busy_ranges: &[(String, String)],
) -> Result<Vec<(String, String)>, String> {
    let min_dt = DateTime::parse_from_rfc3339(time_min)
        .map_err(|e| format!("bad time_min: {e}"))?
        .with_timezone(&Utc);
    let max_dt = DateTime::parse_from_rfc3339(time_max)
        .map_err(|e| format!("bad time_max: {e}"))?
        .with_timezone(&Utc);
    let mut parsed: Vec<(NaiveDateTime, NaiveDateTime)> = Vec::new();
    for (s, e) in busy_ranges {
        if let (Ok(sd), Ok(ed)) = (DateTime::parse_from_rfc3339(s), DateTime::parse_from_rfc3339(e))
        {
            parsed.push((sd.naive_utc(), ed.naive_utc()));
        }
    }
    parsed.sort_by_key(|(s, _)| *s);
    let mut cursor = min_dt.naive_utc();
    let end_limit = max_dt.naive_utc();
    let mut gaps = Vec::new();
    for (bs, be) in parsed {
        if bs > cursor && bs <= end_limit {
            gaps.push((
                format!("{}Z", cursor.format("%Y-%m-%dT%H:%M:%S")),
                format!("{}Z", bs.format("%Y-%m-%dT%H:%M:%S")),
            ));
        }
        if be > cursor {
            cursor = be;
        }
    }
    if cursor < end_limit {
        gaps.push((
            format!("{}Z", cursor.format("%Y-%m-%dT%H:%M:%S")),
            format!("{}Z", end_limit.format("%Y-%m-%dT%H:%M:%S")),
        ));
    }
    Ok(gaps)
}

pub async fn calendar_freebusy(
    auth: &GoogleAuth,
    base_url: &str,
    calendar_ids: &[String],
    time_min: &str,
    time_max: &str,
) -> Result<String, String> {
    let base = base_url.trim_end_matches('/');
    let items: Vec<Value> = calendar_ids
        .iter()
        .map(|id| json!({ "id": id }))
        .collect();
    let payload = json!({
        "timeMin": time_min,
        "timeMax": time_max,
        "items": items
    });
    let (status, body) = auth
        .call(
            "POST",
            &format!("{base}/freeBusy"),
            Some(&payload),
            Duration::from_secs(12),
        )
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("Calendar freebusy failed (HTTP {status})"));
    }
    let mut busy = Vec::new();
    let mut blind = Vec::new();
    if let Some(cals) = body.get("calendars").and_then(Value::as_object) {
        for (cid, info) in cals {
            if info
                .get("errors")
                .and_then(Value::as_array)
                .map(|a| !a.is_empty())
                .unwrap_or(false)
            {
                blind.push(cid.clone());
                continue;
            }
            if let Some(arr) = info.get("busy").and_then(Value::as_array) {
                for b in arr {
                    if let (Some(s), Some(e)) = (
                        b.get("start").and_then(Value::as_str),
                        b.get("end").and_then(Value::as_str),
                    ) {
                        busy.push((s.to_string(), e.to_string()));
                    }
                }
            }
        }
    }
    let gaps = compute_free_gaps(time_min, time_max, &busy)?;
    let mut lines = Vec::new();
    if !blind.is_empty() {
        lines.push(format!(
            "Warning: could not read availability for: {}.",
            blind.join(", ")
        ));
    }
    if gaps.is_empty() {
        lines.push("No free slots in that range.".to_string());
    } else {
        for (s, e) in gaps {
            lines.push(format!("- free: {s} -> {e}"));
        }
    }
    Ok(lines.join("\n"))
}
