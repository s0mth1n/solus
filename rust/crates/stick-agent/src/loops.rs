//! Supervised background loop registry, stall detection, lock-free state
//! snapshot (`kv["loops_state"]`, `kv["loop_stuck:<name>"]`), and bounded
//! task-label / output-tail helpers.
//!
//! Combines `backend/stick/loops.py` (declared sleep allowances cleared on the
//! next beat, per-loop stale limits) with lifecycle ideas adapted from
//! `jcode-swarm-core` (typed lifecycle states, lock-free snapshots, clean task
//! labels, and UTF-8-safe recent-output tails).

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_core::clock::Clock;
use stick_core::signals::InterruptSignal;
use stick_core::Store;
use tokio::task::JoinHandle;

pub const KV_LOOPS_STATE: &str = "loops_state";
pub const KV_STUCK_PREFIX: &str = "loop_stuck:";
pub const MAX_SNAPSHOT_BYTES: usize = 16 * 1024;
pub const MAX_TASK_LABEL_CHARS: usize = 48;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LoopStatus {
    Running,
    RunningStale,
    Stopped,
    Failed,
    Crashed,
}

#[derive(Debug, Clone)]
pub struct LoopSpec {
    pub name: &'static str,
    pub label: &'static str,
    pub does: &'static str,
    pub stale_s: f64,
    pub period_s: f64,
}

