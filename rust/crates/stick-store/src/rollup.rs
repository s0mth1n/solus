//! Daily activity rollup stored in `kv["rollup:YYYY-MM-DD"]` (survey 16).
//!
//! Counts turns, tasks done/failed, tool errors by tool, and provider errors by
//! provider. Tokens are read from the `usage` table at query time so they are
//! never double-counted. In-memory buffer is keyed by `(canonical_data_dir, day)`
//! so reused memory addresses across tests never bleed counts.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};
use stick_core::{tz, Store};

const PREFIX: &str = "rollup:";
const FLUSH_SECS: f64 = 60.0;
pub const KEEP_DAYS: i64 = 30;

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct RollupCounts {
    #[serde(default)]
    pub turns: u64,
    #[serde(default)]
    pub tasks_done: u64,
    #[serde(default)]
    pub tasks_failed: u64,
    #[serde(default)]
    pub tool_errors: HashMap<String, u64>,
    #[serde(default)]
    pub provider_errors: HashMap<String, u64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RollupDay {
    pub day: String,
    pub counts: RollupCounts,
    pub tokens_in: i64,
    pub tokens_out: i64,
}

#[derive(Default)]
struct RollupMem {
    by_key: HashMap<(PathBuf, String), RollupCounts>,
    last_flush: f64,
}

fn mem() -> &'static Mutex<RollupMem> {
    static MEM: OnceLock<Mutex<RollupMem>> = OnceLock::new();
    MEM.get_or_init(|| Mutex::new(RollupMem::default()))
}

fn store_id(store: &dyn Store) -> PathBuf {
    std::fs::canonicalize(store.data_dir()).unwrap_or_else(|_| store.data_dir().to_path_buf())
}

fn load_day(store: &dyn Store, day: &str) -> RollupCounts {
    store
        .kv_get(&format!("{PREFIX}{day}"))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str::<RollupCounts>(&s).ok())
        .unwrap_or_default()
}

pub fn note(
    store: &dyn Store,
    event: &str,
    status: Option<&str>,
    ok: Option<bool>,
    name: Option<&str>,
    tz_name: &str,
    now: f64,
) {
    let day = tz::day_in(tz_name, now).unwrap_or_else(|_| tz::day_in("UTC", now).unwrap());
    let sid = store_id(store);
    let mut should_flush = false;
    {
        let mut g = mem().lock().unwrap_or_else(|e| e.into_inner());
        let entry = g
            .by_key
            .entry((sid, day.clone()))
            .or_insert_with(|| load_day(store, &day));
        match event {
            "turn_start" => entry.turns += 1,
            "task_finish" => match status {
                Some("failed") => entry.tasks_failed += 1,
                Some("done") => entry.tasks_done += 1,
                _ => return,
            },
            "tool_call" if ok == Some(false) => {
                let k: String = name.unwrap_or("?").chars().take(40).collect();
                *entry.tool_errors.entry(k).or_insert(0) += 1;
            }
            "provider_error" => {
                let k: String = name.unwrap_or("?").chars().take(40).collect();
                *entry.provider_errors.entry(k).or_insert(0) += 1;
            }
            _ => return,
        }
        if now - g.last_flush >= FLUSH_SECS {
            should_flush = true;
            g.last_flush = now;
        }
    }
    if should_flush {
        flush(store);
    }
}

pub fn flush(store: &dyn Store) {
    let sid = store_id(store);
    let pending: Vec<(String, RollupCounts)> = {
        let mut g = mem().lock().unwrap_or_else(|e| e.into_inner());
        let keys: Vec<(PathBuf, String)> = g
            .by_key
            .keys()
            .filter(|(s, _)| s == &sid)
            .cloned()
            .collect();
        let mut out = Vec::new();
        for k in keys {
            if let Some(c) = g.by_key.remove(&k) {
                out.push((k.1, c));
            }
        }
        out
    };
    for (day, counts) in pending {
        if let Ok(json) = serde_json::to_string(&counts) {
            let _ = store.kv_set(&format!("{PREFIX}{day}"), &json);
        }
    }
}

pub fn prune(store: &dyn Store, tz_name: &str, now: f64, keep_days: i64) -> usize {
    let cut = tz::day_offset(tz_name, now, keep_days)
        .unwrap_or_else(|_| tz::day_offset("UTC", now, keep_days).unwrap());
    store.kv_del_prefix_before(PREFIX, &cut).unwrap_or(0)
}

pub fn days(store: &dyn Store, tz_name: &str, now: f64, n: i64) -> Vec<RollupDay> {
    flush(store);
    let mut out = Vec::new();
    for i in 0..n.max(1) {
        let day = tz::day_offset(tz_name, now, i)
            .unwrap_or_else(|_| tz::day_offset("UTC", now, i).unwrap());
        let counts = load_day(store, &day);
        let usage = store.usage_day_total(&day).unwrap_or_default();
        out.push(RollupDay {
            day,
            counts,
            tokens_in: usage.prompt,
            tokens_out: usage.completion,
        });
    }
    out
}

fn top_three(map: &HashMap<String, u64>) -> String {
    if map.is_empty() {
        return "none".to_string();
    }
    let mut items: Vec<(&String, &u64)> = map.iter().collect();
    items.sort_by(|a, b| b.1.cmp(a.1).then_with(|| a.0.cmp(b.0)));
    items
        .into_iter()
        .take(3)
        .map(|(k, v)| format!("{k} {v}"))
        .collect::<Vec<_>>()
        .join(", ")
}

pub fn summary(store: &dyn Store, tz_name: &str, now: f64, n: i64) -> String {
    let rows = days(store, tz_name, now, n);
    let mut tot = RollupCounts::default();
    let mut tin = 0i64;
    let mut tout = 0i64;
    for r in rows {
        tot.turns += r.counts.turns;
        tot.tasks_done += r.counts.tasks_done;
        tot.tasks_failed += r.counts.tasks_failed;
        for (k, v) in r.counts.tool_errors {
            *tot.tool_errors.entry(k).or_insert(0) += v;
        }
        for (k, v) in r.counts.provider_errors {
            *tot.provider_errors.entry(k).or_insert(0) += v;
        }
        tin += r.tokens_in;
        tout += r.tokens_out;
    }
    format!(
        "Last {n} days: {} turns, {} tasks done, {} failed; tool errors: {}; provider errors: {}; tokens {tin} in, {tout} out.",
        tot.turns,
        tot.tasks_done,
        tot.tasks_failed,
        top_three(&tot.tool_errors),
        top_three(&tot.provider_errors)
    )
}
