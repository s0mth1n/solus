//! A command that takes minutes does not hold the turn (Python `bgjob.py`).
//!
//! It runs under the turn's own sandbox rules with its output going to a log.
//! Every job is written to `data/bg_jobs.json` before the process exists, so
//! a restart leaves no job claiming to run when it does not.
//!
//! A job cannot be shown on a card, so anything the turn would ask about is
//! refused here and left to the `shell` tool, which can ask.

use crate::shellrun::{self, RunOptions};
use crate::tools::ShellConfig;
use async_trait::async_trait;
use serde_json::{json, Map, Value};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{SystemTime, UNIX_EPOCH};
use stick_core::{AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::{approvals, deny, egress, protect, redact as safe_redact, risk, secondfactor};

const WALL_TIMEOUT_S: u64 = 6 * 3600;
const OUTPUT_CAP_MB: u64 = 64;
const TAIL_BYTES: u64 = 16 * 1024;
const TAIL_LINES: usize = 12;
const MAX_RUNNING: usize = 4;

static REGISTRY_LOCK: Mutex<()> = Mutex::new(());

fn lock() -> MutexGuard<'static, ()> {
    REGISTRY_LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn registry_path(data_dir: &Path) -> PathBuf {
    data_dir.join("bg_jobs.json")
}

fn read_registry(data_dir: &Path) -> Map<String, Value> {
    let path = registry_path(data_dir);
    let Ok(text) = fs::read_to_string(&path) else {
        return Map::new();
    };
    match serde_json::from_str::<Value>(&text) {
        Ok(Value::Object(rows)) => rows,
        _ => {
            // Kept aside rather than overwritten: it may name running work.
            let _ = fs::rename(&path, path.with_extension("json.unreadable"));
            Map::new()
        }
    }
}

fn write_registry(data_dir: &Path, rows: &Map<String, Value>) -> std::io::Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    let path = registry_path(data_dir);
    let tmp = path.with_extension("json.tmp");
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(&tmp)?;
    file.write_all(Value::Object(rows.clone()).to_string().as_bytes())?;
    fs::rename(tmp, path)
}

fn text_of<'a>(row: &'a Value, key: &str) -> &'a str {
    row.get(key).and_then(Value::as_str).unwrap_or("")
}

fn update(data_dir: &Path, id: &str, fields: &[(&str, Value)]) {
    let _guard = lock();
    let mut rows = read_registry(data_dir);
    if let Some(Value::Object(row)) = rows.get_mut(id) {
        for (k, v) in fields {
            row.insert((*k).to_string(), v.clone());
        }
        let _ = write_registry(data_dir, &rows);
    }
}

fn scope(id: &str) -> String {
    format!("bg:{id}")
}

/// `(id, command)` of every job still running, oldest first.
pub fn running(data_dir: &Path) -> Vec<(String, String)> {
    let _guard = lock();
    let mut out: Vec<(f64, String, String)> = read_registry(data_dir)
        .iter()
        .filter(|(_, row)| text_of(row, "status") == "running")
        .map(|(id, row)| {
            let started = row.get("started").and_then(Value::as_f64).unwrap_or(0.0);
            (started, id.clone(), text_of(row, "command").to_string())
        })
        .collect();
    out.sort_by(|a, b| a.0.total_cmp(&b.0));
    out.into_iter().map(|(_, id, cmd)| (id, cmd)).collect()
}

/// At startup nothing this process started is running yet, so a row that says
/// otherwise did not survive. Returns what was lost.
pub fn reconcile(data_dir: &Path) -> Vec<(String, String)> {
    let lost = running(data_dir);
    for (id, _) in &lost {
        update(data_dir, id, &[("status", json!("lost")), ("ended", json!(now()))]);
    }
    lost
}

/// Mark every running job stopped. The processes are killed by the caller's
/// stop path or here, whichever comes first.
pub fn stop_all(data_dir: &Path) -> Vec<(String, String)> {
    let jobs = running(data_dir);
    for (id, _) in &jobs {
        stop(data_dir, id);
    }
    jobs
}

