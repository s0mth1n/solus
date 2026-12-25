//! Read-only deploy health check matching `backend/stick/health.py`.
//!
//! Never starts anything, mutates the store, or prints secret values. Uses pure
//! safe Rust (`/proc/locks`, `/proc/<pid>/cmdline`, and read-only SQLite URI).

use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use stick_core::config::Config;
use stick_core::env::EnvSource;
use stick_store::ops;

pub const POLL_DEAF_S: f64 = 150.0;

pub fn read_pid(data_dir: &Path) -> Option<u32> {
    fs::read_to_string(data_dir.join("stick.pid"))
        .ok()?
        .trim()
        .parse::<u32>()
        .ok()
}

pub fn pid_alive(pid: u32) -> bool {
    let Ok(raw) = fs::read(format!("/proc/{pid}/cmdline")) else {
        return false;
    };
    let cmd = String::from_utf8_lossy(&raw);
    cmd.contains("stick") || cmd.contains("solus")
}

/// Inspect `stick.lock` state via `/proc/locks` inode match (pure safe Rust).
pub fn lock_state(data_dir: &Path) -> String {
    let path = data_dir.join("stick.lock");
    if !path.exists() {
        return "missing".to_string();
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if let Ok(meta) = fs::metadata(&path) {
            let ino = meta.ino();
            if let Ok(locks) = fs::read_to_string("/proc/locks") {
                for line in locks.lines() {
                    if !line.contains("FLOCK") {
                        continue;
                    }
                    // Field format: `<idx>: FLOCK ADVISORY WRITE <pid> <maj>:<min>:<ino> 0 EOF`
                    if let Some(id_tok) = line.split_whitespace().nth(5) {
                        if let Some(lock_ino_s) = id_tok.rsplit(':').next() {
                            if lock_ino_s.parse::<u64>().ok() == Some(ino) {
                                return "held".to_string();
                            }
                        }
                    }
                }
            }
        }
    }
    if let Some(pid) = read_pid(data_dir) {
        if pid_alive(pid) {
            return "held".to_string();
        }
    }
    "free".to_string()
}

fn proc_start_wall(pid: u32) -> Option<f64> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = fs::metadata(format!("/proc/{pid}")).ok()?;
        return Some(meta.ctime() as f64);
    }
    #[cfg(not(unix))]
    {
        let _ = pid;
        None
    }
}

