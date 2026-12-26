//! Shell execution with scrubbed env, bubblewrap/landlock/firejail ladder,
//! `/proc` tree stop/timeout kills, absolute-path rerouting, and async-signal-safe
//! `pre_exec` limits. Ported from `backend/stick/shellrun.py`.

#[allow(unsafe_code)]
mod sys_exec {
    #[cfg(unix)]
    pub const SIGTERM: i32 = 15;
    #[cfg(unix)]
    pub const SIGKILL: i32 = 9;
    #[cfg(target_os = "linux")]
    pub const PR_SET_PDEATHSIG: i32 = 1;
    #[cfg(target_os = "linux")]
    pub const RLIMIT_CPU: i32 = 0;
    #[cfg(target_os = "linux")]
    pub const RLIMIT_FSIZE: i32 = 1;
    #[cfg(target_os = "linux")]
    pub const RLIMIT_NPROC: i32 = 6;
    #[cfg(target_os = "linux")]
    pub const RLIMIT_NOFILE: i32 = 7;
    #[cfg(target_os = "linux")]
    pub const RLIMIT_AS: i32 = 9;

    #[cfg(target_os = "linux")]
    #[repr(C)]
    pub struct RLimit {
        pub rlim_cur: u64,
        pub rlim_max: u64,
    }

    #[cfg(unix)]
    extern "C" {
        pub fn umask(mask: u32) -> u32;
        pub fn setsid() -> i32;
        pub fn kill(pid: i32, sig: i32) -> i32;
        pub fn getpgrp() -> i32;
        pub fn getppid() -> i32;
        pub fn geteuid() -> u32;
        pub fn getuid() -> u32;
        pub fn write(fd: i32, buf: *const std::ffi::c_void, count: usize) -> isize;
        pub fn _exit(status: i32) -> !;
    }

    #[cfg(target_os = "linux")]
    extern "C" {
        pub fn prctl(option: i32, arg2: usize, arg3: usize, arg4: usize, arg5: usize) -> i32;
        pub fn getrlimit(resource: i32, rlim: *mut RLimit) -> i32;
        pub fn setrlimit(resource: i32, rlim: *const RLimit) -> i32;
    }
}

use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use regex::Regex;
use stick_safety::{mcpshape, shlexutil};

use crate::confinement;
use crate::landlock::{self, PreparedWall, Rule};
use crate::sandbox::{self, SandboxState};

pub const ENV_ALLOW: &[&str] = &[
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "TMPDIR",
    "USER",
    "LOGNAME",
    "SHELL",
    "PYTHONIOENCODING",
    "VIRTUAL_ENV",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "STICK_WORKSPACE_ROOT",
    "STICK_TEST_PROCESS_TAG",
];

const NET_VERBS: &[&str] = &[
    "curl", "wget", "git", "pip", "pip3", "npm", "npx", "yarn", "pnpm",
    "ssh", "scp", "rsync", "apt", "apt-get", "ping", "nslookup", "dig",
    "uv", "cargo", "go", "gh",
];
const NET_GIT: &[&str] = &["push", "pull", "fetch", "clone", "ls-remote", "submodule"];
const SHELL_KEYWORDS: &[&str] = &[
    "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!",
];
const PRINT_ONLY: &[&str] = &["--version", "-V", "--help", "-h", "-v", "help", "version"];
const GIT_ARG_OPTS: &[&str] = &[
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--shallow-file",
    "--super-prefix",
];
const MAX_CARRIER_DEPTH: usize = 3;

const SEEN_ROOTS: &[&str] = &["/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/proc", "/dev"];
const SAFE_READ_REROUTE: &[&str] = &[
    "/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/proc", "/dev", "/sys", "/tmp",
];
const WRITE_VERBS: &[&str] = &[
    "rm", "rmdir", "unlink", "shred", "mv", "cp", "tee", "touch", "mkdir",
    "ln", "chmod", "chown", "truncate", "dd", "install",
];

pub const WORKSPACE_MOUNT: &str = "/workspace";
pub const WORKSPACE_DEFAULT_HOST: &str = "/var/lib/stick-work";

static STOP_GEN: AtomicU64 = AtomicU64::new(0);

#[derive(Default)]
struct LiveRegistry {
    live: HashMap<u32, String>, // pid -> scope
    scope_gen: HashMap<String, u64>,
    stopped_scopes: HashSet<String>,
    last_unstopped: Vec<u32>,
}

fn registry() -> &'static Mutex<LiveRegistry> {
    static R: OnceLock<Mutex<LiveRegistry>> = OnceLock::new();
    R.get_or_init(|| Mutex::new(LiveRegistry::default()))
}

fn state_cache() -> &'static Mutex<HashMap<(String, String), SandboxState>> {
    static C: OnceLock<Mutex<HashMap<(String, String), SandboxState>>> = OnceLock::new();
    C.get_or_init(|| Mutex::new(HashMap::new()))
}

pub fn reset_state_cache() {
    state_cache().lock().unwrap_or_else(|e| e.into_inner()).clear();
}

pub fn revive_scope(scope: &str) {
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .stopped_scopes
        .remove(scope);
}

pub fn scope_stopped(scope: &str) -> bool {
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .stopped_scopes
        .contains(scope)
}

pub fn running() -> Vec<u32> {
    let mut pids: Vec<u32> = registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .live
        .keys()
        .copied()
        .collect();
    pids.sort();
    pids
}

pub fn last_unstopped() -> Vec<u32> {
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .last_unstopped
        .clone()
}

pub fn scrub_env(extra: &[&str]) -> HashMap<String, String> {
    let mut keep: HashSet<&str> = ENV_ALLOW.iter().copied().collect();
    for k in extra {
        if !k.is_empty() {
            keep.insert(*k);
        }
    }
    std::env::vars()
        .filter(|(k, _)| keep.contains(k.as_str()))
        .collect()
}

