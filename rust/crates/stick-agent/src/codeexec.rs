//! Run python/node/bash snippets through the same `shellrun::run` sandbox.
//! Ported from `backend/stick/codeexec.py`.

use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;
use std::sync::OnceLock;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use regex::Regex;
use stick_safety::carddisplay::escape_unsafe;
use stick_safety::deny;
use stick_safety::shlexutil;

use crate::sandbox;
use crate::shellrun::{self, RunOptions};

pub const DEFAULT_TIMEOUT_S: u64 = 60;
pub const MAX_TIMEOUT_S: u64 = 300;
pub const MAX_CODE_BYTES: usize = 64 * 1024;
pub const MAX_OUTPUT_CHARS: usize = 20_000;
pub const SCRATCH_DIR: &str = ".codeexec";

#[derive(Clone, Debug)]
pub struct CodeResult {
    pub language: String,
    pub interpreter: String,
    pub exit_code: i32,
    pub stdout: String,
    pub stderr: String,
    pub wall_ms: u128,
    pub note: String,
    pub timed_out: bool,
    pub network: bool,
}

pub fn language_of(name: &str) -> Result<(&'static str, &'static str, &'static str), String> {
    match name.trim().to_lowercase().as_str() {
        "python" | "python3" | "py" => Ok(("python", "python3", ".py")),
        "node" | "javascript" | "js" => Ok(("node", "node", ".js")),
        "bash" | "shell" => Ok(("bash", "bash", ".sh")),
        "sh" => Ok(("sh", "sh", ".sh")),
        other => Err(format!(
            "I can run python, node or bash code, and '{other}' is none of those. Nothing was run."
        )),
    }
}