pub fn stop(data_dir: &Path, id: &str) -> bool {
    let was_running = running(data_dir).iter().any(|(j, _)| j == id);
    if was_running {
        // The row is marked first so the runner does not report it as a failure.
        update(data_dir, id, &[("status", json!("stopped")), ("ended", json!(now()))]);
        shellrun::kill_scope(&scope(id));
    }
    was_running
}

fn tail(path: &str) -> String {
    let Ok(mut file) = File::open(path) else {
        return String::new();
    };
    let len = file.metadata().map(|m| m.len()).unwrap_or(0);
    let _ = file.seek(SeekFrom::Start(len.saturating_sub(TAIL_BYTES)));
    let mut bytes = Vec::new();
    let _ = file.read_to_end(&mut bytes);
    let text = String::from_utf8_lossy(&bytes);
    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    let from = lines.len().saturating_sub(TAIL_LINES);
    safe_redact::redact(&lines[from..].join("\n"))
}

fn state_words(row: &Value) -> String {
    let exit = row.get("exit").and_then(Value::as_i64);
    match text_of(row, "status") {
        "running" => "still running".to_string(),
        "done" => "finished, exit 0".to_string(),
        "failed" => format!("failed, exit {}", exit.unwrap_or(-1)),
        "stopped" => "stopped".to_string(),
        "lost" => "did not survive a restart".to_string(),
        other => other.to_string(),
    }
}

pub fn render(data_dir: &Path, id: &str) -> Option<String> {
    let rows = {
        let _guard = lock();
        read_registry(data_dir)
    };
    let row = rows.get(id)?;
    let mut out = format!("#{id} {}: {}", state_words(row), text_of(row, "command"));
    // How it was confined matters only when something went wrong.
    let note = text_of(row, "note").trim();
    if !note.is_empty() && text_of(row, "status") != "done" {
        out.push_str(&format!("\n{note}"));
    }
    let output = tail(text_of(row, "log"));
    out.push_str(&if output.is_empty() {
        "\n(no output yet)".to_string()
    } else {
        format!("\nlast lines:\n{output}")
    });
    Some(out)
}

pub fn render_list(data_dir: &Path) -> String {
    let rows = {
        let _guard = lock();
        read_registry(data_dir)
    };
    let mut ids: Vec<u64> = rows.keys().filter_map(|k| k.parse().ok()).collect();
    ids.sort_unstable_by(|a, b| b.cmp(a));
    if ids.is_empty() {
        return "No background commands.".to_string();
    }
    ids.iter()
        .take(20)
        .filter_map(|id| rows.get(&id.to_string()).map(|r| (id, r)))
        .map(|(id, r)| format!("#{id} {}: {}", state_words(r), text_of(r, "command")))
        .collect::<Vec<_>>()
        .join("\n")
}

/// Who hears that a job ended.
#[async_trait]
pub trait JobNotice: Send + Sync {
    async fn job_ended(&self, line: String);
}

/// Why this command may not run detached, if it may not.
fn refusal(cmd: &str, cfg: &ShellConfig, store: &dyn Store, ctx: &ToolContext) -> Option<String> {
    if let Some(why) = deny::refuse_command(cmd, cfg.deny_cfg.as_ref()) {
        return Some(why);
    }
    let args = json!({ "command": cmd });
    if let Some(why) = egress::inspect_shell("shell", &args, cfg.deny_cfg.as_ref()) {
        return Some(why);
    }
    let floor = crate::unconfined::refusal(
        cmd,
        cfg.deny_cfg.as_ref(),
        cfg.unconfined_refuse,
        crate::unconfined::will_be_confined(cfg.sandbox),
        cfg.network_unsandboxed.unwrap_or(false),
        true,
        true,
    );
    if !floor.is_empty() {
        return Some(floor);
    }
    let data = ctx.data_dir.to_string_lossy();
    let tier = risk::classify_shell(cmd, &risk::default_high_patterns(), &data);
    if tier == risk::BLOCK {
        return Some("this command could destroy the device or its data and is never run".into());
    }
    let key = approvals::shell_action_key(cmd);
    let allowed_before = !key.is_empty()
        && store.rule_list().unwrap_or_default().iter().any(|(k, _)| k == &key);
    let card = secondfactor::gates(cmd, &data)
        || protect::shell_mentions_protected(cmd)
        || (!allowed_before && risk::needs_ask(tier, &cfg.approval_mode));
    if card {
        return Some(
            "the owner is asked about that command first, and a background job cannot be shown \
             on a card. Run it in the turn with the shell tool. Nothing was started."
                .into(),
        );
    }
    let cwd = ctx.work_dir.to_string_lossy();
    if let Some((_, real, _)) = shellrun::confine_cmd(cmd, &cwd, cfg.sandbox).first() {
        return Some(format!("that command reaches {real}, outside its folder. Nothing was started."));
    }
    if shellrun::wants_network(cmd) {
        return Some(
            "that command needs the network, and a background job cannot be shown on a card. \
             Run it in the turn with the shell tool. Nothing was started."
                .into(),
        );
    }
    None
}

