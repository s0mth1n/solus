//! The `work_state` readouts: one plain answer per kind to "what are you
//! doing", "what have you done", "what is set up". Nothing is changed.

use stick_core::{tz, Store};

pub(crate) const KINDS: &str = "status, ps, tasks, history, board, wyd, runs, schedules, watches, deliveries, incidents, usage, why, audit, model, context";

pub(crate) struct Facts<'a> {
    pub store: &'a dyn Store,
    pub timezone: &'a str,
    pub now: f64,
    pub paused: bool,
    pub model: &'a str,
}

fn alias(kind: &str) -> &str {
    match kind {
        "ctx" | "context_report" => "context",
        "kanban" => "board",
        "processes" => "ps",
        "jobs" => "schedules",
        "providers" => "model",
        "tokens" | "cost" => "usage",
        other => other,
    }
}

fn clip(text: &str, n: usize) -> String {
    let one = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if one.chars().count() <= n {
        one
    } else {
        format!("{}…", one.chars().take(n).collect::<String>())
    }
}

fn list(lines: Vec<String>, none: &str) -> String {
    if lines.is_empty() {
        none.to_string()
    } else {
        lines.join("\n")
    }
}

/// None for a kind there is no readout for.
pub(crate) fn readout(facts: &Facts, kind: &str, id: Option<i64>) -> Option<String> {
    let kind = kind.trim().trim_start_matches('/').to_lowercase();
    let store = facts.store;
    let at = |ts: f64| {
        tz::fmt_in(facts.timezone, ts, "%a %H:%M").unwrap_or_else(|_| "?".to_string())
    };
    let tasks = || store.recent_tasks(20).unwrap_or_default();
    let running = || {
        store
            .running_tasks()
            .unwrap_or_default()
            .into_iter()
            .map(|t| format!("#{} {} (running since {})", t.id, t.title, at(t.created)))
            .collect::<Vec<_>>()
    };
    let background = || {
        crate::bgjob::running(store.data_dir())
            .into_iter()
            .map(|(id, cmd)| format!("command #{id}: {}", clip(&cmd, 80)))
            .collect::<Vec<_>>()
    };
    let shown = match alias(&kind) {
        "status" => format!(
            "{}. {} job(s) and {} background command(s) running.",
            if facts.paused { "Paused: nothing new starts on its own" } else { "Up" },
            running().len(),
            background().len()
        ),
        "ps" => list(background(), "No background processes."),
        "tasks" => list(running(), "No jobs are running."),
        "wyd" => {
            let mut lines = running();
            lines.extend(background());
            list(lines, "Nothing right now.")
        }
        "history" => list(
            tasks()
                .iter()
                .map(|t| {
                    let state = if t.status == "parked" { "parked (paused)" } else { &t.status };
                    format!("#{} {}: {state}", t.id, t.title)
                })
                .collect(),
            "No recent jobs.",
        ),
        "board" => {
            let all = tasks();
            let mut lines = Vec::new();
            for (column, states) in [
                ("Running", &["running"][..]),
                ("Waiting", &["queued", "parked", "blocked"]),
                ("Done", &["done"]),
                ("Stopped or failed", &["cancelled", "failed"]),
            ] {
                let names: Vec<&str> = all
                    .iter()
                    .filter(|t| states.contains(&t.status.as_str()))
                    .map(|t| t.title.as_str())
                    .collect();
                if !names.is_empty() {
                    lines.push(format!("{column}: {}", names.join("; ")));
                }
            }
            list(lines, "The board is empty.")
        }
        "schedules" => list(
            store
                .schedules_active()
                .unwrap_or_default()
                .iter()
                .map(|s| format!("#{} {} - next {}", s.id, clip(&s.text, 80), at(s.next_due)))
                .chain(
                    store
                        .reminders_upcoming(20)
                        .unwrap_or_default()
                        .iter()
                        .map(|r| format!("reminder: {} - {}", clip(&r.text, 80), at(r.due))),
                )
                .collect(),
            "Nothing is scheduled.",
        ),
        "runs" => match id {
            None => "Say which job: give its id from the schedules readout.".to_string(),
            Some(id) => list(
                store
                    .schedule_runs(id, 10)
                    .unwrap_or_default()
                    .iter()
                    .map(|r| format!("{}: {} {}", at(r.ts), r.status, clip(&r.note, 100)))
                    .collect(),
                "That job has not run yet.",
            ),
        },
        "watches" => list(
            store
                .watches_active()
                .unwrap_or_default()
                .iter()
                .map(|w| format!("#{} {} ({}), next {}", w.id, clip(&w.url, 80), w.mode, at(w.next_due)))
                .collect(),
            "Nothing is being watched.",
        ),
        "deliveries" => list(
            store
                .recent_sent_files(10)
                .unwrap_or_default()
                .iter()
                .map(|f| format!("{}: {} ({})", at(f.ts), f.name, f.kind))
                .collect(),
            "No files have been sent.",
        ),
        "incidents" => list(
            store
                .incidents_open()
                .unwrap_or_default()
                .iter()
                .map(|i| {
                    format!(
                        "job #{}: {} ({} time(s), last {})",
                        i.schedule_id,
                        clip(&i.error, 100),
                        i.count,
                        at(i.last_seen)
                    )
                })
                .collect(),
            "No job failures are open.",
        ),
        "usage" => {
            let t = stick_store::usage::day_total(store, facts.timezone, facts.now, 0);
            let cap = stick_store::usage::get_budget(store);
            let mut line = format!("Today: {} model call(s), {} tokens", t.calls, t.tokens);
            if t.cost > 0.0 {
                line.push_str(&format!(", ${:.4}", t.cost));
            }
            if cap.tokens > 0 {
                line.push_str(&format!("; the cap is {} tokens", cap.tokens));
            }
            if cap.usd > 0.0 {
                line.push_str(&format!("; the cap is ${:.2}", cap.usd));
            }
            if cap.tokens == 0 && cap.usd <= 0.0 {
                line.push_str("; no daily cap is set");
            }
            line
        }
        "why" => {
            // The record behind the last message: what was done, not a story.
            let rows = store.audit_list(5).unwrap_or_default();
            list(
                rows.iter()
                    .map(|a| format!("{}: {} {}", at(a.ts), a.action, clip(a.detail.as_deref().unwrap_or(""), 100)))
                    .collect(),
                "I have no record of an action behind it.",
            )
        }
        "audit" => list(
            store
                .audit_list(20)
                .unwrap_or_default()
                .iter()
                .map(|a| {
                    format!(
                        "{}: {} did {}{}",
                        at(a.ts),
                        a.actor,
                        a.action,
                        if a.ok { "" } else { " (failed)" }
                    )
                })
                .collect(),
            "The audit log is empty.",
        ),
        "model" => format!("The model in use: {}.", facts.model),
        "context" => {
            let turns = store.history(crate::CHAT_SESSION, 200).unwrap_or_default();
            let chars: usize = turns.iter().map(|m| m.content.len()).sum();
            format!(
                "The next turn can draw on {} stored message(s), about {} tokens of history.",
                turns.len(),
                chars / 4
            )
        }
        _ => return None,
    };
    Some(shown)
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_store::SqliteStore;

    #[test]
    fn every_kind_answers_on_an_empty_box_and_an_unknown_one_does_not() {
        let dir = std::env::temp_dir().join(format!("stick-workstate-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let store = SqliteStore::open(&dir).unwrap();
        let facts = Facts { store: &store, timezone: "UTC", now: 100.0, paused: false, model: "m" };
        for kind in KINDS.split(", ") {
            let got = readout(&facts, kind, None);
            assert!(got.is_some_and(|t| !t.is_empty()), "{kind}");
        }
        assert!(readout(&facts, "cost", None).unwrap().starts_with("Today:"), "an alias");
        assert!(readout(&facts, "weather", None).is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