fn split_segments(cmd: &str) -> Vec<String> {
    let chars: Vec<char> = cmd.chars().collect();
    let mut out = Vec::new();
    let mut buf = String::new();
    let mut quote = '\0';
    let mut ansi = false;
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        if quote == '\'' && !ansi {
            buf.push(ch);
            if ch == '\'' {
                quote = '\0';
            }
            i += 1;
            continue;
        }
        if quote == '"' || ansi {
            if ch == '\\' && i + 1 < chars.len() {
                buf.push(ch);
                buf.push(chars[i + 1]);
                i += 2;
                continue;
            }
            buf.push(ch);
            let close = if ansi { '\'' } else { '"' };
            if ch == close {
                quote = '\0';
                ansi = false;
            }
            i += 1;
            continue;
        }
        if ch == '\\' && i + 1 < chars.len() {
            buf.push(ch);
            buf.push(chars[i + 1]);
            i += 2;
            continue;
        }
        if ch == '$' && i + 1 < chars.len() && chars[i + 1] == '\'' {
            ansi = true;
            quote = '\'';
            buf.push_str("$'");
            i += 2;
            continue;
        }
        if ch == '\'' || ch == '"' {
            quote = ch;
            buf.push(ch);
            i += 1;
            continue;
        }
        if matches!(ch, ';' | '&' | '|' | '\n') {
            let trimmed = buf.trim().to_string();
            if !trimmed.is_empty() {
                out.push(trimmed);
            }
            buf.clear();
            i += 1;
            continue;
        }
        buf.push(ch);
        i += 1;
    }
    let trimmed = buf.trim().to_string();
    if !trimmed.is_empty() {
        out.push(trimmed);
    }
    out
}

fn git_subcommand(args: &[String]) -> &str {
    let mut i = 0usize;
    while i < args.len() {
        let tok = args[i].as_str();
        if GIT_ARG_OPTS.contains(&tok) {
            i += 2;
            continue;
        }
        if tok.starts_with('-') {
            i += 1;
            continue;
        }
        return tok;
    }
    ""
}

fn prints_and_exits(args: &[String]) -> bool {
    args.is_empty() || args.iter().all(|a| PRINT_ONLY.contains(&a.as_str()))
}

pub fn wants_network(cmd: &str) -> bool {
    wants_network_depth(cmd, 0)
}

fn wants_network_depth(cmd: &str, depth: usize) -> bool {
    static IFS_RE: OnceLock<Regex> = OnceLock::new();
    static ENV_ASSIGN: OnceLock<Regex> = OnceLock::new();
    static REDIR_TOK: OnceLock<Regex> = OnceLock::new();

    let expanded = IFS_RE
        .get_or_init(|| Regex::new(r"\$\{IFS\}|\$IFS").unwrap())
        .replace_all(cmd, " ");
    let env_re = ENV_ASSIGN.get_or_init(|| Regex::new(r"^[A-Za-z_][A-Za-z0-9_]*=").unwrap());
    let redir_re = REDIR_TOK
        .get_or_init(|| Regex::new(r"^(?:\d+|&)?(?:>>|>&|>\||<>|<&|<<<|>|<)(\S*)$").unwrap());

    for seg in split_segments(&expanded) {
        let mut toks = shlexutil::split(&seg)
            .unwrap_or_else(|_| seg.split_whitespace().map(str::to_string).collect());
        while !toks.is_empty() && env_re.is_match(&toks[0]) {
            toks.remove(0);
        }
        while !toks.is_empty() {
            let Some(caps) = redir_re.captures(&toks[0]) else {
                break;
            };
            let attached = caps.get(1).map(|m| m.as_str()).unwrap_or("");
            if attached.is_empty() {
                toks.remove(0);
                if !toks.is_empty() {
                    toks.remove(0);
                }
            } else {
                toks.remove(0);
            }
        }
        while !toks.is_empty() {
            let head = toks[0].clone();
            if SHELL_KEYWORDS.contains(&head.as_str()) {
                toks.remove(0);
                continue;
            }
            let stripped = if let Some(s) = head.strip_prefix("$(") {
                s.to_string()
            } else if head.starts_with(['(', '{', '`']) {
                head.trim_start_matches(['(', '{', '`']).to_string()
            } else {
                break;
            };
            toks.remove(0);
            if !stripped.is_empty() {
                toks.insert(0, stripped);
            }
        }
        if toks.is_empty() {
            continue;
        }
        let idx = mcpshape::command_after_wrappers(&mut toks);
        if idx >= toks.len() {
            continue;
        }
        let verb = stick_safety::pathutil::basename(&toks[idx]).to_lowercase();
        let rest = &toks[idx + 1..];
        if verb == "git" {
            let sub = git_subcommand(rest);
            if !sub.is_empty() && !PRINT_ONLY.contains(&sub) && NET_GIT.contains(&sub) {
                return true;
            }
        } else if NET_VERBS.contains(&verb.as_str()) && !prints_and_exits(rest) {
            return true;
        }
        let mut carried_argv = Vec::with_capacity(1 + rest.len());
        carried_argv.push(verb);
        carried_argv.extend_from_slice(rest);
        for payload in mcpshape::carried_payloads(&carried_argv) {
            if depth >= MAX_CARRIER_DEPTH {
                return true;
            }
            if wants_network_depth(&payload, depth + 1) {
                return true;
            }
        }
    }
    false
}

pub fn workspace_root() -> String {
    let p = std::env::var("STICK_WORKSPACE_ROOT")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| WORKSPACE_DEFAULT_HOST.to_string());
    if Path::new(&p).is_absolute() {
        p
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("."))
            .join(p)
            .to_string_lossy()
            .into_owned()
    }
}

pub fn workspace_root_ok() -> bool {
    let root = workspace_root();
    if root == "/" || !root.starts_with('/') {
        return false;
    }
    root.split('/').filter(|s| !s.is_empty()).count() >= 2
}

pub fn workspace_ready() -> bool {
    workspace_root_ok() && Path::new(&workspace_root()).is_dir()
}

pub fn scratch_root() -> String {
    Path::new(&workspace_root())
        .join(".stick-out")
        .to_string_lossy()
        .into_owned()
}

pub fn is_workspace_path(p: &str) -> bool {
    let root = workspace_root();
    for r in [root.as_str(), WORKSPACE_MOUNT] {
        if p == r || p.starts_with(&format!("{r}/")) {
            return true;
        }
    }
    false
}

pub fn reroute_absolute_paths(cmd: &str, out: &str) -> (String, Vec<(String, String)>) {
    static ABS_RE: OnceLock<Regex> = OnceLock::new();
    let out_abs = fs::canonicalize(out)
        .unwrap_or_else(|_| PathBuf::from(out))
        .to_string_lossy()
        .into_owned();
    let out_trim = out_abs.trim_end_matches('/');
    let mut moved: Vec<(String, String)> = Vec::new();
    let re = ABS_RE.get_or_init(|| Regex::new(r"/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*").unwrap());

    let mut result = String::with_capacity(cmd.len());
    let mut last = 0usize;
    for m in re.find_iter(cmd) {
        let start = m.start();
        let prev = cmd[..start].chars().next_back();
        let prev_bad = prev
            .map(|c| c.is_alphanumeric() || matches!(c, '_' | '.' | '/' | '=' | '~' | '*' | '-'))
            .unwrap_or(false);
        result.push_str(&cmd[last..start]);
        let p = m.as_str();
        let pass_through = SAFE_READ_REROUTE
            .iter()
            .any(|r| p == *r || p.starts_with(&format!("{r}/")));
        if prev_bad
            || pass_through
            || p == out_trim
            || p.starts_with(&format!("{out_trim}/"))
            || is_workspace_path(p)
        {
            result.push_str(p);
        } else {
            let real = Path::new(out_trim)
                .join("rootfs")
                .join(p.trim_start_matches('/'))
                .to_string_lossy()
                .into_owned();
            if !moved.iter().any(|(a, b)| a == p && b == &real) {
                moved.push((p.to_string(), real.clone()));
            }
            result.push_str(&real);
        }
        last = m.end();
    }
    result.push_str(&cmd[last..]);
    (result, moved)
}

