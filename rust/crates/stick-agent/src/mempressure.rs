//! Memory pressure guard matching `backend/stick/mempressure.py` (VISION V54, V55).
//!
//! Reads the box's real memory limit in pure safe Rust (zero `unsafe`/`libc`):
//! 1. `/proc/self/limits` ("Max address space")
//! 2. `/sys/fs/cgroup/memory.max` (cgroup v2)
//! 3. `/proc/meminfo` ("MemTotal")
//!
//! Uses hysteresis (`pause_percent` default 85, `resume_percent` default 70),
//! persists state in `kv["mempressure_state"]`, names where the limit came from,
//! names what is held back, and resumes automatically without a restart.

use std::fs;
use std::sync::{Arc, Mutex};
use stick_core::Store;

pub const KV_STATE: &str = "mempressure_state";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MemState {
    Ok,
    Tight,
    Paused,
}

impl MemState {
    pub fn as_str(self) -> &'static str {
        match self {
            MemState::Ok => "ok",
            MemState::Tight => "tight",
            MemState::Paused => "paused",
        }
    }

    pub fn from_str(s: &str) -> Self {
        match s.trim() {
            "paused" => MemState::Paused,
            "tight" => MemState::Tight,
            _ => MemState::Ok,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct MemReading {
    pub ok: bool,
    pub limit_mb: u64,
    pub limit_from: String,
    pub rss_mb: u64,
    pub used_percent: Option<f64>,
    pub available_mb: u64,
}

pub trait MemoryProbe: Send + Sync {
    fn measure(&self) -> MemReading;
}

/// Real Linux `/proc` + cgroup v2 probe.
pub struct ProcMemoryProbe;

impl MemoryProbe for ProcMemoryProbe {
    fn measure(&self) -> MemReading {
        let (limit_mb, limit_from) = real_limit_mb();
        let rss_mb = real_rss_mb();
        let available_mb = real_available_mb();
        let used_percent = if limit_mb > 0 {
            Some(((100.0 * rss_mb as f64 / limit_mb as f64) * 10.0).round() / 10.0)
        } else {
            None
        };
        MemReading {
            ok: limit_mb > 0 && rss_mb > 0,
            limit_mb,
            limit_from: limit_from.to_string(),
            rss_mb,
            used_percent,
            available_mb,
        }
    }
}

fn bytes_to_mb(b: u64) -> u64 {
    b / (1024 * 1024)
}

fn kb_to_mb(kb: u64) -> u64 {
    kb / 1024
}

pub fn real_limit_mb() -> (u64, &'static str) {
    // 1. Address-space soft limit from /proc/self/limits (no unsafe libc needed).
    if let Ok(text) = fs::read_to_string("/proc/self/limits") {
        if let Some(bytes) = parse_rlimit_as_bytes(&text) {
            return (bytes_to_mb(bytes), "address-space cap");
        }
    }
    // 2. cgroup v2: this process's own group (a systemd service keeps its cap
    //    there, not at the top) and every group above it; the tightest wins.
    let own = fs::read_to_string("/proc/self/cgroup").unwrap_or_default();
    if let Some(bytes) = cgroup_limit_bytes(std::path::Path::new("/sys/fs/cgroup"), &own) {
        return (bytes_to_mb(bytes), "cgroup memory.max");
    }
    // 3. Machine MemTotal from /proc/meminfo.
    if let Ok(text) = fs::read_to_string("/proc/meminfo") {
        if let Some(kb) = parse_meminfo_kb(&text, "MemTotal:") {
            return (kb_to_mb(kb), "MemTotal");
        }
    }
    (0, "unknown")
}

/// What this process may really use: the machine's RAM, or less under a
/// service cap.
pub fn usable_ram_mb(total_mb: u64) -> u64 {
    let own = std::fs::read_to_string("/proc/self/cgroup").unwrap_or_default();
    match cgroup_limit_bytes(std::path::Path::new("/sys/fs/cgroup"), &own) {
        Some(bytes) => total_mb.min(bytes / (1024 * 1024)),
        None => total_mb,
    }
}

/// The smallest `memory.max` from this process's cgroup up to the root.
pub fn cgroup_limit_bytes(root: &std::path::Path, proc_self_cgroup: &str) -> Option<u64> {
    let own = proc_self_cgroup
        .lines()
        .find_map(|line| line.strip_prefix("0::"))
        .unwrap_or("/");
    let mut dir = root.join(own.trim().trim_start_matches('/'));
    let mut tightest: Option<u64> = None;
    loop {
        let limit = fs::read_to_string(dir.join("memory.max"))
            .ok()
            .and_then(|t| t.trim().parse::<u64>().ok())
            .filter(|b| *b > 0);
        if let Some(bytes) = limit {
            tightest = Some(tightest.map_or(bytes, |t| t.min(bytes)));
        }
        if dir == root || !dir.pop() {
            return tightest;
        }
    }
}

pub fn parse_rlimit_as_bytes(limits_text: &str) -> Option<u64> {
    for line in limits_text.lines() {
        if let Some(rest) = line.strip_prefix("Max address space") {
            let soft = rest.split_whitespace().next()?;
            if soft.eq_ignore_ascii_case("unlimited") {
                return None;
            }
            let val = soft.parse::<u64>().ok()?;
            return (val > 0).then_some(val);
        }
    }
    None
}

pub fn parse_meminfo_kb(text: &str, key: &str) -> Option<u64> {
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix(key) {
            return rest.split_whitespace().next()?.parse::<u64>().ok();
        }
    }
    None
}

pub fn real_rss_mb() -> u64 {
    fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|t| parse_meminfo_kb(&t, "VmRSS:"))
        .map(kb_to_mb)
        .unwrap_or(0)
}

