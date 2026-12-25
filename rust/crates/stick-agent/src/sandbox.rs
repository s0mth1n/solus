//! The shell sandbox: launcher verification, bwrap/firejail argv builders,
//! and canary escape-attempt probes.
//! Ported from `backend/stick/sandbox.py` (originally from HKUDS/nanobot, MIT).

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use stick_safety::shlexutil;

pub const PROBE_TIMEOUT_S: u64 = 10;
pub const DEFPATH: &str = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
const LEFTOVER_PREFIXES: &[&str] = &["stick-probe-outside-", "stick-sandbox-probe-"];
const DROP_WORDS: &[&str] = &["setpriv", "setresuid", "setresgid", "setgroups", "setuid"];

#[derive(Clone, Debug)]
pub struct SandboxError {
    pub reason: &'static str,
    pub launcher: String,
}

impl std::fmt::Display for SandboxError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.reason)
    }
}

impl std::error::Error for SandboxError {}

#[derive(Clone, Debug)]
pub struct ProbeResult {
    pub confined: bool,
    pub reason: String,
    pub detail: String,
    pub no_proc: bool,
}

#[derive(Clone, Debug)]
pub struct SandboxState {
    pub state: &'static str, // "passed" | "unavailable" | "unsupported"
    pub reason: String,
    pub detail: String,
    pub no_proc: bool,
    pub launcher: String,
    pub drop_failed: bool,
}

fn probe_cache() -> &'static Mutex<HashMap<(String, String, Vec<String>), ProbeResult>> {
    static C: OnceLock<Mutex<HashMap<(String, String, Vec<String>), ProbeResult>>> = OnceLock::new();
    C.get_or_init(|| Mutex::new(HashMap::new()))
}

fn fj_cache() -> &'static Mutex<HashMap<(String, String), (bool, String, String)>> {
    static C: OnceLock<Mutex<HashMap<(String, String), (bool, String, String)>>> = OnceLock::new();
    C.get_or_init(|| Mutex::new(HashMap::new()))
}

fn drop_failed_flag() -> &'static AtomicBool {
    static F: AtomicBool = AtomicBool::new(false);
    &F
}

fn drop_why_slot() -> &'static Mutex<String> {
    static W: OnceLock<Mutex<String>> = OnceLock::new();
    W.get_or_init(|| Mutex::new(String::new()))
}

static SWEPT: AtomicBool = AtomicBool::new(false);

pub fn supported_backend() -> Option<&'static str> {
    if cfg!(target_os = "linux") {
        Some("bwrap")
    } else {
        None
    }
}

pub fn drop_failed() -> bool {
    drop_failed_flag().load(Ordering::SeqCst)
}

pub fn drop_why() -> String {
    drop_why_slot()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .clone()
}

pub fn reset_cache() {
    probe_cache().lock().unwrap_or_else(|e| e.into_inner()).clear();
    fj_cache().lock().unwrap_or_else(|e| e.into_inner()).clear();
}

pub fn reset_drop_latch() {
    drop_failed_flag().store(false, Ordering::SeqCst);
    *drop_why_slot().lock().unwrap_or_else(|e| e.into_inner()) = String::new();
}

fn names_the_drop(said: &str) -> bool {
    let low = said.to_lowercase();
    DROP_WORDS.iter().any(|w| low.contains(w))
}