pub fn outside_line(real: &str, written: &str, action: &str, shown: Option<&str>) -> String {
    let where_ = shown.unwrap_or(real);
    let mut line = format!(
        "I can't {action} from here: {where_} is outside the places I'm allowed to reach. I can read the system's own read-only folders, and I can only write inside my workspace."
    );
    if !written.is_empty() && written != where_ {
        line.push_str(&format!(" You wrote {written}."));
    }
    line
}

fn expand_run_vars(text: &str, cwd: &str) -> String {
    static PWD_RE: OnceLock<Regex> = OnceLock::new();
    let real = fs::canonicalize(cwd)
        .unwrap_or_else(|_| PathBuf::from(cwd))
        .to_string_lossy()
        .into_owned();
    let s = PWD_RE
        .get_or_init(|| Regex::new(r"\$\{PWD\}|\$PWD").unwrap())
        .replace_all(text, real.as_str());
    s.into_owned()
}

pub fn confine(path: &str, cwd: &str, write: bool, confined: bool) -> (String, Option<&'static str>) {
    let mut written = path.to_string();
    if written.is_empty() {
        return (written, None);
    }
    if written.contains('$') {
        let exp = expand_run_vars(&written, cwd);
        if exp.contains('$') {
            return (written, Some("variable"));
        }
        written = exp;
    }
    let joined = if written.starts_with('/') {
        PathBuf::from(&written)
    } else {
        Path::new(cwd).join(&written)
    };
    let real = fs::canonicalize(&joined)
        .unwrap_or(joined)
        .to_string_lossy()
        .into_owned();
    if real == "/dev/null" {
        return (real, None);
    }
    if !workspace_root_ok() {
        return (real, Some("badroot"));
    }
    if !confined {
        return (real, None);
    }
    let root = workspace_root();
    let under_root = real == root || real.starts_with(&format!("{root}/"));
    if under_root {
        return if workspace_ready() {
            (real, None)
        } else {
            (real, Some("unready"))
        };
    }
    let base = fs::canonicalize(cwd)
        .unwrap_or_else(|_| PathBuf::from(cwd))
        .to_string_lossy()
        .into_owned();
    if real == base || real.starts_with(&format!("{base}/")) {
        return (real, None);
    }
    if !write
        && SEEN_ROOTS
            .iter()
            .any(|r| real == *r || real.starts_with(&format!("{r}/")))
    {
        return (real, None);
    }
    (real, Some("outside"))
}