pub fn real_available_mb() -> u64 {
    fs::read_to_string("/proc/meminfo")
        .ok()
        .and_then(|t| parse_meminfo_kb(&t, "MemAvailable:"))
        .map(kb_to_mb)
        .unwrap_or(0)
}

/// Hysteresis transition: pause at `>= pause_percent`, resume only at `<= resume_percent`.
/// Unreadable measurements keep the previous state rather than guessing.
pub fn decide(m: &MemReading, pause_percent: u8, resume_percent: u8, state: MemState) -> MemState {
    if !m.ok {
        return state;
    }
    let Some(pct) = m.used_percent else {
        return state;
    };
    let pause = pause_percent as f64;
    let resume = resume_percent as f64;
    if state == MemState::Paused {
        return if pct > resume {
            MemState::Paused
        } else {
            MemState::Ok
        };
    }
    if pct >= pause {
        MemState::Paused
    } else if pct >= (pause + resume) / 2.0 {
        MemState::Tight
    } else {
        MemState::Ok
    }
}

/// Always names where the memory limit came from (VISION V55) and what is held
/// back when paused (VISION V54).
pub fn format_line(
    state: MemState,
    m: &MemReading,
    held: &[String],
    pause_percent: u8,
    resume_percent: u8,
) -> String {
    let pct = m.used_percent.unwrap_or(0.0);
    let what = format!(
        "memory: {pct}% of the {} MB limit ({} MB resident, limit from {})",
        m.limit_mb, m.rss_mb, m.limit_from
    );
    match state {
        MemState::Paused => {
            let held_str = if held.is_empty() {
                "new work".to_string()
            } else {
                held.join(", ")
            };
            format!(
                "{what} - paused: {held_str}. Nothing new starts until it drops under {resume_percent}%, and it resumes on its own."
            )
        }
        MemState::Tight => {
            format!("{what} - close to the pause mark ({pause_percent}%), holding off heavy jobs.")
        }
        MemState::Ok => format!("{what} - fine."),
    }
}

struct GuardInner {
    state: MemState,
    held: Vec<String>,
    last: Option<MemReading>,
}

pub struct MemGuard {
    store: Arc<dyn Store>,
    probe: Arc<dyn MemoryProbe>,
    pause_percent: u8,
    resume_percent: u8,
    /// How often a held job looks again.
    recheck: std::time::Duration,
    inner: Mutex<GuardInner>,
}

impl MemGuard {
    pub fn new(
        store: Arc<dyn Store>,
        probe: Arc<dyn MemoryProbe>,
        pause_percent: u8,
        resume_percent: u8,
    ) -> Self {
        let initial = store
            .kv_get(KV_STATE)
            .ok()
            .flatten()
            .map(|s| MemState::from_str(&s))
            .unwrap_or(MemState::Ok);
        Self {
            store,
            probe,
            pause_percent: if pause_percent == 0 { 85 } else { pause_percent },
            resume_percent: if resume_percent == 0 { 70 } else { resume_percent },
            recheck: std::time::Duration::from_secs(10),
            inner: Mutex::new(GuardInner {
                state: initial,
                held: Vec::new(),
                last: None,
            }),
        }
    }

    pub fn system(store: Arc<dyn Store>, pause_percent: u8, resume_percent: u8) -> Self {
        Self::new(store, Arc::new(ProcMemoryProbe), pause_percent, resume_percent)
    }

    pub fn state(&self) -> MemState {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).state
    }

    pub fn held_items(&self) -> Vec<String> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .held
            .clone()
    }

    /// Sample memory, update state with hysteresis, persist on change, and
    /// return `(state, reading, transition_line)` where `transition_line` is
    /// non-empty only when the state actually changed.
    pub fn sample(&self) -> (MemState, MemReading, String) {
        let m = self.probe.measure();
        let (was, next, line) = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let was = g.state;
            let next = decide(&m, self.pause_percent, self.resume_percent, was);
            g.state = next;
            g.last = Some(m.clone());
            let line = if next != was {
                let txt = format_line(next, &m, &g.held, self.pause_percent, self.resume_percent);
                if next == MemState::Ok {
                    g.held.clear();
                }
                txt
            } else {
                String::new()
            };
            (was, next, line)
        };
        if next != was {
            let _ = self.store.kv_set(KV_STATE, next.as_str());
        }
        (next, m, line)
    }

    pub fn with_recheck(mut self, every: std::time::Duration) -> Self {
        self.recheck = every;
        self
    }

    pub fn recheck(&self) -> std::time::Duration {
        self.recheck
    }

    /// Gate new work. Returns `Ok(())` when permitted, or `Err(plain_reason)`
    /// naming the limit source, held-back item, and resume threshold.
    pub fn allows(&self, what: &str) -> Result<(), String> {
        let (state, m, _line) = self.sample();
        if state != MemState::Paused {
            return Ok(());
        }
        {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if !g.held.iter().any(|h| h == what) {
                g.held.push(what.to_string());
            }
        }
        let pct = m.used_percent.unwrap_or(0.0);
        Err(format!(
            "memory is tight: {pct}% of the {} MB limit in use (limit from {}), so I have not started {what}. It starts on its own once it drops under {}%.",
            m.limit_mb, m.limit_from, self.resume_percent
        ))
    }

    pub fn note_finished(&self, what: &str) {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        g.held.retain(|h| h != what);
    }
}
