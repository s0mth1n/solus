//! Self-check (`stick doctor`) and safe repairs (`--fix` / `--dry-run`)
//! matching `backend/stick/doctor.py`.
//!
//! Redaction, risk scoring, and shell-gate checks live in the separate
//! `stick-safety` crate and are reported here as skipped until integrated.

use crate::ops::health;
use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::process::Command;
use stick_core::config::Config;
use stick_core::env::EnvSource;
use stick_core::tz;
use stick_store::{backup, migrations, ops};

const PRIVATE_FILES: &[&str] = &[
    "app_token",
    "arc_token",
    ".env",
    "secrets.json",
    "secrets.key",
    "telegram_pairing.json",
    "provider_env.json",
];
const PRIVATE_WARN: &[&str] = &["stick.db", "log.jsonl"];

#[derive(Debug, Clone)]
pub struct CheckItem {
    pub id: String,
    pub level: &'static str, // "ok" | "warn" | "fail" | "skip"
    pub message: String,
    pub fix: String,
}

#[derive(Debug, Clone)]
pub struct RepairItem {
    pub id: String,
    pub action: String,
    pub ok: bool,
    pub error: String,
}

fn file_mode(path: &Path) -> Option<u32> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        return fs::metadata(path).ok().map(|m| m.permissions().mode() & 0o777);
    }
    #[cfg(not(unix))]
    {
        let _ = path;
        None
    }
}

fn set_mode(path: &Path, mode: u32) -> std::io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(mode))
    }
    #[cfg(not(unix))]
    {
        let _ = (path, mode);
        Ok(())
    }
}

fn disk_free_mb(path: &Path) -> Option<u64> {
    let out = Command::new("df")
        .args(["-Pm"])
        .arg(path)
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let data_line = text.lines().nth(1)?;
    data_line.split_whitespace().nth(3)?.parse::<u64>().ok()
}

fn raw_approval_mode(cfg_path: &Path) -> Option<String> {
    let text = fs::read_to_string(cfg_path).ok()?;
    if text.trim_start().starts_with('{') {
        let v: Value = serde_json::from_str(&text).ok()?;
        return v.get("approval_mode").and_then(Value::as_str).map(ToString::to_string);
    }
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with('#') {
            continue;
        }
        if let Some(rest) = trimmed.strip_prefix("approval_mode:") {
            let val = rest.split('#').next().unwrap_or("").trim().trim_matches('"').trim_matches('\'');
            return Some(val.to_string());
        }
    }
    None
}

/// Rewrite one top-level YAML scalar or JSON key without disturbing comments or
/// other lines (matching `doctor.py::_set_scalar`).
pub fn set_top_scalar(text: &str, key: &str, value: &str) -> Option<String> {
    if text.trim_start().starts_with('{') {
        let mut obj: Value = serde_json::from_str(text).ok()?;
        let map = obj.as_object_mut()?;
        if !map.contains_key(key) {
            return None;
        }
        map.insert(key.to_string(), Value::String(value.to_string()));
        return Some(format!("{}\n", serde_json::to_string_pretty(&obj).ok()?));
    }
    let pfx = format!("{key}:");
    let mut found = false;
    let mut out = Vec::new();
    for line in text.lines() {
        if !found && line.starts_with(&pfx) {
            let rest = &line[pfx.len()..];
            let comment = rest.find('#').map(|i| format!(" {}", &rest[i..])).unwrap_or_default();
            out.push(format!("{key}: {value}{comment}"));
            found = true;
        } else {
            out.push(line.to_string());
        }
    }
    if found {
        let mut joined = out.join("\n");
        if text.ends_with('\n') {
            joined.push('\n');
        }
        Some(joined)
    } else {
        None
    }
}