pub fn check(cfg: &Config, env: &dyn EnvSource, now: f64) -> Value {
    let data_dir = &cfg.data_dir;
    let lock = lock_state(data_dir);
    let pid_now = read_pid(data_dir);
    let up = lock == "held" || pid_now.map(pid_alive).unwrap_or(false);

    let mut problems: Vec<String> = Vec::new();
    if !up {
        let pid_note = match pid_now {
            Some(p) => format!(", pid {p} is gone"),
            None => String::new(),
        };
        problems.push(format!("process is not running (data-dir lock {lock}{pid_note})"));
    }

    // Store read-only check.
    let db_path = data_dir.join("stick.db");
    let (store_ok, store_err) = if !data_dir.is_dir() {
        (false, format!("the data folder is not there: {}", data_dir.display()))
    } else if !db_path.exists() {
        (false, "the data folder holds no database file yet".to_string())
    } else {
        match ops::ro_store_can_read_kv(data_dir) {
            Ok(()) => (true, String::new()),
            Err(e) => (false, e.to_string()),
        }
    };
    if !store_ok {
        problems.push(format!("store will not open: {store_err}"));
    }

    // Alive pulse check.
    let alive_ts = ops::ro_kv_get(data_dir, "alive_ts").and_then(|s| s.trim().parse::<f64>().ok());
    let start_wall = pid_now.and_then(proc_start_wall);
    let pulse_predates = match (alive_ts, start_wall) {
        (Some(a), Some(s)) => a < s,
        _ => false,
    };
    if up && pulse_predates {
        problems.push(
            "the agent has not written a pulse since starting; it may still be booting or writes are failing"
                .to_string(),
        );
    }

    // Providers summary (key status only, never values).
    let mut prov_items = Vec::new();
    let mut with_key = 0usize;
    let mut no_window = Vec::new();
    for p in &cfg.providers {
        if !p.enabled {
            continue;
        }
        let key_state = if p.keyless {
            with_key += 1;
            "keyless"
        } else if !p.api_key(&cfg.env_overrides, env).is_empty() {
            with_key += 1;
            "set"
        } else {
            "missing"
        };
        if p.context == 0 {
            no_window.push(p.name.clone());
        }
        prov_items.push(json!({
            "name": p.name,
            "model": p.model,
            "key_env": p.api_key_env,
            "key": key_state,
            "window": p.context,
        }));
    }
    if with_key == 0 {
        problems.push("no provider has its key in the environment".to_string());
    }

    // Telegram status.
    let tg_on = cfg.telegram_enabled(env);
    let last_poll =
        ops::ro_kv_get(data_dir, "tg_last_poll").and_then(|s| s.trim().parse::<f64>().ok());
    let last_poll_age = last_poll.map(|t| (now - t).max(0.0).round());
    if tg_on && up {
        if let Some(gave_up) = ops::ro_kv_get(data_dir, "poll_stopped").filter(|s| !s.is_empty()) {
            problems.push(format!(
                "the telegram poller gave up and nothing is reading messages: {gave_up}"
            ));
        } else if let Some(age) = last_poll_age {
            if age > POLL_DEAF_S {
                problems.push(format!(
                    "the telegram poller has not completed a round trip for {}s",
                    age as i64
                ));
            }
        }
        if cfg.allowed_users.is_empty() && cfg.telegram_unknown_senders == "silent" {
            problems.push(
                "telegram allowlist is empty and unknown senders are ignored, so nobody can reach the bot"
                    .to_string(),
            );
        }
    }

    // Loop registry snapshot.
    let loops_raw = ops::ro_kv_get(data_dir, "loops_state");
    let stuck_rows = ops::ro_kv_prefix(data_dir, "loop_stuck:");
    let mut loop_summary = Vec::new();
    let mut loops_known = false;
    if let Some(raw) = loops_raw {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            loops_known = true;
            if let Some(running) = val.get("running").and_then(Value::as_object) {
                for name in running.keys() {
                    let bare = name.strip_prefix("loop:").unwrap_or(name);
                    if stuck_rows
                        .iter()
                        .any(|(k, v)| k.strip_prefix("loop_stuck:") == Some(bare) && !v.is_empty())
                    {
                        loop_summary.push(format!("{bare} STUCK"));
                        problems.push(format!("the {bare} loop is stuck"));
                    } else {
                        loop_summary.push(format!("{bare} running"));
                    }
                }
            }
            if let Some(ended) = val.get("ended").and_then(Value::as_object) {
                for (name, end) in ended {
                    let bare = name.strip_prefix("loop:").unwrap_or(name);
                    let how = end.get("how").and_then(Value::as_str).unwrap_or("ended");
                    let err = end.get("err").and_then(Value::as_str).unwrap_or("");
                    loop_summary.push(format!("{bare} STOPPED"));
                    if up {
                        problems.push(format!("the {bare} loop stopped ({how}: {err})"));
                    }
                }
            }
        }
    }
    loop_summary.sort();

    let ok = problems.is_empty();
    let status = if ok {
        "ok"
    } else if up && store_ok {
        "degraded"
    } else {
        "FAILED"
    };

    json!({
        "ok": ok,
        "status": status,
        "problems": problems,
        "process": {
            "state": if up { "up" } else { "down" },
            "pid": if up { pid_now } else { None },
            "lock": lock,
            "data_dir": data_dir.display().to_string(),
        },
        "store": {
            "ok": store_ok,
            "error": store_err,
        },
        "providers": {
            "count": prov_items.len(),
            "with_key": with_key,
            "items": prov_items,
            "no_window": no_window,
        },
        "telegram": {
            "enabled": tg_on,
            "allowlist": cfg.allowed_users.len(),
            "last_poll_age_s": last_poll_age,
        },
        "loops": {
            "known": loops_known,
            "summary": loop_summary,
        },
    })
}