/// Register the row, then start the command on its own thread.
fn start(
    cmd: &str,
    cfg: &ShellConfig,
    ctx: &ToolContext,
    notice: Arc<dyn JobNotice>,
) -> Result<String, String> {
    if running(&ctx.data_dir).len() >= MAX_RUNNING {
        return Err(format!("{MAX_RUNNING} background commands are already running"));
    }
    let logs = ctx.data_dir.join("bg");
    fs::create_dir_all(&logs).map_err(|e| e.to_string())?;
    fs::create_dir_all(&ctx.work_dir).map_err(|e| e.to_string())?;
    let (id, log_path) = {
        let _guard = lock();
        let mut rows = read_registry(&ctx.data_dir);
        let next = rows.keys().filter_map(|k| k.parse::<u64>().ok()).max().unwrap_or(0) + 1;
        let id = next.to_string();
        let log_path = logs.join(format!("{id}.log"));
        rows.insert(
            id.clone(),
            json!({
                "id": id, "command": cmd, "cwd": ctx.work_dir, "log": log_path,
                "task": ctx.task_id, "started": now(), "status": "running",
            }),
        );
        write_registry(&ctx.data_dir, &rows).map_err(|e| e.to_string())?;
        (id, log_path)
    };
    let log = File::create(&log_path).map_err(|e| {
        update(&ctx.data_dir, &id, &[("status", json!("failed"))]);
        e.to_string()
    })?;
    let (cmd, cfg) = (cmd.to_string(), cfg.clone());
    let data_dir = ctx.data_dir.clone();
    let cwd = ctx.work_dir.to_string_lossy().into_owned();
    let job = id.clone();
    let runtime = tokio::runtime::Handle::current();
    // A plain thread: a shutting-down runtime does not wait hours for it.
    std::thread::spawn(move || {
        let data = data_dir.to_string_lossy().into_owned();
        let scope = scope(&job);
        let (rc, note) = shellrun::run(
            &cmd,
            &cwd,
            &log,
            None,
            &RunOptions {
                timeout_s: WALL_TIMEOUT_S,
                mem_mb: cfg.mem_mb,
                fsize_mb: OUTPUT_CAP_MB,
                sandbox: cfg.sandbox,
                net: false,
                network_unsandboxed: cfg.network_unsandboxed,
                data_dir: &data,
                scope: &scope,
                ..RunOptions::default()
            },
        );
        if !running(&data_dir).iter().any(|(j, _)| *j == job) {
            return; // stopped: the owner already heard
        }
        let status = if rc == 0 { "done" } else { "failed" };
        update(
            &data_dir,
            &job,
            &[
                ("status", json!(status)),
                ("exit", json!(rc)),
                ("note", json!(note.trim())),
                ("ended", json!(now())),
            ],
        );
        if let Some(line) = render(&data_dir, &job) {
            runtime.block_on(notice.job_ended(format!("Background command {line}")));
        }
    });
    Ok(format!(
        "started #{id}. It keeps running after this turn, and the owner is told when it ends. \
         command_status with that id shows how it is going; stop_command stops it."
    ))
}

#[derive(Clone, Copy)]
enum Op {
    Start,
    Status,
    Stop,
    List,
}