pub fn default_specs(jobs_poll_s: u64, heartbeat_minutes: u64, budget_minutes: u64) -> Vec<LoopSpec> {
    let mut specs = vec![
        LoopSpec {
            name: "alive",
            label: "the liveness loop",
            does: "writes the pulse that tells the next boot a kill from a clean stop",
            stale_s: 120.0,
            period_s: 20.0,
        },
        LoopSpec {
            name: "schedule",
            label: "the schedule runner",
            does: "fires reminders and schedules",
            stale_s: 180.0,
            period_s: 20.0,
        },
        LoopSpec {
            name: "delivery",
            label: "the delivery loop",
            does: "sends finished work to the owner",
            stale_s: 120.0,
            period_s: 0.0,
        },
        LoopSpec {
            name: "jobs",
            label: "the nightly jobs",
            does: "prune, backup, and integrity checks",
            stale_s: 900.0,
            period_s: jobs_poll_s as f64,
        },
        LoopSpec {
            name: "mempressure",
            label: "the memory guard",
            does: "pauses new work before the box runs out of memory",
            stale_s: 180.0,
            period_s: 30.0,
        },
        LoopSpec {
            name: "watches",
            label: "the page watcher",
            does: "checks watched web pages and conditions",
            stale_s: 300.0,
            period_s: 60.0,
        },
    ];
    if heartbeat_minutes > 0 {
        specs.push(LoopSpec {
            name: "heartbeat",
            label: "the heartbeat",
            does: "runs the quiet self-review checklist",
            stale_s: 3600.0,
            period_s: (heartbeat_minutes as f64) * 60.0,
        });
    }
    if budget_minutes > 0 {
        specs.push(LoopSpec {
            name: "budget",
            label: "the store budget",
            does: "holds every growing store to its bound",
            stale_s: 3600.0,
            period_s: (budget_minutes as f64) * 60.0,
        });
    }
    specs
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LoopEndedRecord {
    pub at: f64,
    pub how: String, // "returned" | "died" | "cancelled"
    pub err: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LoopSnapshot {
    pub at: f64,
    pub running: HashMap<String, f64>,
    pub ended: HashMap<String, LoopEndedRecord>,
    pub dropped: usize,
    pub overflow: usize,
}

#[derive(Debug, Clone, PartialEq)]
pub struct LoopReportRow {
    pub name: String,
    pub label: String,
    pub status: LoopStatus,
    pub age_s: i64,
    pub stale_s: i64,
    pub wait_s: i64,
    pub doing: String,
}

#[derive(Default)]
struct RegistryInner {
    specs: HashMap<String, LoopSpec>,
    beats: HashMap<String, f64>,
    doing: HashMap<String, String>,
    idle_s: HashMap<String, f64>,
    ended: HashMap<String, LoopEndedRecord>,
    dropped: usize,
}

#[derive(Clone)]
pub struct LoopRegistry {
    boot_ts: f64,
    inner: Arc<Mutex<RegistryInner>>,
}

impl LoopRegistry {
    pub fn new(boot_ts: f64, specs: Vec<LoopSpec>) -> Self {
        let mut map = HashMap::new();
        for s in specs {
            map.insert(s.name.to_string(), s);
        }
        Self {
            boot_ts,
            inner: Arc::new(Mutex::new(RegistryInner {
                specs: map,
                ..Default::default()
            })),
        }
    }

    pub fn beat(&self, name: &str, now: f64) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        g.beats.insert(name.to_string(), now);
        g.doing.remove(name);
        // Clear declared sleep so a woken loop that wedges cannot hide behind its old sleep.
        g.idle_s.remove(name);
        g.ended.remove(name);
    }

    pub fn waiting(&self, name: &str, doing: &str, seconds: Option<f64>) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let short: String = doing.chars().take(80).collect();
        g.doing.insert(name.to_string(), short);
        if let Some(s) = seconds {
            g.idle_s.insert(name.to_string(), s.max(0.0));
        }
    }

    pub fn record_ended(&self, name: &str, how: &str, err: &str, now: f64) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if g.ended.len() >= 32 && !g.ended.contains_key(name) {
            g.dropped += 1;
        }
        let short_err: String = err.chars().take(120).collect();
        g.ended.insert(
            name.to_string(),
            LoopEndedRecord {
                at: now,
                how: how.to_string(),
                err: short_err,
            },
        );
    }

    pub fn stale_limit(&self, name: &str) -> f64 {
        let g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(spec) = g.specs.get(name) else {
            return 0.0;
        };
        let idle = g.idle_s.get(name).copied().unwrap_or(0.0);
        spec.stale_s + spec.period_s.max(idle)
    }

    pub fn state(&self, now: f64) -> Vec<LoopReportRow> {
        let g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let mut out = Vec::new();
        for (name, spec) in &g.specs {
            let last = g.beats.get(name).copied().unwrap_or(self.boot_ts);
            let age = (now - last).max(0.0);
            let idle = g.idle_s.get(name).copied().unwrap_or(0.0);
            let limit = spec.stale_s + spec.period_s.max(idle);
            let status = if let Some(end) = g.ended.get(name) {
                match end.how.as_str() {
                    "died" => LoopStatus::Crashed,
                    "cancelled" | "returned" => LoopStatus::Stopped,
                    _ => LoopStatus::Failed,
                }
            } else if limit > 0.0 && age > limit {
                LoopStatus::RunningStale
            } else {
                LoopStatus::Running
            };
            out.push(LoopReportRow {
                name: name.clone(),
                label: spec.label.to_string(),
                status,
                age_s: age as i64,
                stale_s: limit as i64,
                wait_s: idle as i64,
                doing: g.doing.get(name).cloned().unwrap_or_default(),
            });
        }
        out.sort_by(|a, b| a.name.cmp(&b.name));
        out
    }

    pub fn stuck(&self, now: f64) -> Vec<LoopReportRow> {
        self.state(now)
            .into_iter()
            .filter(|r| r.status == LoopStatus::RunningStale)
            .collect()
    }

    /// Persist a bounded lock-free snapshot into `kv["loops_state"]` and sync
    /// `kv["loop_stuck:<name>"]` markers for `health`.
    pub fn flush_to_store(&self, store: &dyn Store, now: f64) {
        let (running, ended, dropped, stale_rows) = {
            let g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let mut running = HashMap::new();
            let mut stale = Vec::new();
            for (name, spec) in &g.specs {
                if !g.ended.contains_key(name) {
                    let last = g.beats.get(name).copied().unwrap_or(self.boot_ts);
                    running.insert(format!("loop:{name}"), last);
                    let idle = g.idle_s.get(name).copied().unwrap_or(0.0);
                    let limit = spec.stale_s + spec.period_s.max(idle);
                    if limit > 0.0 && (now - last) > limit {
                        stale.push((name.clone(), format!("quiet {}s (limit {}s)", (now - last) as i64, limit as i64)));
                    }
                }
            }
            let ended: HashMap<String, LoopEndedRecord> = g
                .ended
                .iter()
                .map(|(k, v)| (format!("loop:{k}"), v.clone()))
                .collect();
            (running, ended, g.dropped, stale)
        };
        let mut snap = LoopSnapshot {
            at: now,
            running,
            ended,
            dropped,
            overflow: 0,
        };
        if let Ok(encoded) = serde_json::to_string(&snap) {
            if encoded.len() > MAX_SNAPSHOT_BYTES {
                snap.overflow = encoded.len();
                snap.ended.clear();
            }
        }
        if let Ok(final_json) = serde_json::to_string(&snap) {
            let _ = store.kv_set(KV_LOOPS_STATE, &final_json);
        }
        let existing_stuck = store.kv_prefix(KV_STUCK_PREFIX).unwrap_or_default();
        let active_names: std::collections::HashSet<&str> =
            stale_rows.iter().map(|(n, _)| n.as_str()).collect();
        for (k, _) in existing_stuck {
            let bare = k.strip_prefix(KV_STUCK_PREFIX).unwrap_or(&k);
            if !active_names.contains(bare) {
                let _ = store.kv_del(&k);
            }
        }
        for (name, why) in stale_rows {
            let _ = store.kv_set(&format!("{KV_STUCK_PREFIX}{name}"), &why);
        }
    }
}