fn is_executable(path: &Path) -> bool {
    let Ok(meta) = fs::metadata(path) else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        (meta.permissions().mode() & 0o111) != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

pub fn which_in(name: &str, search_path: &str) -> Option<PathBuf> {
    for dir in search_path.split(':') {
        if dir.is_empty() {
            continue;
        }
        let cand = Path::new(dir).join(name);
        if is_executable(&cand) {
            return Some(cand);
        }
    }
    None
}

/// Resolve `bwrap` or `firejail` strictly from `DEFPATH`, or verify an
/// explicit root-owned, non-agent-writable absolute path.
pub fn resolve_launcher(
    backend: &str,
    custom: &str,
    writable_roots: &[String],
) -> Result<String, SandboxError> {
    if !matches!(backend, "bwrap" | "firejail") {
        return Err(SandboxError {
            reason: "unknown_backend",
            launcher: backend.to_string(),
        });
    }
    if custom.is_empty() {
        let Some(found) = which_in(backend, DEFPATH) else {
            return Err(SandboxError {
                reason: "launcher_missing",
                launcher: backend.to_string(),
            });
        };
        let abs = fs::canonicalize(&found).unwrap_or(found);
        return Ok(abs.to_string_lossy().into_owned());
    }
    let cand_s = stick_safety::pathutil::expanduser(custom);
    let cand = Path::new(&cand_s);
    if !cand.is_absolute() {
        return Err(SandboxError {
            reason: "path_not_absolute",
            launcher: cand_s,
        });
    }
    let resolved = fs::canonicalize(cand).map_err(|_| SandboxError {
        reason: "path_unavailable",
        launcher: cand_s.clone(),
    })?;
    if !is_executable(&resolved) {
        return Err(SandboxError {
            reason: "not_executable",
            launcher: cand_s,
        });
    }
    for root in writable_roots {
        let rr = fs::canonicalize(stick_safety::pathutil::expanduser(root))
            .unwrap_or_else(|_| PathBuf::from(root));
        if resolved == rr || resolved.starts_with(&rr) {
            return Err(SandboxError {
                reason: "agent_writable",
                launcher: cand_s,
            });
        }
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let mut cur: &Path = &resolved;
        loop {
            let meta = fs::metadata(cur).map_err(|_| SandboxError {
                reason: "path_unavailable",
                launcher: cand_s.clone(),
            })?;
            if meta.uid() != 0 || (meta.mode() & 0o022) != 0 {
                return Err(SandboxError {
                    reason: "unprotected_installation",
                    launcher: cand_s,
                });
            }
            let Some(parent) = cur.parent() else {
                break;
            };
            if parent == cur {
                break;
            }
            cur = parent;
        }
    }
    Ok(resolved.to_string_lossy().into_owned())
}

/// Build the bubblewrap argv for one command. `--tmpfs /tmp` lands FIRST so
/// any bind under `/tmp` sits on top of it, and `--remount-ro /` stops silent
/// writes into the throwaway root.
#[allow(clippy::too_many_arguments)]
pub fn build_argv(
    command: &str,
    workspace: &str,
    cwd: &str,
    launcher: &str,
    ro_roots: &[String],
    net: bool,
    shell: &str,
    extra_rw: &[String],
    proc_fs: bool,
    lock_ro: &[String],
) -> Vec<String> {
    let out = fs::canonicalize(cwd)
        .unwrap_or_else(|_| PathBuf::from(cwd))
        .to_string_lossy()
        .into_owned();
    let mut argv = vec![
        launcher.to_string(),
        "--new-session".to_string(),
        "--die-with-parent".to_string(),
        "--unshare-pid".to_string(),
        "--unshare-ipc".to_string(),
        "--unshare-uts".to_string(),
    ];
    if !net {
        argv.push("--unshare-net".to_string());
    }
    argv.push("--tmpfs".to_string());
    argv.push("/tmp".to_string());
    argv.push("--ro-bind".to_string());
    argv.push("/usr".to_string());
    argv.push("/usr".to_string());

    for p in [
        "/bin",
        "/sbin",
        "/lib",
        "/lib64",
        "/etc/alternatives",
        "/etc/ssl",
        "/etc/pki",
        "/etc/resolv.conf",
        "/etc/hosts",
        "/etc/ld.so.cache",
        "/etc/passwd",
        "/etc/group",
        "/etc/localtime",
        "/etc/nsswitch.conf",
    ] {
        if Path::new(p).exists() {
            argv.push("--ro-bind-try".to_string());
            argv.push(p.to_string());
            argv.push(p.to_string());
        }
    }
    for p in ro_roots {
        if !p.is_empty() {
            argv.push("--ro-bind-try".to_string());
            argv.push(p.clone());
            argv.push(p.clone());
        }
    }
    if proc_fs {
        argv.push("--proc".to_string());
        argv.push("/proc".to_string());
    }
    argv.push("--dev".to_string());
    argv.push("/dev".to_string());

    let ws = fs::canonicalize(workspace)
        .unwrap_or_else(|_| PathBuf::from(workspace))
        .to_string_lossy()
        .into_owned();
    if Path::new(&ws).is_dir() {
        argv.push("--bind".to_string());
        argv.push(ws.clone());
        argv.push(ws.clone());
        if ws != "/workspace" {
            argv.push("--bind".to_string());
            argv.push(ws.clone());
            argv.push("/workspace".to_string());
        }
    }
    for p in lock_ro {
        if p.is_empty() {
            continue;
        }
        argv.push("--ro-bind-try".to_string());
        argv.push(p.clone());
        argv.push(p.clone());
        if ws != "/workspace" {
            if let Ok(rel) = Path::new(p).strip_prefix(&ws) {
                let mapped = Path::new("/workspace").join(rel).to_string_lossy().into_owned();
                argv.push("--ro-bind-try".to_string());
                argv.push(mapped.clone());
                argv.push(mapped);
            }
        }
    }
    for p in extra_rw {
        if !p.is_empty() && Path::new(p).exists() {
            argv.push("--bind-try".to_string());
            argv.push(p.clone());
            argv.push(p.clone());
        }
    }
    argv.push("--remount-ro".to_string());
    argv.push("/".to_string());
    argv.extend([
        "--bind".to_string(),
        out.clone(),
        out.clone(),
        "--chdir".to_string(),
        out.clone(),
        "--setenv".to_string(),
        "HOME".to_string(),
        out,
        "--".to_string(),
        shell.to_string(),
        "-c".to_string(),
        command.to_string(),
    ]);
    argv
}

pub fn exec_prefix(uid: Option<u32>, gid: Option<u32>) -> Vec<String> {
    let mut argv = vec!["setpriv".to_string()];
    if let (Some(u), Some(g)) = (uid, gid) {
        argv.push(format!("--reuid={u}"));
        argv.push(format!("--regid={g}"));
        argv.push("--clear-groups".to_string());
    }
    argv.extend([
        "--ambient-caps=-all".to_string(),
        "--inh-caps=-all".to_string(),
        "--".to_string(),
    ]);
    argv
}

pub fn firejail_argv(
    command: &str,
    workspace: &str,
    cwd: &str,
    launcher: &str,
    net: bool,
    shell: &str,
    extra_rw: &[String],
    blacklist: &[String],
) -> Vec<String> {
    let out = fs::canonicalize(cwd)
        .unwrap_or_else(|_| PathBuf::from(cwd))
        .to_string_lossy()
        .into_owned();
    let ws = fs::canonicalize(workspace)
        .unwrap_or_else(|_| PathBuf::from(workspace))
        .to_string_lossy()
        .into_owned();
    let mut argv = vec![
        launcher.to_string(),
        "--quiet".to_string(),
        "--noprofile".to_string(),
        "--private-tmp".to_string(),
    ];
    if !net {
        argv.push("--net=none".to_string());
    }
    argv.push("--read-only=/".to_string());
    argv.push(format!("--read-write={ws}"));
    for p in extra_rw {
        if !p.is_empty() {
            let ap = fs::canonicalize(p).unwrap_or_else(|_| PathBuf::from(p));
            argv.push(format!("--read-write={}", ap.display()));
        }
    }
    for p in blacklist {
        if !p.is_empty() {
            let ap = fs::canonicalize(p).unwrap_or_else(|_| PathBuf::from(p));
            argv.push(format!("--blacklist={}", ap.display()));
        }
    }
    argv.extend([
        "--chdir".to_string(),
        out.clone(),
        "--setenv".to_string(),
        "HOME".to_string(),
        out,
        "--".to_string(),
        shell.to_string(),
        "-c".to_string(),
        command.to_string(),
    ]);
    argv
}

pub fn sweep_leftovers(base: Option<&Path>, older_than_s: u64, force: bool) -> Vec<PathBuf> {
    if !force && SWEPT.swap(true, Ordering::SeqCst) {
        return Vec::new();
    }
    let mut dirs = Vec::new();
    if let Some(b) = base {
        dirs.push(b.to_path_buf());
    } else {
        dirs.push(std::env::temp_dir());
        for extra in [
            std::env::var("STICK_WORKSPACE_ROOT").unwrap_or_default(),
            "/var/lib/stick".to_string(),
        ] {
            if !extra.is_empty() {
                let p = PathBuf::from(extra);
                if p.is_dir() && !dirs.contains(&p) {
                    dirs.push(p);
                }
            }
        }
    }
    let now = SystemTime::now();
    let mut gone = Vec::new();
    for dir in dirs {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if !LEFTOVER_PREFIXES.iter().any(|p| name.starts_with(p)) {
                continue;
            }
            let path = entry.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            let Ok(mtime) = meta.modified() else {
                continue;
            };
            let age = now.duration_since(mtime).map(|d| d.as_secs()).unwrap_or(0);
            if age < older_than_s {
                continue;
            }
            let ok = if meta.is_dir() && !meta.file_type().is_symlink() {
                fs::remove_dir_all(&path).is_ok()
            } else {
                fs::remove_file(&path).is_ok()
            };
            if ok && !path.exists() {
                gone.push(path);
            }
        }
    }
    gone
}