/// The four background-command tools.
pub struct JobTool {
    op: Op,
    cfg: ShellConfig,
    store: Arc<dyn Store>,
    notice: Arc<dyn JobNotice>,
}

impl JobTool {
    pub fn all(
        cfg: &ShellConfig,
        store: &Arc<dyn Store>,
        notice: &Arc<dyn JobNotice>,
    ) -> Vec<Arc<dyn Tool>> {
        [Op::Start, Op::Status, Op::Stop, Op::List]
            .into_iter()
            .map(|op| {
                Arc::new(JobTool {
                    op,
                    cfg: cfg.clone(),
                    store: Arc::clone(store),
                    notice: Arc::clone(notice),
                }) as Arc<dyn Tool>
            })
            .collect()
    }
}

#[async_trait]
impl Tool for JobTool {
    fn spec(&self) -> ToolSpec {
        let by_id = json!({"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]});
        let (name, description, parameters) = match self.op {
            Op::Start => (
                "start_command",
                "Start a command that takes minutes in the background: it keeps running after this \
                 turn, sandboxed like a command run in the turn, with no network.",
                json!({"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}),
            ),
            Op::Status => (
                "command_status",
                "How a background command is going: running or how it ended, and its last output.",
                by_id,
            ),
            Op::Stop => ("stop_command", "Stop a background command and its children.", by_id),
            Op::List => (
                "list_commands",
                "Background commands: what is running and how the rest ended. Use this instead of \
                 guessing an id.",
                json!({"type": "object", "properties": {}}),
            ),
        };
        ToolSpec {
            name: name.to_string(),
            description: description.to_string(),
            parameters,
        }
    }

    fn access_mode(&self) -> AccessMode {
        match self.op {
            Op::Start | Op::Stop => AccessMode::Write,
            Op::Status | Op::List => AccessMode::ReadOnly,
        }
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let arg = |key: &str| match args.get(key) {
            Some(Value::String(s)) => s.trim().trim_start_matches('#').to_string(),
            Some(Value::Number(n)) => n.to_string(),
            _ => String::new(),
        };
        let missing = |id: &str| ToolError::InvalidArgs(format!("there is no background command #{id}"));
        match self.op {
            Op::Start => {
                let cmd = arg("command");
                if cmd.is_empty() {
                    return Err(ToolError::InvalidArgs("command is required".to_string()));
                }
                if let Some(why) = refusal(&cmd, &self.cfg, self.store.as_ref(), ctx) {
                    return Err(ToolError::Denied(why));
                }
                start(&cmd, &self.cfg, ctx, Arc::clone(&self.notice))
                    .map(ToolOutput::ok)
                    .map_err(ToolError::Failed)
            }
            Op::Status => {
                let id = arg("id");
                render(&ctx.data_dir, &id).map(ToolOutput::ok).ok_or_else(|| missing(&id))
            }
            Op::Stop => {
                let id = arg("id");
                let dir = ctx.data_dir.clone();
                let job = id.clone();
                // Killing waits out a grace period, so it stays off the loop.
                let _ = tokio::task::spawn_blocking(move || stop(&dir, &job)).await;
                render(&ctx.data_dir, &id).map(ToolOutput::ok).ok_or_else(|| missing(&id))
            }
            Op::List => Ok(ToolOutput::ok(render_list(&ctx.data_dir))),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("stick-bg-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn a_job_that_did_not_survive_is_not_called_running() {
        let d = dir("lost");
        let mut rows = Map::new();
        rows.insert("7".into(), json!({"command": "sleep 99", "status": "running", "started": 1.0}));
        write_registry(&d, &rows).unwrap();
        assert_eq!(reconcile(&d), vec![("7".to_string(), "sleep 99".to_string())]);
        assert!(running(&d).is_empty());
        assert!(render(&d, "7").unwrap().contains("did not survive a restart"));
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn an_unreadable_registry_is_kept_aside() {
        let d = dir("bad");
        fs::write(registry_path(&d), "{not json").unwrap();
        assert!(running(&d).is_empty());
        assert!(d.join("bg_jobs.json.unreadable").exists());
        let _ = fs::remove_dir_all(&d);
    }
}