pub fn render(h: &Value) -> String {
    let mut lines = Vec::new();
    let p_state = h["process"]["state"].as_str().unwrap_or("down");
    let pid_part = h["process"]["pid"]
        .as_u64()
        .map(|p| format!(" (pid {p})"))
        .unwrap_or_default();
    let data_dir = h["process"]["data_dir"].as_str().unwrap_or("");
    lines.push(format!("process:   {p_state}{pid_part}, data dir {data_dir}"));

    if h["store"]["ok"].as_bool().unwrap_or(false) {
        lines.push("store:     opens".to_string());
    } else {
        lines.push(format!(
            "store:     FAILS: {}",
            h["store"]["error"].as_str().unwrap_or("unknown")
        ));
    }

    if h["loops"]["known"].as_bool().unwrap_or(false) {
        let items: Vec<&str> = h["loops"]["summary"]
            .as_array()
            .map(|a| a.iter().filter_map(Value::as_str).collect())
            .unwrap_or_default();
        if items.is_empty() {
            lines.push("loops:     no loops recorded".to_string());
        } else {
            lines.push(format!("loops:     {}", items.join(", ")));
        }
    } else {
        lines.push("loops:     no loop registry yet".to_string());
    }

    let with_key = h["providers"]["with_key"].as_u64().unwrap_or(0);
    let count = h["providers"]["count"].as_u64().unwrap_or(0);
    let no_win: Vec<&str> = h["providers"]["no_window"]
        .as_array()
        .map(|a| a.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();
    let win_note = if no_win.is_empty() {
        String::new()
    } else {
        format!(", no declared window for {}", no_win.join(", "))
    };
    lines.push(format!("providers: {with_key}/{count} with a key{win_note}"));

    let tg_on = h["telegram"]["enabled"].as_bool().unwrap_or(false);
    if tg_on {
        let allow = h["telegram"]["allowlist"].as_u64().unwrap_or(0);
        let age = h["telegram"]["last_poll_age_s"]
            .as_f64()
            .map(|a| format!(", last poll {}s ago", a as i64))
            .unwrap_or_else(|| ", no poll yet".to_string());
        lines.push(format!("telegram:  on, allowlist {allow}{age}"));
    } else {
        lines.push("telegram:  off".to_string());
    }

    if let Some(probs) = h["problems"].as_array() {
        for p in probs.iter().filter_map(Value::as_str) {
            lines.push(format!("problem:   {p}"));
        }
    }
    let status = h["status"].as_str().unwrap_or("FAILED");
    lines.push(format!("status:    {status}"));
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    use stick_core::env::MapEnv;
    use stick_core::Store;
    use stick_store::SqliteStore;

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> std::path::PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-health-test-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn reports_down_missing_key_loops_and_never_leaks_secret() {
        let root = temp_dir("basic");
        let data = root.join("data");
        let yaml = format!(
            "services:\n  app_api: true\npaths:\n  data: {}\nproviders:\n  - name: p1\n    base_url: http://127.0.0.1/v1\n    api_key_env: K1\n    model: m1\n",
            data.display()
        );
        let env_missing = MapEnv::default();
        let cfg = Config::parse_str(&yaml, false, &env_missing).unwrap();
        let h_down = check(&cfg, &env_missing, 1_766_664_000.0);
        assert_eq!(h_down["status"], "FAILED");
        assert_eq!(h_down["process"]["state"], "down");
        assert_eq!(h_down["providers"]["with_key"], 0);
        let rendered = render(&h_down);
        assert!(rendered.contains("FAILED"), "{rendered}");

        // With store + loops_state + secret key set: store opens, loop states reported,
        // and secret value never appears in JSON or rendered output.
        let st = SqliteStore::open(&data).unwrap();
        st.kv_set(
            "loops_state",
            r#"{"at":100,"running":{"loop:alive":100},"ended":{"loop:jobs":{"at":90,"how":"died","err":"boom"}}}"#,
        )
        .unwrap();
        st.kv_set("loop_stuck:alive", "quiet 200s").unwrap();
        drop(st);

        let secret = "sk-super-secret-value-99999";
        let env_ok = MapEnv::from_pairs([("K1", secret)]);
        let h_ok = check(&cfg, &env_ok, 1_766_664_000.0);
        assert_eq!(h_ok["store"]["ok"], true);
        assert_eq!(h_ok["providers"]["with_key"], 1);
        assert_eq!(h_ok["loops"]["known"], true);
        let dump = format!("{h_ok}\n{}", render(&h_ok));
        assert!(dump.contains("alive STUCK") && dump.contains("jobs STOPPED"), "{dump}");
        assert!(!dump.contains(secret), "secret value leaked into health output");

        let _ = fs::remove_dir_all(&root);
    }
}