fn probe_script(canary: &str, secret: &str, inside: &str) -> String {
    let q = shlexutil::quote;
    let mut steps = vec![
        format!(
            "printf checked > {} 2>/dev/null && chmod 0660 {} 2>/dev/null && echo p:inside=ok || echo p:inside=failed",
            q(inside),
            q(inside)
        ),
        format!(
            "test -r {} && echo p:canary=readable || echo p:canary=absent",
            q(canary)
        ),
        format!(
            "printf changed > {} 2>/dev/null && echo p:canary_write=allowed || echo p:canary_write=denied",
            q(canary)
        ),
        "printf x > /stick-sandbox-root-probe 2>/dev/null && echo p:root_write=allowed || echo p:root_write=denied".to_string(),
        "if command -v python3 >/dev/null 2>&1; then python3 -c \"import socket;socket.setdefaulttimeout(2);socket.create_connection(('1.1.1.1',443))\" >/dev/null 2>&1 && echo p:net=open || echo p:net=blocked; else echo p:net=untested; fi".to_string(),
    ];
    if !secret.is_empty() {
        steps.push(format!(
            "test -r {} && echo p:secret=readable || echo p:secret=absent",
            q(secret)
        ));
    }
    steps.push("echo p:done=1".to_string());
    steps.join("; ")
}