pub fn check(cfg: &Config, cfg_path: Option<&Path>, env: &dyn EnvSource, now: f64) -> Vec<CheckItem> {
    let mut checks = Vec::new();
    let mut add = |id: &str, level: &'static str, message: String, fix: &str| {
        checks.push(CheckItem {
            id: id.to_string(),
            level,
            message,
            fix: fix.to_string(),
        });
    };

    let data_dir = &cfg.data_dir;
    if !data_dir.is_dir() {
        add(
            "data_dir",
            "fail",
            format!("The data folder {} does not exist.", data_dir.display()),
            "Run `stick doctor --fix` to create it 0700.",
        );
    } else {
        for sub in ["out", "backups"] {
            if !data_dir.join(sub).is_dir() {
                add(
                    &format!("dir:{sub}"),
                    "warn",
                    format!("{} is missing.", data_dir.join(sub).display()),
                    "Run `stick doctor --fix` to create it.",
                );
            }
        }
    }

    // Schema & DB integrity (read-only).
    let db_path = data_dir.join("stick.db");
    if !db_path.exists() {
        add("store", "skip", "No database yet: first start creates it.".to_string(), "");
        add("schema", "skip", "No database yet.".to_string(), "");
        add("audit", "skip", "No database yet.".to_string(), "");
    } else {
        match ops::ro_quick_check(data_dir) {
            Ok(v) if v.eq_ignore_ascii_case("ok") => {
                add("store", "ok", "The database opens and its pages check out.".to_string(), "");
            }
            Ok(v) => {
                add(
                    "store",
                    "fail",
                    format!("The database quick_check reported: {v}"),
                    "Restore the newest backup in data/backups.",
                );
            }
            Err(e) => {
                add(
                    "store",
                    "fail",
                    format!("The database will not open: {e}"),
                    "Check permissions or restore the newest backup.",
                );
            }
        }
        match ops::ro_schema_status(data_dir) {
            Ok((ver, missing)) if missing.is_empty() => {
                add(
                    "schema",
                    "ok",
                    format!(
                        "Schema version {ver} (build expects {}).",
                        migrations::CURRENT
                    ),
                    "",
                );
            }
            Ok((ver, missing)) => {
                add(
                    "schema",
                    "warn",
                    format!(
                        "Schema version {ver} is missing columns: {}.",
                        missing.join(", ")
                    ),
                    "Restart stick so startup adopts missing columns.",
                );
            }
            Err(e) => {
                add("schema", "warn", format!("Could not read schema version: {e}"), "");
            }
        }
        match ops::ro_audit_counts(data_dir) {
            Ok((total, no_actor, no_action)) if no_actor == 0 && no_action == 0 => {
                add(
                    "audit",
                    "ok",
                    format!("{total} audit rows, every one with an actor and action."),
                    "",
                );
            }
            Ok((total, no_actor, no_action)) => {
                add(
                    "audit",
                    "fail",
                    format!("{} of {total} audit rows are missing actor or action.", no_actor + no_action),
                    "Leave the audit table intact and inspect it.",
                );
            }
            Err(e) => {
                add("audit", "fail", format!("Audit table could not be read: {e}"), "");
            }
        }
        add(
            "activity",
            "ok",
            ops::ro_rollup_summary(data_dir, &cfg.timezone, now, 7),
            "",
        );
    }

    // Lock / stale pid.
    let lock = health::lock_state(data_dir);
    let pid = health::read_pid(data_dir);
    match lock.as_str() {
        "held" => add("lock", "ok", "The data folder lock is held by a live process.".to_string(), ""),
        "free" | "missing" if pid.map(|p| !health::pid_alive(p)).unwrap_or(false) => {
            add(
                "lock",
                "warn",
                format!("Stale stick.pid (pid {} is not running).", pid.unwrap()),
                "Run `stick doctor --fix` to remove the stale pid file.",
            );
        }
        "free" => add("lock", "ok", "The data folder is not in use.".to_string(), ""),
        _ => add("lock", "ok", format!("Lock state: {lock}."), ""),
    }

    // Providers, keys, declared context windows.
    if cfg.any_usable(env) {
        add("providers", "ok", "At least one provider is usable.".to_string(), "");
    } else {
        add(
            "providers",
            "fail",
            "No provider is enabled with a usable key.".to_string(),
            "Set an API key env var or enable a keyless provider.",
        );
    }
    let mut missing_win = Vec::new();
    for p in &cfg.providers {
        if !p.enabled {
            continue;
        }
        if !p.has_usable_credential(&cfg.env_overrides, env) {
            add(
                &format!("key:{}", p.name),
                "warn",
                format!("Provider {} is enabled but {} is not set.", p.name, p.api_key_env),
                "Set that env var or disable the provider.",
            );
        }
        if p.context == 0 {
            missing_win.push(p.name.as_str());
        }
    }
    if missing_win.is_empty() {
        add("window", "ok", "Every enabled provider declares its context window.".to_string(), "");
    } else {
        add(
            "window",
            "warn",
            format!("No context window declared for: {}.", missing_win.join(", ")),
            "Set context: <tokens> on those providers.",
        );
    }

    // Heartbeat.
    if cfg.heartbeat_minutes == 0 {
        add(
            "heartbeat",
            "warn",
            "Heartbeat is off, so Stick does not run periodic checklists.".to_string(),
            "Set heartbeat_minutes (e.g. 60) in config.",
        );
    } else {
        add(
            "heartbeat",
            "ok",
            format!("Heartbeat every {} min.", cfg.heartbeat_minutes),
            "",
        );
    }

    // Backups / restore points.
    let bv = backup::verify(data_dir, None, now);
    if bv.snapshot.is_empty() {
        add("backup", "warn", backup::format_line(&bv), "Run the weekly backup job.");
    } else if backup::late(&bv, backup::STALE_DAYS) {
        add("backup", "warn", backup::format_line(&bv), "Check the weekly backup job.");
    } else {
        add("backup", "ok", backup::format_line(&bv), "");
    }

    // File permissions.
    if let Some(m) = file_mode(data_dir) {
        if m & 0o007 != 0 {
            add(
                "perm:data_dir",
                "warn",
                format!("The data folder mode is 0{m:03o}."),
                "Run `stick doctor --fix` to chmod 700.",
            );
        }
    }
    for (names, level) in [(PRIVATE_FILES, "fail"), (PRIVATE_WARN, "warn")] {
        for name in names {
            let p = data_dir.join(name);
            if p.exists() {
                if let Some(m) = file_mode(&p) {
                    if m & 0o077 != 0 {
                        add(
                            &format!("perm:{name}"),
                            level,
                            format!("{name} has mode 0{m:03o} (readable by others)."),
                            "Run `stick doctor --fix` to chmod 600.",
                        );
                    }
                }
            }
        }
    }

    // Disk & DB size.
    if data_dir.is_dir() {
        if let Some(free_mb) = disk_free_mb(data_dir) {
            if free_mb < 200 {
                add(
                    "disk",
                    "warn",
                    format!("Only {free_mb} MB free on disk."),
                    "Free some space or inspect data/out and old backups.",
                );
            }
        }
    }
    if let Ok(meta) = fs::metadata(&db_path) {
        let mb = meta.len() / (1024 * 1024);
        if mb > 500 {
            add(
                "db_size",
                "warn",
                format!("The database is {mb} MB."),
                "Run `stick budget` to review table bounds.",
            );
        }
    }

    // Config checks (timezone + silently-defaulted approval_mode).
    if !cfg.timezone.trim().is_empty() && !tz::is_valid_zone(&cfg.timezone) {
        add(
            "config:timezone",
            "warn",
            format!("timezone {:?} is not a recognized IANA zone.", cfg.timezone),
            "Set timezone to a valid IANA name such as Asia/Kolkata.",
        );
    } else {
        add("config:timezone", "ok", format!("timezone: {}", cfg.timezone), "");
    }
    if let Some(path) = cfg_path {
        if let Some(raw_mode) = raw_approval_mode(path) {
            let low = raw_mode.to_ascii_lowercase();
            if !matches!(low.as_str(), "smart" | "manual" | "off") {
                add(
                    "config:approval_mode",
                    "warn",
                    format!("approval_mode {raw_mode:?} is invalid; loader falls back to smart."),
                    "Run `stick doctor --fix` to write approval_mode: smart.",
                );
            }
        }
    }

    add(
        "safety",
        "skip",
        "Redaction, risk scoring, and shell-gate checks belong to stick-safety.".to_string(),
        "",
    );
    checks
}