/// Supervise an async loop body: catches unexpected returns and errors, records
/// end state in `LoopRegistry`, and restarts with bounded backoff until
/// `shutdown` fires.
pub fn spawn_supervised<F, Fut>(
    name: &'static str,
    registry: LoopRegistry,
    clock: Arc<dyn Clock>,
    shutdown: InterruptSignal,
    max_restarts: usize,
    mut make_fut: F,
) -> JoinHandle<()>
where
    F: FnMut(LoopRegistry, InterruptSignal) -> Fut + Send + 'static,
    Fut: std::future::Future<Output = Result<(), String>> + Send + 'static,
{
    tokio::spawn(async move {
        let mut backoff_s = 1u64;
        let mut restarts = 0usize;
        loop {
            if shutdown.is_set() {
                registry.record_ended(name, "cancelled", "", clock.now_unix());
                return;
            }
            registry.beat(name, clock.now_unix());
            let fut = make_fut(registry.clone(), shutdown.clone());
            let inner = tokio::spawn(fut).await;
            if shutdown.is_set() {
                registry.record_ended(name, "cancelled", "", clock.now_unix());
                return;
            }
            let (how, err) = match inner {
                Ok(Ok(())) => ("returned", String::new()),
                Ok(Err(e)) => ("died", e),
                Err(join_err) => {
                    if join_err.is_cancelled() {
                        ("cancelled", String::new())
                    } else {
                        ("died", join_err.to_string())
                    }
                }
            };
            registry.record_ended(name, how, &err, clock.now_unix());
            if restarts >= max_restarts {
                return;
            }
            restarts += 1;
            let wait = Duration::from_secs(backoff_s);
            backoff_s = (backoff_s * 2).min(60);
            tokio::select! {
                _ = shutdown.notified() => {
                    registry.record_ended(name, "cancelled", "", clock.now_unix());
                    return;
                }
                _ = clock.sleep(wait) => {}
            }
        }
    })
}

/// Derive a clean 1-line task/job label (adapted from `jcode-swarm-core::derive_swarm_task_label`).
pub fn derive_task_label(text: &str) -> Option<String> {
    let line = text.lines().map(str::trim).find(|ln| !ln.is_empty())?;
    let stripped = line
        .trim_start_matches(['#', '-', '*', '>', ' '])
        .trim_end_matches(':')
        .trim();
    let collapsed = stripped.split_whitespace().collect::<Vec<_>>().join(" ");
    if collapsed.is_empty() {
        return None;
    }
    if collapsed.chars().count() <= MAX_TASK_LABEL_CHARS {
        return Some(collapsed);
    }
    let head: String = collapsed
        .chars()
        .take(MAX_TASK_LABEL_CHARS.saturating_sub(1))
        .collect();
    Some(format!("{}…", head.trim_end()))
}

/// Keep the newest assistant-visible chunks within an approximate 4-bytes/token
/// budget on valid UTF-8 boundaries (adapted from `jcode-swarm-core::recent_output_tail`).
pub fn recent_output_tail<'a>(
    chunks: impl DoubleEndedIterator<Item = &'a str>,
    max_tokens: usize,
) -> Option<String> {
    let mut remaining = max_tokens.saturating_mul(4);
    let mut parts = Vec::new();
    for chunk in chunks.rev().map(str::trim).filter(|c| !c.is_empty()) {
        if remaining == 0 {
            break;
        }
        if !parts.is_empty() {
            if remaining <= 2 {
                break;
            }
            remaining -= 2;
        }
        let mut start = chunk.len().saturating_sub(remaining);
        while !chunk.is_char_boundary(start) {
            start += 1;
        }
        let tail = &chunk[start..];
        if tail.is_empty() {
            break;
        }
        remaining = remaining.saturating_sub(tail.len());
        parts.push(tail);
        if start > 0 {
            break;
        }
    }
    parts.reverse();
    let out = parts.join("\n\n");
    let trimmed = out.trim();
    (!trimmed.is_empty()).then(|| trimmed.to_string())
}