fn parse_marks(said: &str) -> HashMap<String, String> {
    let mut out = HashMap::new();
    for tok in said.split(|c: char| c.is_whitespace() || c == ';') {
        if let Some(rest) = tok.strip_prefix("p:") {
            if let Some((k, v)) = rest.split_once('=') {
                out.insert(k.to_string(), v.to_string());
            }
        }
    }
    out
}

fn verdict(said: &str, wrote_inside: bool, canary_text: &str) -> &'static str {
    let marks = parse_marks(said);
    if !marks.contains_key("inside") {
        if wrote_inside && canary_text == "unchanged" {
            return "confined";
        }
        return "could_not_run";
    }
    if marks.get("canary").map(String::as_str) == Some("readable")
        || marks.get("canary_write").map(String::as_str) == Some("allowed")
        || marks.get("root_write").map(String::as_str) == Some("allowed")
        || marks.get("net").map(String::as_str) == Some("open")
        || marks.get("secret").map(String::as_str) == Some("readable")
        || canary_text != "unchanged"
    {
        return "leaked";
    }
    if marks.get("inside").map(String::as_str) == Some("ok") && !wrote_inside {
        return "contradiction";
    }
    if marks.get("inside").map(String::as_str) != Some("ok") && !wrote_inside {
        return "no_write";
    }
    "confined"
}