pub fn confine_cmd(cmd: &str, cwd: &str, confined: bool) -> Vec<(String, String, &'static str)> {
    static REDIR_TARGET: OnceLock<Regex> = OnceLock::new();
    static TOK_RE: OnceLock<Regex> = OnceLock::new();
    let mut targets = HashSet::new();
    for caps in REDIR_TARGET
        .get_or_init(|| Regex::new(r#"\d*>>?\s*([^\s'"|;&<>()]+)"#).unwrap())
        .captures_iter(cmd)
    {
        targets.insert(caps.get(1).unwrap().as_str().to_string());
    }
    for seg in split_segments(cmd) {
        let words: Vec<&str> = seg.split_whitespace().collect();
        if words.is_empty() {
            continue;
        }
        let head = stick_safety::pathutil::basename(words[0]);
        let writes = WRITE_VERBS.contains(&head.as_str())
            || (matches!(head.as_str(), "sed" | "perl") && words.iter().any(|w| w.starts_with("-i")));
        if writes {
            for w in &words[1..] {
                if !w.starts_with('-') {
                    targets.insert((*w).to_string());
                }
            }
        }
    }
    let mut bad = Vec::new();
    let mut seen = HashSet::new();
    for m in TOK_RE
        .get_or_init(|| {
            Regex::new(r#"[^\s'"|;&<>()]*/[^\s'"|;&<>()]*|\$\{[A-Za-z_]\w*\}[^\s'"|;&<>()]*|\$[A-Za-z_]\w*[^\s'"|;&<>()]*"#)
                .unwrap()
        })
        .find_iter(cmd)
    {
        let mut p = m.as_str().to_string();
        if p.starts_with("~/") {
            p = stick_safety::pathutil::expanduser(&p);
        }
        let (real, reason) = confine(&p, cwd, targets.contains(&p), confined);
        if let Some(why) = reason {
            if why == "variable" && confined {
                continue;
            }
            if seen.insert(real.clone()) {
                bad.push((p, real, why));
            }
        }
    }
    bad
}

pub fn sandbox_state() -> SandboxState {
    let ws = workspace_root();
    let custom = std::env::var("STICK_SANDBOX_LAUNCHER").unwrap_or_default();
    let key = (ws.clone(), custom.clone());
    if let Some(hit) = state_cache()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .get(&key)
        .cloned()
    {
        return hit;
    }
    let st = sandbox::state(&ws, &custom, std::slice::from_ref(&ws), true, &[]);
    state_cache()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(key, st.clone());
    st
}

pub fn bwrap_available() -> bool {
    sandbox_state().state == "passed"
}

pub fn sandbox_reason() -> String {
    let st = sandbox_state();
    if st.state == "passed" {
        return String::new();
    }
    let words = match st.reason.as_str() {
        "launcher_missing" => "bubblewrap is not installed",
        "agent_writable" => "the sandbox binary sits where the agent can rewrite it",
        "unprotected_installation" => "the sandbox binary is writable by a non-root user",
        "path_not_absolute" => "the configured sandbox path is not absolute",
        "path_unavailable" => "the configured sandbox path is not there",
        "not_executable" => "the configured sandbox path is not executable",
        "probe_leaked" => "the sandbox let a test write outside itself",
        "probe_no_write" => "the sandbox could not be shown to work: a file it wrote inside could not be read back on the host",
        "probe_no_proc_failed" => "the host will not mount /proc for a private PID namespace, and the sandbox does not run without it",
        "probe_self_contradiction" => "the probe's own two halves disagree about the inside write",
        "probe_could_not_run" => "the sandbox probe could not run on this box, so nothing is known about the shell",
        "probe_workspace_unwritable" => "the sandbox works, but the user the shell runs as cannot write the workspace folder",
        "probe_launcher_failed" => "the sandbox could not start",
        "probe_timeout" => "the probe did not answer in time",
        "platform_unsupported" => "this platform has no sandbox backend",
        "probe_failed" => "the probe could not run",
        other if !other.is_empty() => other,
        _ => "the sandbox is not in force",
    };
    if st.detail.trim().is_empty() {
        words.to_string()
    } else {
        format!("{words} ({})", st.detail.trim())
    }
}

pub fn network_when_unsandboxed(cfg_flag: Option<bool>) -> bool {
    if let Ok(env) = std::env::var("STICK_SHELL_NETWORK_UNSANDBOXED") {
        if matches!(env.trim().to_lowercase().as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
    }
    cfg_flag == Some(true)
}

pub fn network_needs_a_sandbox(cfg_flag: Option<bool>) -> bool {
    sandbox_state().state != "passed" && !network_when_unsandboxed(cfg_flag)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RequireSandboxState {
    pub state: &'static str, // "required" | "not_required" | "cannot_tell"
    pub reason: String,
}

/// Three-state check (`required`, `not_required`, `cannot_tell`) matching
/// `shellrun.require_sandbox_state()`: an unreadable config fails strict.
pub fn require_sandbox_state() -> RequireSandboxState {
    if let Ok(env) = std::env::var("STICK_REQUIRE_SANDBOX") {
        let low = env.trim().to_lowercase();
        if !low.is_empty() {
            return RequireSandboxState {
                state: if matches!(low.as_str(), "1" | "true" | "yes" | "on") {
                    "required"
                } else {
                    "not_required"
                },
                reason: String::new(),
            };
        }
    }
    let path = std::env::var("STICK_CONFIG")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "config.yaml".to_string());
    if !Path::new(&path).exists() {
        return RequireSandboxState {
            state: "not_required",
            reason: String::new(),
        };
    }
    let text = match fs::read_to_string(&path) {
        Ok(t) => t,
        Err(e) => {
            return RequireSandboxState {
                state: "cannot_tell",
                reason: format!(
                    "the config at {path} could not be read ({e}), so this box cannot tell whether shell commands must be confined"
                ),
            };
        }
    };
    if path.ends_with(".json") || text.trim_start().starts_with('{') {
        let parsed: serde_json::Value = match serde_json::from_str(&text) {
            Ok(v) => v,
            Err(e) => {
                return RequireSandboxState {
                    state: "cannot_tell",
                    reason: format!(
                        "the config at {path} could not be read ({e}), so this box cannot tell whether shell commands must be confined"
                    ),
                };
            }
        };
        let Some(obj) = parsed.as_object() else {
            return RequireSandboxState {
                state: "cannot_tell",
                reason: format!("the config at {path} is not a mapping"),
            };
        };
        let req = match obj.get("limits") {
            None | Some(serde_json::Value::Null) => false,
            Some(serde_json::Value::Object(lim)) => lim
                .get("shell_sandbox_required")
                .map(|v| stick_core::config::flag_value(v, false))
                .unwrap_or(false),
            Some(_) => {
                return RequireSandboxState {
                    state: "cannot_tell",
                    reason: format!("limits in {path} is not a mapping"),
                };
            }
        };
        return RequireSandboxState {
            state: if req { "required" } else { "not_required" },
            reason: String::new(),
        };
    }
    // Minimal YAML read of `limits.shell_sandbox_required` without adding a
    // serde_yaml dep to stick-agent. Malformed lines under limits fail strict.
    let mut in_limits = false;
    let mut limits_indent = 0usize;
    let mut req = false;
    for raw_line in text.lines() {
        let trimmed = raw_line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        if raw_line.starts_with('\t') {
            return RequireSandboxState {
                state: "cannot_tell",
                reason: format!("the config at {path} has invalid indentation (tabs)"),
            };
        }
        let indent = raw_line.len() - raw_line.trim_start_matches(' ').len();
        if in_limits {
            if indent <= limits_indent {
                in_limits = false;
            } else if let Some((k, v)) = trimmed.split_once(':') {
                if k.trim() == "shell_sandbox_required" {
                    let val = v.split('#').next().unwrap_or("").trim().trim_matches(|c| c == '"' || c == '\'').to_lowercase();
                    req = matches!(val.as_str(), "true" | "1" | "yes" | "on");
                }
                continue;
            } else {
                return RequireSandboxState {
                    state: "cannot_tell",
                    reason: format!("the config at {path} could not be parsed under limits"),
                };
            }
        }
        if indent == 0 {
            if let Some((k, rest)) = trimmed.split_once(':') {
                if k.trim() == "limits" {
                    let tail = rest.split('#').next().unwrap_or("").trim();
                    if !tail.is_empty() {
                        return RequireSandboxState {
                            state: "cannot_tell",
                            reason: format!("limits in {path} is not a mapping"),
                        };
                    }
                    in_limits = true;
                    limits_indent = indent;
                }
            } else {
                return RequireSandboxState {
                    state: "cannot_tell",
                    reason: format!("the config at {path} could not be read (not a mapping)"),
                };
            }
        }
    }
    RequireSandboxState {
        state: if req { "required" } else { "not_required" },
        reason: String::new(),
    }
}

pub fn require_sandbox() -> bool {
    matches!(require_sandbox_state().state, "required" | "cannot_tell")
}

#[cfg(unix)]
fn is_root() -> bool {
    #[allow(unsafe_code)]
    unsafe {
        sys_exec::geteuid() == 0
    }
}

#[cfg(not(unix))]
fn is_root() -> bool {
    false
}

pub fn effective_uid_is_root() -> bool {
    is_root()
}

fn task_count() -> u64 {
    #[cfg(target_os = "linux")]
    {
        #[allow(unsafe_code)]
        let uid = unsafe { sys_exec::getuid() };
        let Ok(entries) = fs::read_dir("/proc") else {
            return 0;
        };
        let mut total = 0u64;
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.is_empty() || !name.chars().all(|c| c.is_ascii_digit()) {
                continue;
            }
            let Ok(status) = fs::read_to_string(entry.path().join("status")) else {
                continue;
            };
            let mut real_uid: Option<u32> = None;
            let mut threads = 1u64;
            for line in status.lines() {
                if let Some(rest) = line.strip_prefix("Uid:") {
                    real_uid = rest.split_whitespace().next().and_then(|s| s.parse().ok());
                } else if let Some(rest) = line.strip_prefix("Threads:") {
                    threads = rest.split_whitespace().next().and_then(|s| s.parse().ok()).unwrap_or(1);
                    break;
                }
            }
            if real_uid == Some(uid) {
                total = total.saturating_add(threads);
            }
        }
        total
    }
    #[cfg(not(target_os = "linux"))]
    {
        0
    }
}

fn kernel_counts_nproc_per_ns() -> bool {
    #[cfg(target_os = "linux")]
    {
        let Ok(rel) = fs::read_to_string("/proc/sys/kernel/osrelease") else {
            return false;
        };
        let mut parts = rel.trim().split('.');
        let major: u32 = parts.next().and_then(|s| s.parse().ok()).unwrap_or(0);
        let minor_s = parts.next().unwrap_or("");
        let minor: u32 = minor_s
            .chars()
            .take_while(|c| c.is_ascii_digit())
            .collect::<String>()
            .parse()
            .unwrap_or(0);
        (major, minor) >= (5, 14)
    }
    #[cfg(not(target_os = "linux"))]
    {
        false
    }
}

pub fn own_process_budget(mut argv: Vec<String>, launcher: &str, nproc: u64) -> (Vec<String>, u64) {
    if nproc == 0 || launcher.is_empty() || !kernel_counts_nproc_per_ns() {
        return (argv, nproc);
    }
    let Some(prlimit) = sandbox::which_in("prlimit", "/usr/bin:/usr/local/bin") else {
        return (argv, nproc);
    };
    let Some(at) = argv.iter().position(|a| a == launcher) else {
        return (argv, nproc);
    };
    let Some(dash_rel) = argv[at + 1..].iter().position(|a| a == "--") else {
        return (argv, nproc);
    };
    let dash = at + 1 + dash_rel;
    if !argv[at + 1..dash].iter().any(|a| a == "--unshare-user") {
        argv.insert(at + 1, "--unshare-user".to_string());
        let new_dash = dash + 1;
        argv.insert(new_dash + 1, format!("--nproc={nproc}"));
        argv.insert(new_dash + 1, prlimit.to_string_lossy().into_owned());
    } else {
        argv.insert(dash + 1, format!("--nproc={nproc}"));
        argv.insert(dash + 1, prlimit.to_string_lossy().into_owned());
    }
    (argv, 0)
}

#[derive(Clone)]
struct ProcIdent {
    pid: u32,
    state: char,
    ppid: u32,
    pgrp: i32,
    sid: i32,
    starttime: u64,
}

fn proc_identity(pid: u32) -> Option<ProcIdent> {
    let raw = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let after = raw.rsplit_once(')')?.1;
    let f: Vec<&str> = after.split_whitespace().collect();
    if f.len() <= 19 {
        return None;
    }
    Some(ProcIdent {
        pid,
        state: f[0].chars().next().unwrap_or('?'),
        ppid: f[1].parse().ok()?,
        pgrp: f[2].parse().ok()?,
        sid: f[3].parse().ok()?,
        starttime: f[19].parse().ok()?,
    })
}

fn command_tree(roots: &[u32]) -> HashMap<u32, Vec<ProcIdent>> {
    let mut out: HashMap<u32, Vec<ProcIdent>> = roots.iter().map(|&r| (r, Vec::new())).collect();
    if roots.is_empty() {
        return out;
    }
    let Ok(entries) = fs::read_dir("/proc") else {
        return out;
    };
    let mut procs: HashMap<u32, ProcIdent> = HashMap::new();
    let mut children: HashMap<u32, Vec<u32>> = HashMap::new();
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let Ok(pid) = name.parse::<u32>() else {
            continue;
        };
        if let Some(ident) = proc_identity(pid) {
            children.entry(ident.ppid).or_default().push(pid);
            procs.insert(pid, ident);
        }
    }
    for &root in roots {
        let mut seen = HashSet::new();
        let mut stack = vec![root];
        while let Some(pid) = stack.pop() {
            if !seen.insert(pid) {
                continue;
            }
            if let Some(ident) = procs.get(&pid) {
                out.entry(root).or_default().push(ident.clone());
                if let Some(kids) = children.get(&pid) {
                    stack.extend(kids.iter().copied());
                }
            }
        }
    }
    out
}

fn survivors(members: &[ProcIdent], sessions: &HashSet<i32>) -> Vec<u32> {
    let mut left = Vec::new();
    for m in members {
        if let Some(now) = proc_identity(m.pid) {
            if now.state != 'Z' && now.starttime == m.starttime {
                left.push(now.pid);
            }
        }
    }
    if !sessions.is_empty() {
        let mine = std::process::id();
        if let Ok(entries) = fs::read_dir("/proc") {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().into_owned();
                let Ok(pid) = name.parse::<u32>() else {
                    continue;
                };
                if pid == mine {
                    continue;
                }
                if let Some(ident) = proc_identity(pid) {
                    if ident.state != 'Z'
                        && sessions.contains(&ident.sid)
                        && !left.contains(&pid)
                    {
                        left.push(pid);
                    }
                }
            }
        }
    }
    left
}

#[cfg(unix)]
#[allow(unsafe_code)]
fn signal_tree(members: &[ProcIdent], sig: i32) {
    let mine = unsafe { sys_exec::getpgrp() };
    let my_pid = std::process::id() as i32;
    for m in members {
        if m.pgrp <= 0 || m.pgrp == mine || m.pgrp == my_pid {
            continue;
        }
        if let Some(now) = proc_identity(m.pid) {
            if now.starttime == m.starttime {
                unsafe {
                    sys_exec::kill(-m.pgrp, sig);
                }
            }
        }
    }
}

#[cfg(not(unix))]
fn signal_tree(_members: &[ProcIdent], _sig: i32) {}

fn kill_tree_wait(members: &[ProcIdent], timeout_s: f64) -> Vec<u32> {
    #[cfg(unix)]
    let sigs = [sys_exec::SIGTERM, sys_exec::SIGKILL];
    #[cfg(not(unix))]
    let sigs: [i32; 0] = [];
    let sessions: HashSet<i32> = members.iter().map(|m| m.sid).filter(|&s| s > 0).collect();
    for sig in sigs {
        signal_tree(members, sig);
        let deadline = Instant::now() + Duration::from_secs_f64(timeout_s.max(0.05));
        loop {
            if survivors(members, &HashSet::new()).is_empty() {
                break;
            }
            if Instant::now() >= deadline {
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        if survivors(members, &sessions).is_empty() {
            return Vec::new();
        }
    }
    survivors(members, &sessions)
}

pub fn kill_running() -> usize {
    STOP_GEN.fetch_add(1, Ordering::SeqCst);
    let pids: Vec<u32> = registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .live
        .keys()
        .copied()
        .collect();
    let trees = command_tree(&pids);
    let mut stopped = 0usize;
    let mut unstopped = Vec::new();
    for pid in pids {
        let members = trees.get(&pid).map(Vec::as_slice).unwrap_or(&[]);
        if members.is_empty() || kill_tree_wait(members, 2.0).is_empty() {
            stopped += 1;
        } else {
            unstopped.push(pid);
        }
    }
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .last_unstopped = unstopped;
    stopped
}

pub fn kill_scope(scope: &str) -> usize {
    if scope.is_empty() {
        return 0;
    }
    let pids: Vec<u32> = {
        let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        let g = reg.scope_gen.entry(scope.to_string()).or_insert(0);
        *g += 1;
        reg.stopped_scopes.insert(scope.to_string());
        reg.live
            .iter()
            .filter(|(_, tag)| tag.as_str() == scope)
            .map(|(&pid, _)| pid)
            .collect()
    };
    let trees = command_tree(&pids);
    let mut stopped = 0usize;
    let mut unstopped = Vec::new();
    for pid in pids {
        let members = trees.get(&pid).map(Vec::as_slice).unwrap_or(&[]);
        if members.is_empty() || kill_tree_wait(members, 2.0).is_empty() {
            stopped += 1;
        } else {
            unstopped.push(pid);
        }
    }
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .last_unstopped = unstopped;
    stopped
}

pub struct RunOptions<'a> {
    pub timeout_s: u64,
    pub env_extra: &'a [&'a str],
    pub env_set: &'a [(&'a str, &'a str)],
    pub mem_mb: u64,
    pub fsize_mb: u64,
    pub nproc: u64,
    pub sandbox: bool,
    pub net: bool,
    pub require: Option<bool>,
    pub network_unsandboxed: Option<bool>,
    pub landlock_allow: Option<&'a [Rule]>,
    pub landlock_deny_network: bool,
    pub data_dir: &'a str,
    pub scope: &'a str,
}

impl<'a> Default for RunOptions<'a> {
    fn default() -> Self {
        Self {
            timeout_s: 120,
            env_extra: &[],
            env_set: &[],
            mem_mb: 512,
            fsize_mb: 512,
            nproc: 512,
            sandbox: true,
            net: false,
            require: None,
            network_unsandboxed: None,
            landlock_allow: None,
            landlock_deny_network: false,
            data_dir: "",
            scope: "",
        }
    }
}

fn kill_child_group(child: &mut Child) {
    #[cfg(unix)]
    #[allow(unsafe_code)]
    {
        let pid = child.id() as i32;
        for sig in [sys_exec::SIGTERM, sys_exec::SIGKILL] {
            unsafe {
                sys_exec::kill(-pid, sig);
            }
            let deadline = Instant::now() + Duration::from_secs(2);
            loop {
                if matches!(child.try_wait(), Ok(Some(_)) | Err(_)) {
                    return;
                }
                if Instant::now() >= deadline {
                    break;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
        }
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// Run `cmd` inside the proven confinement ladder, returning `(exit_code, note)`.
pub fn run(
    cmd: &str,
    cwd: &str,
    out_file: &File,
    err_file: Option<&File>,
    opts: &RunOptions<'_>,
) -> (i32, String) {
    let shell = std::env::var("SHELL")
        .ok()
        .filter(|s| Path::new(s).exists())
        .or_else(|| sandbox::which_in("bash", sandbox::DEFPATH).map(|p| p.to_string_lossy().into_owned()))
        .unwrap_or_else(|| "/bin/sh".to_string());
    let shell_path = shell.clone();
    let mut env = scrub_env(opts.env_extra);
    for (k, v) in opts.env_set {
        if !k.is_empty() {
            env.insert((*k).to_string(), (*v).to_string());
        }
    }
    env.entry("PATH".to_string())
        .or_insert_with(|| "/usr/local/bin:/usr/bin:/bin".to_string());

    let (rewritten, moved) = reroute_absolute_paths(cmd, cwd);
    for (a, _) in &moved {
        if is_workspace_path(a) {
            return (
                126,
                format!(" (refused: {a} is in his folder and is not rewritten into the sandbox)"),
            );
        }
    }
    for (_, real) in &moved {
        if let Some(parent) = Path::new(real).parent() {
            let _ = fs::create_dir_all(parent);
        }
    }

    let st = if opts.sandbox {
        sandbox_state()
    } else {
        SandboxState {
            state: "off",
            reason: String::new(),
            detail: String::new(),
            no_proc: false,
            launcher: String::new(),
            drop_failed: false,
        }
    };
    let may_net = network_when_unsandboxed(opts.network_unsandboxed);
    if opts.net && st.state != "passed" && !may_net {
        return (
            126,
            " (refused: that command needs the network and this box cannot prove its sandbox, so it would reach the network directly. Nothing was run. Use a tool that has a network path, such as web_fetch.)".to_string(),
        );
    }

    let must = opts.require.unwrap_or_else(require_sandbox);
    let mut nproc = opts.nproc;
    let mut prepared_wall: Option<PreparedWall> = None;
    let mut note = String::new();
    let argv: Vec<String>;
    let use_cwd: Option<&str>;

    if opts.sandbox && st.state == "passed" {
        let ws = if workspace_ready() {
            workspace_root()
        } else {
            fs::canonicalize(cwd)
                .unwrap_or_else(|_| PathBuf::from(cwd))
                .to_string_lossy()
                .into_owned()
        };
        for folder in [ws.as_str(), cwd] {
            let why = landlock::covers_store(opts.data_dir, folder);
            if !why.is_empty() {
                return (126, format!(" (refused: {why})"));
            }
        }
        let mut lock_ro = Vec::new();
        let root_real = fs::canonicalize(scratch_root())
            .unwrap_or_else(|_| PathBuf::from(scratch_root()));
        let here_real = fs::canonicalize(cwd).unwrap_or_else(|_| PathBuf::from(cwd));
        if here_real != root_real && here_real.starts_with(&root_real) {
            lock_ro.push(root_real.to_string_lossy().into_owned());
        }
        let proc_fs = !st.no_proc;
        let mut built = sandbox::build_argv(
            &rewritten,
            &ws,
            cwd,
            &st.launcher,
            &[],
            opts.net,
            &shell,
            &[],
            proc_fs,
            &lock_ro,
        );
        if sandbox::which_in("setpriv", sandbox::DEFPATH).is_some() {
            let mut pref = sandbox::exec_prefix(None, None);
            pref.extend(built);
            built = pref;
        }
        let (budgeted, rem_nproc) = own_process_budget(built, &st.launcher, nproc);
        argv = budgeted;
        nproc = rem_nproc;
        use_cwd = None;
        note = if opts.net {
            String::new()
        } else {
            " (no network)".to_string()
        };
        if !proc_fs {
            note.push_str(" (no /proc inside: this host will not mount one in a private PID namespace)");
        }
    } else if opts.sandbox {
        let pick = confinement::choose(&workspace_root(), opts.data_dir, true, !must);
        if !pick.proven && pick.rung != confinement::UNCONFINED {
            let why = if must {
                let req = require_sandbox_state();
                if !req.reason.is_empty() {
                    req.reason
                } else if !pick.refusal.is_empty() {
                    pick.refusal
                } else {
                    sandbox_reason()
                }
            } else {
                pick.refusal
            };
            return (126, format!(" (refused: {why}; nothing was run)"));
        }
        use_cwd = Some(cwd);
        if pick.rung == confinement::UNCONFINED {
            argv = vec![shell, "-c".to_string(), rewritten];
            note = format!(" ({})", pick.note);
        } else if pick.rung == "landlock" {
            let rules_owned;
            let mut built_here = false;
            let rules_slice: &[Rule] = if let Some(caller_rules) = opts.landlock_allow {
                caller_rules
            } else {
                built_here = true;
                match confinement::landlock_rules(cwd, opts.data_dir) {
                    Ok(r) => {
                        rules_owned = r;
                        &rules_owned
                    }
                    Err(e) => return (126, format!(" (refused: {e})")),
                }
            };
            let deny_net = opts.landlock_deny_network || (built_here && !opts.net);
            match landlock::prepare(rules_slice, deny_net) {
                Ok(p) => prepared_wall = Some(p),
                Err(e) => {
                    return (
                        126,
                        format!(" (refused: the filesystem wall could not be applied ({e}), so nothing was run)"),
                    );
                }
            }
            argv = vec![shell, "-c".to_string(), rewritten];
            let net_bit = if deny_net {
                "and denies its TCP connects (UDP is not covered: landlock has no rule for it)"
            } else {
                "and its TCP connects are allowed for this approved call"
            };
            let first_path = rules_slice.first().map(|r| r.path.as_str()).unwrap_or("its own folder");
            note = format!(
                " (no bubblewrap sandbox: {}; landlock confines this command to {first_path}, {net_bit})",
                sandbox_reason()
            );
        } else {
            argv = confinement::firejail_argv(
                &rewritten,
                cwd,
                &shell,
                opts.net,
                &pick.launcher,
                opts.data_dir,
                &[],
            );
            note = format!(
                " (no bubblewrap sandbox: {}; firejail confines this command to its folder and hides the app's own files{})",
                sandbox_reason(),
                if opts.net { "" } else { ", with no network" }
            );
        }
    } else {
        use_cwd = Some(cwd);
        argv = vec![shell, "-c".to_string(), rewritten];
        if let Some(rules_slice) = opts.landlock_allow {
            if !rules_slice.is_empty() {
                match landlock::prepare(rules_slice, opts.landlock_deny_network) {
                    Ok(p) => prepared_wall = Some(p),
                    Err(e) => {
                        return (
                            126,
                            format!(" (refused: the filesystem wall could not be applied ({e}), so nothing was run)"),
                        );
                    }
                }
                note = format!(
                    " (landlock confines this command to {})",
                    rules_slice[0].path
                );
            }
        }
    }

    if !moved.is_empty() {
        let pairs: Vec<String> = moved
            .iter()
            .take(3)
            .map(|(a, b)| format!("{a} is {b}"))
            .collect();
        note.push_str(&format!(
            " (absolute paths land in your scratch instead: {}. Use those paths from now on.)",
            pairs.join("; ")
        ));
    }

    let stop_gen = STOP_GEN.load(Ordering::SeqCst);
    let scope_gen = {
        let reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        if !opts.scope.is_empty() && reg.stopped_scopes.contains(opts.scope) {
            return (130, " (stopped before it started)".to_string());
        }
        reg.scope_gen.get(opts.scope).copied().unwrap_or(0)
    };

    let Ok(stdout_fd) = out_file.try_clone() else {
        return (126, " (failed to clone stdout handle)".to_string());
    };
    let stderr_fd = match err_file {
        Some(f) => f.try_clone().ok(),
        None => out_file.try_clone().ok(),
    };
    let Some(stderr_fd) = stderr_fd else {
        return (126, " (failed to clone stderr handle)".to_string());
    };

    let (prog, args) = match argv.split_first() {
        Some(pair) => pair,
        None => return (126, " (empty command argv)".to_string()),
    };
    let mut command = Command::new(prog);
    command
        .args(args)
        .env_clear()
        .envs(&env)
        .stdin(Stdio::null())
        .stdout(Stdio::from(stdout_fd))
        .stderr(Stdio::from(stderr_fd));
    if let Some(d) = use_cwd {
        command.current_dir(d);
    }

    // Precompute all values in the parent so `pre_exec` stays async-signal-safe.
    let cpu_s = opts.timeout_s.saturating_add(5);
    let as_bytes = if opts.mem_mb > 0 {
        as_cap_mb(opts.mem_mb, shell_vmsize_mb(&shell_path))
            .0
            .saturating_mul(1024 * 1024)
    } else {
        0
    };
    let fsize_bytes = opts.fsize_mb.saturating_mul(1024 * 1024);
    let nproc_limit = if nproc > 0 { nproc.saturating_add(task_count()) } else { 0 };
    let parent_pid = std::process::id() as i32;

    #[cfg(unix)]
    #[allow(unsafe_code)]
    {
        use std::os::unix::process::CommandExt;
        unsafe {
            command.pre_exec(move || {
                // Wall goes up BEFORE lowering RLIMIT_NOFILE (12-23 CI fix).
                if let Some(ref wall) = prepared_wall {
                    if let Err(errno) = wall.restrict() {
                        let msg = b"stick: the filesystem wall could not be applied, so nothing was run.\n";
                        let _ = sys_exec::write(2, msg.as_ptr() as *const _, msg.len());
                        let _ = errno;
                        sys_exec::_exit(126);
                    }
                }
                sys_exec::umask(0o007);
                #[cfg(target_os = "linux")]
                {
                    let setl = |res: i32, soft: u64| {
                        let mut cur = sys_exec::RLimit {
                            rlim_cur: 0,
                            rlim_max: 0,
                        };
                        if sys_exec::getrlimit(res, &mut cur) == 0 {
                            let new_cur = if cur.rlim_max == u64::MAX {
                                soft
                            } else {
                                soft.min(cur.rlim_max)
                            };
                            let next = sys_exec::RLimit {
                                rlim_cur: new_cur,
                                rlim_max: cur.rlim_max,
                            };
                            let _ = sys_exec::setrlimit(res, &next);
                        }
                    };
                    setl(sys_exec::RLIMIT_CPU, cpu_s);
                    if as_bytes > 0 {
                        setl(sys_exec::RLIMIT_AS, as_bytes);
                    }
                    setl(sys_exec::RLIMIT_FSIZE, fsize_bytes);
                    setl(sys_exec::RLIMIT_NOFILE, 1024);
                    if nproc_limit > 0 {
                        setl(sys_exec::RLIMIT_NPROC, nproc_limit);
                    }
                }
                let _ = sys_exec::setsid();
                #[cfg(target_os = "linux")]
                {
                    let _ = sys_exec::prctl(
                        sys_exec::PR_SET_PDEATHSIG,
                        sys_exec::SIGKILL as usize,
                        0,
                        0,
                        0,
                    );
                    if sys_exec::getppid() != parent_pid {
                        sys_exec::_exit(1);
                    }
                }
                let _ = (cpu_s, as_bytes, fsize_bytes, nproc_limit, parent_pid);
                Ok(())
            });
        }
    }

    let mut child = match command.spawn() {
        Ok(c) => c,
        Err(e) => return (126, format!(" (failed to start command: {e})")),
    };
    let pid = child.id();
    let overtaken = {
        let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        reg.live.insert(pid, opts.scope.to_string());
        STOP_GEN.load(Ordering::SeqCst) != stop_gen
            || (!opts.scope.is_empty()
                && reg.scope_gen.get(opts.scope).copied().unwrap_or(0) != scope_gen)
    };
    if overtaken {
        kill_child_group(&mut child);
        registry().lock().unwrap_or_else(|e| e.into_inner()).live.remove(&pid);
        return (130, " (stopped as it started)".to_string());
    }

    let deadline = Instant::now() + Duration::from_secs(opts.timeout_s.max(1));
    let outcome = loop {
        match child.try_wait() {
            Ok(Some(status)) => break (status.code().unwrap_or(1), note),
            Ok(None) => {
                if Instant::now() >= deadline {
                    kill_child_group(&mut child);
                    break (
                        124,
                        format!(" (timed out after {}s, process group killed)", opts.timeout_s),
                    );
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            Err(e) => {
                kill_child_group(&mut child);
                break (1, format!(" (wait error: {e})"));
            }
        }
    };
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .live
        .remove(&pid);
    outcome
}

/// How much address space the command shell needs before it runs a line (#317).
/// Returns `0` when it could not be measured (or off Linux).
pub fn shell_vmsize_mb(shell: &str) -> u64 {
    #[cfg(not(target_os = "linux"))]
    {
        let _ = shell;
        0
    }
    #[cfg(target_os = "linux")]
    {
        static CACHE: OnceLock<Mutex<HashMap<String, u64>>> = OnceLock::new();
        let sh = if !shell.is_empty() && Path::new(shell).exists() {
            shell.to_string()
        } else {
            std::env::var("SHELL")
                .ok()
                .filter(|s| Path::new(s).exists())
                .or_else(|| {
                    sandbox::which_in("bash", sandbox::DEFPATH)
                        .map(|p| p.to_string_lossy().into_owned())
                })
                .unwrap_or_else(|| "/bin/sh".to_string())
        };
        let cache = CACHE.get_or_init(|| Mutex::new(HashMap::new()));
        if let Some(&mb) = cache.lock().unwrap_or_else(|e| e.into_inner()).get(&sh) {
            return mb;
        }
        let probe = "while read -r _k _v _u; do if [ \"$_k\" = \"VmSize:\" ]; then echo \"$_v\"; break; fi; done < /proc/self/status";
        let env = scrub_env(&[]);
        let mb = (|| -> Option<u64> {
            let mut child = Command::new(&sh)
                .args(["-c", probe])
                .env_clear()
                .envs(&env)
                .stdin(Stdio::null())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()
                .ok()?;
            let deadline = Instant::now() + Duration::from_secs(5);
            let status = loop {
                match child.try_wait().ok()? {
                    Some(st) => break st,
                    None if Instant::now() >= deadline => {
                        let _ = child.kill();
                        let _ = child.wait();
                        return None;
                    }
                    None => std::thread::sleep(Duration::from_millis(10)),
                }
            };
            if !status.success() {
                return None;
            }
            let mut buf = String::new();
            std::io::Read::read_to_string(&mut child.stdout.take()?, &mut buf).ok()?;
            buf.split_whitespace().next()?.parse::<u64>().ok().map(|kb| kb / 1024)
        })()
        .unwrap_or(0);
        cache.lock().unwrap_or_else(|e| e.into_inner()).insert(sh, mb);
        mb
    }
}

/// `(RLIMIT_AS cap in MB or 0, why there is none)` (#317).
/// Drops the cap only on evidence that the shell itself reserves more address
/// space than `mem_mb` leaves room for; unmeasured keeps `mem_mb`.
pub fn as_cap_mb(mem_mb: u64, baseline_mb: u64) -> (u64, String) {
    if mem_mb == 0 {
        return (0, "no memory ceiling is configured".to_string());
    }
    if baseline_mb == 0 {
        return (mem_mb, String::new());
    }
    let need = baseline_mb.saturating_add((baseline_mb / 4).max(4));
    if mem_mb < need {
        return (
            0,
            format!(
                "shell_mem_mb={mem_mb} MB is under the {need} MB of address space this shell needs before it runs a line (measured {baseline_mb} MB), so the cap would stop the command instead of bounding it"
            ),
        );
    }
    (mem_mb, String::new())
}

#[cfg(test)]
mod as_cap_tests {
    use super::as_cap_mb;

    #[test]
    fn drops_rlimit_as_only_when_shell_needs_more() {
        assert_eq!(as_cap_mb(256, 400).0, 0);
        assert!(as_cap_mb(256, 400).1.contains("500 MB"));
        assert_eq!(as_cap_mb(256, 50), (256, String::new()));
        assert_eq!(as_cap_mb(256, 0), (256, String::new()));
        assert_eq!(as_cap_mb(255, 205).0, 0);
        assert_eq!(as_cap_mb(256, 205), (256, String::new()));
        assert_eq!(as_cap_mb(0, 50).0, 0);
    }
}