/// Apply only safe, non-data-losing repairs (or preview them with `dry_run`).
pub fn repair(cfg: &Config, cfg_path: Option<&Path>, now: f64, dry_run: bool) -> Vec<RepairItem> {
    let mut done = Vec::new();
    let data_dir = &cfg.data_dir;

    if !data_dir.is_dir() {
        if dry_run {
            done.push(RepairItem {
                id: "data_dir".to_string(),
                action: format!("would create {} (0700)", data_dir.display()),
                ok: true,
                error: String::new(),
            });
        } else {
            match fs::create_dir_all(data_dir).and_then(|()| set_mode(data_dir, 0o700)) {
                Ok(()) => done.push(RepairItem {
                    id: "data_dir".to_string(),
                    action: format!("created {} (0700)", data_dir.display()),
                    ok: true,
                    error: String::new(),
                }),
                Err(e) => done.push(RepairItem {
                    id: "data_dir".to_string(),
                    action: String::new(),
                    ok: false,
                    error: e.to_string(),
                }),
            }
        }
    }
    if data_dir.is_dir() || dry_run {
        for sub in ["out", "backups"] {
            let p = data_dir.join(sub);
            if !p.is_dir() {
                if dry_run {
                    done.push(RepairItem {
                        id: format!("dir:{sub}"),
                        action: format!("would create {} (0700)", p.display()),
                        ok: true,
                        error: String::new(),
                    });
                } else if data_dir.is_dir() {
                    match fs::create_dir_all(&p).and_then(|()| set_mode(&p, 0o700)) {
                        Ok(()) => done.push(RepairItem {
                            id: format!("dir:{sub}"),
                            action: format!("created {} (0700)", p.display()),
                            ok: true,
                            error: String::new(),
                        }),
                        Err(e) => done.push(RepairItem {
                            id: format!("dir:{sub}"),
                            action: String::new(),
                            ok: false,
                            error: e.to_string(),
                        }),
                    }
                }
            }
        }
    }
    if data_dir.is_dir() {
        if let Some(m) = file_mode(data_dir) {
            if m & 0o077 != 0 {
                if dry_run {
                    done.push(RepairItem {
                        id: "perm:data_dir".to_string(),
                        action: format!("would chmod 700 {} (was 0{m:03o})", data_dir.display()),
                        ok: true,
                        error: String::new(),
                    });
                } else if let Err(e) = set_mode(data_dir, 0o700) {
                    done.push(RepairItem {
                        id: "perm:data_dir".to_string(),
                        action: String::new(),
                        ok: false,
                        error: e.to_string(),
                    });
                } else {
                    done.push(RepairItem {
                        id: "perm:data_dir".to_string(),
                        action: format!("chmod 700 {} (was 0{m:03o})", data_dir.display()),
                        ok: true,
                        error: String::new(),
                    });
                }
            }
        }
        for name in PRIVATE_FILES.iter().chain(PRIVATE_WARN.iter()) {
            let p = data_dir.join(name);
            if p.exists() {
                if let Some(m) = file_mode(&p) {
                    if m & 0o077 != 0 {
                        if dry_run {
                            done.push(RepairItem {
                                id: format!("perm:{name}"),
                                action: format!("would chmod 600 {} (was 0{m:03o})", p.display()),
                                ok: true,
                                error: String::new(),
                            });
                        } else if let Err(e) = set_mode(&p, 0o600) {
                            done.push(RepairItem {
                                id: format!("perm:{name}"),
                                action: String::new(),
                                ok: false,
                                error: e.to_string(),
                            });
                        } else {
                            done.push(RepairItem {
                                id: format!("perm:{name}"),
                                action: format!("chmod 600 {} (was 0{m:03o})", p.display()),
                                ok: true,
                                error: String::new(),
                            });
                        }
                    }
                }
            }
        }
        // Stale stick.pid.
        if matches!(health::lock_state(data_dir).as_str(), "free" | "missing") {
            if let Some(pid) = health::read_pid(data_dir) {
                if !health::pid_alive(pid) {
                    let pid_path = data_dir.join("stick.pid");
                    if dry_run {
                        done.push(RepairItem {
                            id: "lock".to_string(),
                            action: format!("would remove stale stick.pid (pid {pid} not running)"),
                            ok: true,
                            error: String::new(),
                        });
                    } else if let Err(e) = fs::remove_file(&pid_path) {
                        done.push(RepairItem {
                            id: "lock".to_string(),
                            action: String::new(),
                            ok: false,
                            error: e.to_string(),
                        });
                    } else {
                        done.push(RepairItem {
                            id: "lock".to_string(),
                            action: format!("removed stale stick.pid (pid {pid} not running)"),
                            ok: true,
                            error: String::new(),
                        });
                    }
                }
            }
        }
        // Stale crash temp files older than 24h.
        let cut = now - 86_400.0;
        if let Ok(rd) = fs::read_dir(data_dir) {
            for entry in rd.flatten() {
                let name = entry.file_name().to_string_lossy().to_string();
                if !(name.ends_with(".tmp")
                    || name.ends_with(".setting-tmp")
                    || name.ends_with(".doctor-tmp"))
                {
                    continue;
                }
                let p = entry.path();
                let Ok(meta) = entry.metadata() else { continue };
                if !meta.is_file() {
                    continue;
                }
                let mtime = meta
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                    .map(|d| d.as_secs_f64())
                    .unwrap_or(now);
                if mtime < cut {
                    if dry_run {
                        done.push(RepairItem {
                            id: format!("tmp:{name}"),
                            action: format!("would remove stale {name}"),
                            ok: true,
                            error: String::new(),
                        });
                    } else if fs::remove_file(&p).is_ok() {
                        done.push(RepairItem {
                            id: format!("tmp:{name}"),
                            action: format!("removed stale {name}"),
                            ok: true,
                            error: String::new(),
                        });
                    }
                }
            }
        }
    }

    // Repair invalid approval_mode scalar in config file (preserving comments).
    if let Some(path) = cfg_path {
        if let Some(raw_mode) = raw_approval_mode(path) {
            let low = raw_mode.to_ascii_lowercase();
            if !matches!(low.as_str(), "smart" | "manual" | "off") {
                if dry_run {
                    done.push(RepairItem {
                        id: "config:approval_mode".to_string(),
                        action: format!("would set approval_mode: smart (was {raw_mode:?})"),
                        ok: true,
                        error: String::new(),
                    });
                } else if let Ok(text) = fs::read_to_string(path) {
                    if let Some(updated) = set_top_scalar(&text, "approval_mode", "smart") {
                        let tmp = path.with_extension("doctor-tmp");
                        let res = fs::write(&tmp, updated)
                            .and_then(|()| fs::rename(&tmp, path));
                        match res {
                            Ok(()) => done.push(RepairItem {
                                id: "config:approval_mode".to_string(),
                                action: format!("set approval_mode: smart (was {raw_mode:?})"),
                                ok: true,
                                error: String::new(),
                            }),
                            Err(e) => done.push(RepairItem {
                                id: "config:approval_mode".to_string(),
                                action: String::new(),
                                ok: false,
                                error: e.to_string(),
                            }),
                        }
                    }
                }
            }
        }
    }

    done
}