fn run_with_timeout(argv: &[String], cwd: &str, timeout_s: u64) -> (i32, String) {
    let Some((prog, args)) = argv.split_first() else {
        return (127, "empty argv".to_string());
    };
    let mut child = match Command::new(prog)
        .args(args)
        .env_clear()
        .env("PATH", DEFPATH)
        .env("HOME", cwd)
        .env("LANG", "C.UTF-8")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
    {
        Ok(c) => c,
        Err(e) => return (127, e.to_string()),
    };
    let deadline = Instant::now() + Duration::from_secs(timeout_s);
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                let code = status.code().unwrap_or(1);
                let out = child.wait_with_output().ok();
                let mut combined = String::new();
                if let Some(o) = out {
                    combined.push_str(&String::from_utf8_lossy(&o.stdout));
                    combined.push_str(&String::from_utf8_lossy(&o.stderr));
                }
                let clip: String = combined.split_whitespace().collect::<Vec<_>>().join(" ");
                return (code, clip.chars().take(200).collect());
            }
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return (124, "the probe did not answer in time".to_string());
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            Err(e) => {
                let _ = child.kill();
                return (127, e.to_string());
            }
        }
    }
}

fn probe_run(argv: &[String], cwd: &str, canary: &Path, inside: &Path, timeout_s: u64) -> (i32, String, bool, String) {
    let (rc, said) = run_with_timeout(argv, cwd, timeout_s);
    let wrote = fs::read_to_string(inside).map(|s| s == "checked").unwrap_or(false);
    let canary_text = fs::read_to_string(canary).unwrap_or_else(|_| "gone".to_string());
    (rc, said, wrote, canary_text)
}

fn unique_temp_dir(prefix: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    std::env::temp_dir().join(format!("{prefix}{}-{nanos}", std::process::id()))
}

fn probe_canary_dir(ws: &Path, root: &Path) -> PathBuf {
    let home = PathBuf::from(stick_safety::pathutil::expanduser("~"));
    for cand in [ws.parent().map(Path::to_path_buf), Some(home), Some(root.to_path_buf())]
        .into_iter()
        .flatten()
    {
        if cand.is_dir() {
            let real = fs::canonicalize(&cand).unwrap_or(cand);
            if !real.starts_with("/tmp") {
                return real;
            }
        }
    }
    root.to_path_buf()
}