pub fn needs_network(language: &str, code: &str) -> String {
    static PY_RE: OnceLock<Vec<Regex>> = OnceLock::new();
    static NODE_RE: OnceLock<Vec<Regex>> = OnceLock::new();
    static BASH_RE: OnceLock<Vec<Regex>> = OnceLock::new();

    let interp = language_of(language).map(|(_, i, _)| i).unwrap_or("bash");
    let patterns = match interp {
        "python3" => PY_RE.get_or_init(|| {
            vec![
                Regex::new(r"\b(?:from|import)\s+(?:socket|urllib|urllib2|urllib3|http|httplib|requests|httpx|aiohttp|ftplib|smtplib|imaplib|poplib|telnetlib|nntplib|xmlrpc|websocket|websockets|paramiko|dns)\b").unwrap(),
                Regex::new(r"\b(?:urlopen|urlretrieve|open_connection|create_connection)\s*\(").unwrap(),
            ]
        }),
        "node" => NODE_RE.get_or_init(|| {
            vec![
                Regex::new(r#"require\(\s*['"](?:node:)?(?:http|https|net|tls|dgram|dns|http2)['"]"#).unwrap(),
                Regex::new(r#"from\s+['"](?:node:)?(?:http|https|net|tls|dgram|dns|http2)['"]"#).unwrap(),
                Regex::new(r#"require\(\s*['"](?:axios|got|node-fetch|undici|superagent)['"]"#).unwrap(),
                Regex::new(r"\bfetch\s*\(|\bnew\s+WebSocket\b").unwrap(),
            ]
        }),
        _ => BASH_RE.get_or_init(|| {
            vec![
                Regex::new(r"(?:^|[^\w.-])(?:curl|wget|nc|ncat|netcat|socat|ssh|scp|sftp|telnet|ftp)\b").unwrap(),
                Regex::new(r"/dev/(?:tcp|udp)/").unwrap(),
                Regex::new(r"(?:^|[^\w.-])(?:python3?|node|perl|ruby)\s+-[ce]\b").unwrap(),
            ]
        }),
    };
    for rx in patterns {
        if let Some(m) = rx.find(code) {
            return m.as_str().trim().to_string();
        }
    }
    String::new()
}

pub fn paths_outside(code: &str, cwd: &str, confined: bool) -> Vec<(String, String)> {
    static TOK_RE: OnceLock<Regex> = OnceLock::new();
    static START_RE: OnceLock<Regex> = OnceLock::new();
    let tok_re = TOK_RE
        .get_or_init(|| Regex::new(r#"(?:^|[\s'"(\[{=,:;+*%<>|&])((?:\.\.?)?/[^\s'")\]};,<>|&\\]*)"#).unwrap());
    let start_re = START_RE.get_or_init(|| Regex::new(r"^(?:\.\./|/(?:[\w.@+~%-]))").unwrap());

    let mut out = Vec::new();
    let mut seen = Vec::new();
    for caps in tok_re.captures_iter(code) {
        let tok = caps.get(1).unwrap().as_str().trim_end_matches(['.', ':']);
        if tok.is_empty() || tok == "/" || tok == "//" || tok.contains("://") || !start_re.is_match(tok) {
            continue;
        }
        let (real, why) = shellrun::confine(tok, cwd, false, confined);
        if why.is_none() {
            continue;
        }
        if why == Some("outside")
            && (real == "/tmp" || real.starts_with("/tmp/"))
            && shellrun::bwrap_available()
        {
            continue;
        }
        if !seen.contains(&real) {
            seen.push(real.clone());
            out.push((tok.to_string(), real));
        }
    }
    out
}

fn read_capped(file: &mut File, cap: usize) -> String {
    let Ok(size) = file.seek(SeekFrom::End(0)) else {
        return String::new();
    };
    let _ = file.seek(SeekFrom::Start(0));
    if (size as usize) <= cap {
        let mut buf = Vec::new();
        let _ = file.read_to_end(&mut buf);
        return String::from_utf8_lossy(&buf).into_owned();
    }
    let head_len = (cap * 3) / 4;
    let tail_len = cap / 4;
    let mut head = vec![0u8; head_len];
    let _ = file.read_exact(&mut head);
    let _ = file.seek(SeekFrom::Start(size.saturating_sub(tail_len as u64)));
    let mut tail = Vec::new();
    let _ = file.read_to_end(&mut tail);
    let cut = size.saturating_sub((head_len + tail_len) as u64);
    format!(
        "{}\n[... {cut} bytes cut ...]\n{}",
        String::from_utf8_lossy(&head),
        String::from_utf8_lossy(&tail)
    )
}

#[allow(clippy::too_many_arguments)]
pub fn run(
    language: &str,
    code: &str,
    cwd: &Path,
    timeout_s: u64,
    net: bool,
    confined: bool,
    sandbox_on: bool,
    require: Option<bool>,
    mem_mb: u64,
    data_dir: &str,
    scope: &str,
) -> Result<CodeResult, String> {
    let (key, interp_name, suffix) = language_of(language)?;
    if code.trim().is_empty() {
        return Err("There is no code to run. Nothing was run.".to_string());
    }
    if shellrun::effective_uid_is_root() {
        return Err("I don't run code as root: this box has Stick running as root, so nothing was run. Start it as an unprivileged user.".to_string());
    }
    if code.len() > MAX_CODE_BYTES {
        return Err(format!(
            "That snippet is {} bytes and the limit is {MAX_CODE_BYTES}: nothing was run. Split it into smaller pieces, or write the file and run that.",
            code.len()
        ));
    }
    let Some(interp) = sandbox::which_in(interp_name, sandbox::DEFPATH) else {
        let there: Vec<&str> = ["python3", "node", "bash"]
            .into_iter()
            .filter(|n| sandbox::which_in(n, sandbox::DEFPATH).is_some())
            .collect();
        let instead = if there.is_empty() {
            "No other interpreter is there either.".to_string()
        } else {
            format!("What is there: {}.", there.join(", "))
        };
        return Err(format!(
            "{interp_name} is not installed on this box, so nothing was run. {instead}"
        ));
    };
    if !net {
        let hit = needs_network(key, code);
        if !hit.is_empty() {
            return Err(format!(
                "That code uses {hit}, and this task has no network access granted: nothing was run. If it really needs the network, give the task the web toolset, or fetch the page with web_fetch and pass the text in."
            ));
        }
    }
    let cwd_s = cwd.to_string_lossy().into_owned();
    let bad = paths_outside(code, &cwd_s, confined);
    if let Some((tok, real)) = bad.first() {
        let shown = escape_unsafe(real);
        let text = shellrun::outside_line(
            real,
            if tok != real { tok } else { "" },
            "run code that touches that",
            Some(&shown),
        );
        return Err(format!("{text} Nothing was run and nothing was changed."));
    }
    if let Some(why) = deny::refuse_command(code, None) {
        return Err(why);
    }

    let timeout = timeout_s.clamp(1, MAX_TIMEOUT_S);
    let scratch = cwd.join(SCRATCH_DIR);
    fs::create_dir_all(&scratch).map_err(|e| e.to_string())?;
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let script = scratch.join(format!("run-{}-{nanos}{suffix}", std::process::id()));
    let mut f = File::create(&script).map_err(|e| e.to_string())?;
    f.write_all(code.as_bytes()).map_err(|e| e.to_string())?;
    if !code.ends_with('\n') {
        let _ = f.write_all(b"\n");
    }
    drop(f);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&script, fs::Permissions::from_mode(0o660));
    }

    let out_path = scratch.join(format!("out-{}-{nanos}", std::process::id()));
    let err_path = scratch.join(format!("err-{}-{nanos}", std::process::id()));
    let mut fo = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(true)
        .open(&out_path)
        .map_err(|e| e.to_string())?;
    let mut fe = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(true)
        .open(&err_path)
        .map_err(|e| e.to_string())?;

    let cmd = format!(
        "{} {}",
        shlexutil::quote(&interp.to_string_lossy()),
        shlexutil::quote(&script.to_string_lossy())
    );
    let t0 = Instant::now();
    let (rc, note) = shellrun::run(
        &cmd,
        &cwd_s,
        &fo,
        Some(&fe),
        &RunOptions {
            timeout_s: timeout,
            env_set: &[("PYTHONUNBUFFERED", "1"), ("PYTHONDONTWRITEBYTECODE", "1")],
            mem_mb,
            fsize_mb: 64,
            nproc: 64,
            sandbox: sandbox_on,
            net,
            require,
            data_dir,
            scope,
            ..RunOptions::default()
        },
    );
    let wall_ms = t0.elapsed().as_millis();
    let stdout = read_capped(&mut fo, MAX_OUTPUT_CHARS);
    let stderr = read_capped(&mut fe, MAX_OUTPUT_CHARS);
    let _ = fs::remove_file(&script);
    let _ = fs::remove_file(&out_path);
    let _ = fs::remove_file(&err_path);
    let _ = fs::remove_dir(&scratch);

    Ok(CodeResult {
        language: key.to_string(),
        interpreter: interp_name.to_string(),
        exit_code: rc,
        stdout,
        stderr,
        wall_ms,
        note: note.trim().to_string(),
        timed_out: rc == 124,
        network: net,
    })
}

pub fn render(res: &CodeResult) -> String {
    let mut head = format!("exit {} in {} ms", res.exit_code, res.wall_ms);
    if !res.note.is_empty() {
        head.push_str(&format!(" ({})", res.note.trim_matches([' ', '(', ')'])));
    }
    let mut parts = vec![head];
    let out = res.stdout.trim_end();
    let err = res.stderr.trim_end();
    if !out.is_empty() {
        parts.push(format!("stdout:\n{out}"));
    }
    if !err.is_empty() {
        parts.push(format!("stderr:\n{err}"));
    }
    if parts.len() == 1 {
        parts.push("(no output)".to_string());
    }
    parts.join("\n")
}