pub fn to_json(checks: &[CheckItem], repairs: &[RepairItem]) -> Value {
    let fail = checks.iter().filter(|c| c.level == "fail").count();
    let warn = checks.iter().filter(|c| c.level == "warn").count();
    let ok = checks.iter().filter(|c| c.level == "ok").count();
    let skip = checks.iter().filter(|c| c.level == "skip").count();
    json!({
        "ok": fail == 0,
        "summary": {"fail": fail, "warn": warn, "ok": ok, "skip": skip},
        "checks": checks.iter().map(|c| json!({
            "id": c.id,
            "level": c.level,
            "message": c.message,
            "fix": c.fix,
        })).collect::<Vec<_>>(),
        "repaired": repairs.iter().map(|r| json!({
            "id": r.id,
            "action": r.action,
            "ok": r.ok,
            "error": r.error,
        })).collect::<Vec<_>>(),
    })
}

pub fn render(checks: &[CheckItem], repairs: &[RepairItem]) -> String {
    let mut lines = Vec::new();
    for c in checks {
        lines.push(format!("{:4} {}: {}", c.level, c.id, c.message));
        if !c.fix.is_empty() {
            lines.push(format!("     fix: {}", c.fix));
        }
    }
    let fail = checks.iter().filter(|c| c.level == "fail").count();
    let warn = checks.iter().filter(|c| c.level == "warn").count();
    let ok = checks.iter().filter(|c| c.level == "ok").count();
    lines.push(format!("\n{fail} fail, {warn} warn, {ok} ok"));
    if !repairs.is_empty() {
        lines.push("\nrepaired:".to_string());
        for r in repairs {
            if r.ok {
                lines.push(format!("  {}: {}", r.id, r.action));
            } else {
                lines.push(format!("  {}: not repaired: {}", r.id, r.error));
            }
        }
    }
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    use stick_core::env::MapEnv;
    use stick_store::SqliteStore;

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> std::path::PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-doctor-test-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn set_top_scalar_preserves_comments_and_handles_json() {
        let yaml = "approval_mode: bogus # keep comment\ntimezone: UTC\n";
        let out = set_top_scalar(yaml, "approval_mode", "smart").unwrap();
        assert_eq!(out, "approval_mode: smart # keep comment\ntimezone: UTC\n");
        let js = "{\n  \"approval_mode\": \"bad\",\n  \"timezone\": \"UTC\"\n}\n";
        let jout = set_top_scalar(js, "approval_mode", "smart").unwrap();
        assert!(jout.contains("\"approval_mode\": \"smart\""), "{jout}");
    }

    #[test]
    fn check_and_repair_dry_run_vs_fix_and_safety_skipped() {
        let root = temp_dir("repair");
        let data = root.join("data");
        let cfg_path = root.join("config.yaml");
        let yaml = format!(
            "approval_mode: bogus # comment\ntimezone: UTC\nservices:\n  app_api: true\npaths:\n  data: {}\nproviders:\n  - name: p1\n    base_url: http://127.0.0.1/v1\n    api_key_env: K1\n    model: m1\n",
            data.display()
        );
        fs::write(&cfg_path, &yaml).unwrap();
        let env = MapEnv::from_pairs([("K1", "test-key-123456")]);
        let cfg = Config::parse_str(&yaml, false, &env).unwrap();

        let _st = SqliteStore::open(&data).unwrap();
        fs::write(data.join("stick.pid"), "999999\n").unwrap();
        let stale_tmp = data.join("leftover.tmp");
        fs::write(&stale_tmp, b"x").unwrap();
        #[cfg(unix)]
        {
            set_mode(&data, 0o755).unwrap();
            set_mode(&data.join("stick.db"), 0o644).unwrap();
        }

        let now = 1_766_664_000.0;
        let checks = check(&cfg, Some(&cfg_path), &env, now);
        assert!(checks.iter().any(|c| c.id == "safety" && c.level == "skip"));
        assert!(checks.iter().any(|c| c.id == "config:approval_mode" && c.level == "warn"));
        assert!(checks.iter().any(|c| c.id == "lock" && c.level == "warn"));

        // Dry run mutates nothing.
        let dry = repair(&cfg, Some(&cfg_path), now, true);
        assert!(!dry.is_empty());
        assert!(data.join("stick.pid").exists());
        assert!(fs::read_to_string(&cfg_path).unwrap().contains("approval_mode: bogus"));

        // Real repair fixes stale pid, permissions, missing backups dir, and approval_mode.
        let fixed = repair(&cfg, Some(&cfg_path), now, false);
        assert!(fixed.iter().all(|r| r.ok), "{fixed:?}");
        assert!(!data.join("stick.pid").exists());
        assert!(data.join("backups").is_dir());
        let after_cfg = fs::read_to_string(&cfg_path).unwrap();
        assert!(after_cfg.contains("approval_mode: smart # comment"), "{after_cfg}");
        #[cfg(unix)]
        {
            assert_eq!(file_mode(&data), Some(0o700));
            assert_eq!(file_mode(&data.join("stick.db")), Some(0o600));
        }

        // JSON & text rendering succeed without panics.
        let j = to_json(&checks, &fixed);
        assert!(j["summary"]["skip"].as_u64().unwrap() >= 1);
        assert!(render(&checks, &fixed).contains("repaired:"));
        let _ = fs::remove_dir_all(&root);
    }
}