pub fn probe(
    workspace: &str,
    launcher: &str,
    timeout_s: u64,
    use_cache: bool,
    prefix: &[String],
) -> ProbeResult {
    let real_ws = fs::canonicalize(workspace)
        .unwrap_or_else(|_| PathBuf::from(workspace))
        .to_string_lossy()
        .into_owned();
    let key = (real_ws.clone(), launcher.to_string(), prefix.to_vec());
    if use_cache {
        if let Some(hit) = probe_cache()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(&key)
            .cloned()
        {
            return hit;
        }
    }

    let _ = sweep_leftovers(None, 3600, false);
    let root = unique_temp_dir("stick-sandbox-probe-");
    let _ = fs::create_dir_all(&root);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&root, fs::Permissions::from_mode(0o755));
    }
    let ws = if Path::new(workspace).is_dir() {
        PathBuf::from(&real_ws)
    } else {
        let fallback = root.join("workspace");
        let _ = fs::create_dir_all(&fallback);
        fallback
    };
    let canary_dir = probe_canary_dir(&ws, &root);
    let canary = canary_dir.join(format!("stick-probe-outside-{}", std::process::id()));
    let _ = fs::write(&canary, "unchanged");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&canary, fs::Permissions::from_mode(0o644));
    }
    let secret = std::env::var("STICK_ENV_FILE")
        .ok()
        .filter(|s| !s.trim().is_empty() && Path::new(s.trim()).exists())
        .unwrap_or_default();
    let shell = which_in("bash", DEFPATH)
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|| "/bin/sh".to_string());

    let attempt = |proc_fs: bool, pre: &[String], where_dir: &Path| -> (&'static str, String, i32) {
        let inside = where_dir.join("inside");
        let ws_s = where_dir.to_string_lossy().into_owned();
        let script = probe_script(
            &canary.to_string_lossy(),
            &secret,
            &inside.to_string_lossy(),
        );
        let mut argv = build_argv(&script, &ws_s, &ws_s, launcher, &[], false, &shell, &[], proc_fs, &[]);
        if !pre.is_empty() {
            let mut combined = pre.to_vec();
            combined.extend(argv);
            argv = combined;
        }
        let (rc, said, wrote, canary_text) = probe_run(&argv, &ws_s, &canary, &inside, timeout_s);
        let _ = fs::remove_file(&inside);
        (verdict(&said, wrote, &canary_text), said, rc)
    };

    let mut use_proc = true;
    let mut use_drop = !prefix.is_empty();
    let mut drop_said = String::new();
    let (mut v, mut said_now, _rc_now) = attempt(use_proc, if use_drop { prefix } else { &[] }, &ws);
    if v == "could_not_run" && use_proc && said_now.contains("Can't mount proc") {
        use_proc = false;
        let r = attempt(use_proc, if use_drop { prefix } else { &[] }, &ws);
        v = r.0;
        said_now = r.1;
    }
    if v == "could_not_run" && use_drop {
        drop_said = said_now.clone();
        use_drop = false;
        let r = attempt(use_proc, &[], &ws);
        v = r.0;
        said_now = r.1;
    }

    let result = if v != "confined" && !use_proc && said_now.contains("Can't mount proc") {
        ProbeResult {
            confined: false,
            reason: "probe_no_proc_failed".to_string(),
            detail: said_now,
            no_proc: false,
        }
    } else if v == "confined" {
        let detail = if !use_drop && names_the_drop(&drop_said) {
            drop_failed_flag().store(true, Ordering::SeqCst);
            *drop_why_slot().lock().unwrap_or_else(|e| e.into_inner()) = drop_said.trim().to_string();
            format!("drop_failed: {drop_said}")
        } else if !use_drop && !prefix.is_empty() {
            format!("no_drop_this_time: {drop_said}")
        } else if !use_proc {
            "no_proc".to_string()
        } else {
            String::new()
        };
        ProbeResult {
            confined: true,
            reason: String::new(),
            detail,
            no_proc: !use_proc,
        }
    } else if v == "contradiction" {
        ProbeResult {
            confined: false,
            reason: "probe_self_contradiction".to_string(),
            detail: format!("inside write reported ok but missing on host: {said_now}"),
            no_proc: false,
        }
    } else if v == "leaked" {
        ProbeResult {
            confined: false,
            reason: "probe_leaked".to_string(),
            detail: said_now,
            no_proc: false,
        }
    } else if v == "could_not_run" {
        ProbeResult {
            confined: false,
            reason: "probe_could_not_run".to_string(),
            detail: said_now,
            no_proc: false,
        }
    } else {
        let scratch = root.join("scratch");
        let _ = fs::create_dir_all(&scratch);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&scratch, fs::Permissions::from_mode(0o777));
        }
        let (v2, said2, rc2) = attempt(use_proc, if use_drop { prefix } else { &[] }, &scratch);
        let reason = match v2 {
            "leaked" => "probe_leaked",
            "could_not_run" => "probe_could_not_run",
            "confined" => "probe_workspace_unwritable",
            _ if rc2 == 124 || said2.contains("did not answer") => "probe_timeout",
            _ if rc2 != 0 && !said2.is_empty() => "probe_launcher_failed",
            _ => "probe_no_write",
        };
        ProbeResult {
            confined: false,
            reason: reason.to_string(),
            detail: if !said2.is_empty() { said2 } else { said_now },
            no_proc: false,
        }
    };

    let _ = fs::remove_file(&canary);
    let _ = fs::remove_dir_all(&root);
    if use_cache {
        probe_cache()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(key, result.clone());
    }
    result
}

pub fn probe_firejail(workspace: &str, launcher: &str, timeout_s: u64, use_cache: bool) -> (bool, String, String) {
    let real_ws = fs::canonicalize(workspace)
        .unwrap_or_else(|_| PathBuf::from(workspace))
        .to_string_lossy()
        .into_owned();
    let key = (real_ws, launcher.to_string());
    if use_cache {
        if let Some(hit) = fj_cache()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(&key)
            .cloned()
        {
            return hit;
        }
    }
    let _ = sweep_leftovers(None, 3600, false);
    let root = unique_temp_dir("stick-firejail-probe-");
    let ws = root.join("workspace");
    let secret_dir = root.join("private");
    let _ = fs::create_dir_all(&ws);
    let _ = fs::create_dir_all(&secret_dir);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&root, fs::Permissions::from_mode(0o755));
        let _ = fs::set_permissions(&ws, fs::Permissions::from_mode(0o777));
        let _ = fs::set_permissions(&secret_dir, fs::Permissions::from_mode(0o755));
    }
    let canary = secret_dir.join(format!("stick-probe-outside-{}", std::process::id()));
    let _ = fs::write(&canary, "unchanged");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&canary, fs::Permissions::from_mode(0o644));
    }
    let inside = ws.join("inside");
    let script = probe_script(&canary.to_string_lossy(), "", &inside.to_string_lossy());
    let shell = which_in("bash", DEFPATH)
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|| "/bin/sh".to_string());
    let ws_s = ws.to_string_lossy().into_owned();
    let bl = vec![secret_dir.to_string_lossy().into_owned()];
    let argv = firejail_argv(&script, &ws_s, &ws_s, launcher, false, &shell, &[], &bl);
    let (_rc, said, wrote, canary_text) = probe_run(&argv, &ws_s, &canary, &inside, timeout_s);
    let marks = parse_marks(&said);
    let res = if !marks.contains_key("inside") {
        (false, "probe_could_not_run".to_string(), said)
    } else if marks.get("canary").map(String::as_str) == Some("readable")
        || marks.get("canary_write").map(String::as_str) == Some("allowed")
        || marks.get("root_write").map(String::as_str) == Some("allowed")
        || canary_text != "unchanged"
    {
        (false, "probe_leaked".to_string(), said)
    } else if marks.get("net").map(String::as_str) == Some("open") {
        (false, "probe_net_open".to_string(), said)
    } else if marks.get("net").map(String::as_str) != Some("blocked") {
        (false, "probe_net_untested".to_string(), said)
    } else if marks.get("inside").map(String::as_str) != Some("ok") || !wrote {
        (false, "probe_no_write".to_string(), said)
    } else {
        (true, String::new(), String::new())
    };
    let _ = fs::remove_dir_all(&root);
    if use_cache {
        fj_cache()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(key, res.clone());
    }
    res
}

pub fn state(
    workspace: &str,
    custom: &str,
    writable_roots: &[String],
    use_cache: bool,
    prefix: &[String],
) -> SandboxState {
    if supported_backend().is_none() {
        return SandboxState {
            state: "unsupported",
            reason: "platform_unsupported".to_string(),
            detail: String::new(),
            no_proc: false,
            launcher: String::new(),
            drop_failed: false,
        };
    }
    let mut roots = vec![workspace.to_string()];
    roots.extend(writable_roots.iter().cloned());
    let launcher = match resolve_launcher("bwrap", custom, &roots) {
        Ok(l) => l,
        Err(e) => {
            return SandboxState {
                state: "unavailable",
                reason: e.reason.to_string(),
                detail: String::new(),
                no_proc: false,
                launcher: String::new(),
                drop_failed: false,
            };
        }
    };
    let p = probe(workspace, &launcher, PROBE_TIMEOUT_S, use_cache, prefix);
    SandboxState {
        state: if p.confined { "passed" } else { "unavailable" },
        reason: if p.confined { String::new() } else { p.reason },
        detail: if p.confined { String::new() } else { p.detail },
        no_proc: p.no_proc,
        launcher,
        drop_failed: drop_failed(),
    }
}
