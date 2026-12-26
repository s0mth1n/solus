//! Paths no tool may touch, checked before a shell or file tool runs.
//! Ported from `backend/stick/deny.py`.
//!
//! Segment-boundary resolution mechanics follow HKUDS/nanobot (`is_path_within`)
//! and google-gemini/gemini-cli (`isWithinRoot`).

use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;

use crate::pathutil;

pub const ENV_DENY: &str = "STICK_DENY_PATHS";

const DB_SUFFIX: &[&str] = &[
    ".db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".sqlite",
    ".sqlite3",
    ".sqlite3-wal",
    ".sqlite3-shm",
];

const PATH_KEYS: &[&str] = &[
    "path",
    "paths",
    "file",
    "files",
    "source",
    "dest",
    "destination",
    "output",
    "out",
    "dir",
    "directory",
    "folder",
    "target",
];

pub const FILE_TOOLS: &[&str] = &[
    "read_file",
    "read_document",
    "write_file",
    "list_files",
    "file_done",
    "pdf",
];

#[derive(Clone, Debug, Default)]
pub struct DenyConfig {
    pub data_dir: String,
    pub deny_paths: Vec<String>,
    pub env_file: Option<String>,
    pub git_token_file: Option<String>,
    pub loaded_from: Option<String>,
}

fn private_file_reason(name: &str) -> Option<&'static str> {
    Some(match name {
        "app_token" => "is the app's own API token",
        "arc_token" => "is the app's own ARC bridge token",
        "secrets.json" => "is the app's secrets store",
        "secrets.key" => "is the key that opens the app's secrets store",
        "config.yaml" => "is the app's own config, not a task's file",
        "config.json" => "is the app's own config, not a task's file",
        "stick.env" => "is the app's own env file, where the provider keys are",
        "log.jsonl" => "is the app's own log, not a task's file",
        "mcp.json" => "is the list of programs the app starts, not a task's file",
        "telegram_pairing.json" => "is the app's own pairing file",
        "pairing.json" => "is the app's own pairing file",
        "owner.json" => "says who the owner is",
        "setup.json" => "holds the owner's setup answers",
        "telegram_token" => "is the bot's Telegram token",
        "messaging.json" => "holds the WhatsApp keys",
        "provider_env.json" => "holds the model provider keys",
        "estop" => "is the app's stop flag",
        _ => return None,
    })
}

fn tokens_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"[\s'"=;|&<>()`]+,?"#).unwrap())
}

fn home_dir() -> String {
    pathutil::expanduser("~")
}

/// Resolve symlinks through the deepest existing ancestor while keeping any
/// non-existent tail normalized (mirrors Python `os.path.realpath`).
fn real_path(raw: &str) -> String {
    let trimmed = raw.trim().trim_matches(|c| c == '"' || c == '\'');
    if trimmed.is_empty() {
        return String::new();
    }
    let expanded = pathutil::expanduser(trimmed);
    let abs = if Path::new(&expanded).is_absolute() {
        PathBuf::from(expanded)
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("."))
            .join(expanded)
    };
    let lex = lexical_clean(&abs);
    if let Ok(canon) = std::fs::canonicalize(&lex) {
        return canon.to_string_lossy().into_owned();
    }
    let mut existing = lex.clone();
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    while existing.symlink_metadata().is_err() {
        if let Some(name) = existing.file_name() {
            tail.push(name.to_os_string());
        } else {
            break;
        }
        if !existing.pop() {
            break;
        }
    }
    let mut base = if let Ok(canon) = std::fs::canonicalize(&existing) {
        canon
    } else {
        // Resolve dangling symlinks so a link targeting e.g. `~/.ssh/future`
        // is judged at its real destination.
        let mut cur = existing;
        for _ in 0..16 {
            let Ok(target) = std::fs::read_link(&cur) else {
                break;
            };
            let next = if target.is_absolute() {
                target
            } else {
                cur.parent().unwrap_or_else(|| Path::new("/")).join(target)
            };
            cur = lexical_clean(&next);
            if let Ok(canon) = std::fs::canonicalize(&cur) {
                cur = canon;
                break;
            }
        }
        cur
    };
    for part in tail.into_iter().rev() {
        base.push(part);
    }
    base.to_string_lossy().into_owned()
}

fn lexical_clean(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            c => out.push(c.as_os_str()),
        }
    }
    if out.as_os_str().is_empty() {
        PathBuf::from("/")
    } else {
        out
    }
}

/// True when `path` is `root` or a descendant of `root` on a segment boundary.
pub fn within(path: &str, root: &str) -> bool {
    if root.is_empty() || path.is_empty() {
        return false;
    }
    let p = real_path(path);
    let r = real_path(root);
    if p == r {
        return true;
    }
    let sep = std::path::MAIN_SEPARATOR;
    let r_trim = r.trim_end_matches(sep);
    p.starts_with(&format!("{r_trim}{sep}"))
}

pub fn extra_roots(cfg: Option<&DenyConfig>) -> Vec<String> {
    let mut out = Vec::new();
    if let Some(c) = cfg {
        for item in &c.deny_paths {
            let s = item.trim();
            if !s.is_empty() {
                out.push(s.to_string());
            }
        }
    }
    if let Ok(env) = std::env::var(ENV_DENY) {
        let sep = if cfg!(windows) { ';' } else { ':' };
        for item in env.split(sep) {
            let s = item.trim();
            if !s.is_empty() {
                out.push(s.to_string());
            }
        }
    }
    out
}

pub fn secret_files(cfg: Option<&DenyConfig>) -> Vec<String> {
    let mut out = Vec::new();
    if let Some(c) = cfg {
        if let Some(v) = c.git_token_file.as_deref() {
            if !v.trim().is_empty() {
                out.push(v.trim().to_string());
            }
        }
        if let Some(v) = c.env_file.as_deref() {
            if !v.trim().is_empty() {
                out.push(v.trim().to_string());
            }
        }
    }
    for name in ["STICK_GIT_TOKEN_FILE", "STICK_ENV_FILE"] {
        if let Ok(v) = std::env::var(name) {
            let t = v.trim();
            if !t.is_empty() {
                out.push(t.to_string());
            }
        }
    }
    if let Some(c) = cfg {
        if let Some(loaded) = c.loaded_from.as_deref() {
            let t = loaded.trim();
            if !t.is_empty() {
                out.push(t.to_string());
                let parent = Path::new(t).parent().unwrap_or_else(|| Path::new("."));
                out.push(parent.join("stick.env").to_string_lossy().into_owned());
            }
        }
    }
    out
}

pub fn secret_dirs(cfg: Option<&DenyConfig>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let home = real_path(&home_dir());
    let mut sources: Vec<String> = Vec::new();
    if let Some(c) = cfg {
        if let Some(v) = c.env_file.as_deref() {
            sources.push(v.to_string());
        }
        if let Some(v) = c.git_token_file.as_deref() {
            sources.push(v.to_string());
        }
    }
    for name in ["STICK_ENV_FILE", "STICK_GIT_TOKEN_FILE"] {
        if let Ok(v) = std::env::var(name) {
            sources.push(v);
        }
    }
    for value in sources {
        let v = value.trim();
        if v.is_empty() {
            continue;
        }
        let rv = real_path(v);
        let Some(parent) = Path::new(&rv).parent() else {
            continue;
        };
        let folder = real_path(&parent.to_string_lossy());
        if folder.is_empty() || folder == "/" {
            continue;
        }
        if within(&home, &folder) {
            continue;
        }
        if !out.contains(&folder) {
            out.push(folder);
        }
    }
    out
}

fn sentence(written: &str, why: &str) -> String {
    format!("denied: {written} {why}. No tool touches it, so nothing was read, run or changed.")
}

pub fn refuse(path: &str, cfg: Option<&DenyConfig>, data_root: Option<&str>) -> Option<String> {
    let raw = path.trim().trim_matches(|c| c == '"' || c == '\'');
    if raw.is_empty() {
        return None;
    }
    let real = real_path(raw);
    // The reason is about where the path leads, so when a link leads to some
    // other file the refusal names that one too.
    let other_name = Path::new(&real).file_name() != Path::new(raw).file_name();
    let shown = if other_name && Path::new(&pathutil::expanduser(raw)).is_symlink() {
        format!("{raw} (a link to {real})")
    } else {
        raw.to_string()
    };
    for secret in secret_files(cfg) {
        if real_path(&secret) == real {
            return Some(
                "I will not read that file. It holds the app's own credentials, and reading them is not something I do."
                    .to_string(),
            );
        }
    }
    let name = Path::new(&real)
        .file_name()
        .map(|s| s.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let data = match data_root {
        Some(d) if !d.is_empty() => real_path(d),
        _ => cfg
            .map(|c| c.data_dir.as_str())
            .filter(|s| !s.is_empty())
            .map(real_path)
            .unwrap_or_default(),
    };
    if !data.is_empty() {
        let backups = Path::new(&data).join("backups").to_string_lossy().into_owned();
        if within(&real, &backups) {
            return Some(sentence(&shown, "holds the app's own database backups"));
        }
        if real == data {
            return Some(sentence(&shown, "is the app's own data folder"));
        }
        // Writing the request is what starts the root update service, which
        // only his tap on the card may do.
        if ["update.request", "update.result", "update.before"]
            .iter()
            .any(|f| Path::new(&real) == Path::new(&data).join(f))
        {
            return Some(sentence(&shown, "is how the app updates itself, which he starts from the card"));
        }
        if within(&real, &data) {
            if let Some(why) = private_file_reason(&name) {
                return Some(sentence(&shown, why));
            }
            if DB_SUFFIX.iter().any(|suf| name.ends_with(suf)) {
                return Some(sentence(&shown, "is one of the app's own databases"));
            }
        }
    }
    let ssh_dir = Path::new(&home_dir()).join(".ssh").to_string_lossy().into_owned();
    if within(&real, &ssh_dir) {
        return Some(sentence(&shown, "is in ~/.ssh, where your private keys live"));
    }
    for folder in secret_dirs(cfg) {
        if within(&real, &folder) {
            return Some(sentence(&shown, "is in the folder the app keeps its keys in"));
        }
    }
    for extra in extra_roots(cfg) {
        if within(&real, &extra) {
            return Some(sentence(&shown, "is on the list of places your config denies"));
        }
    }
    None
}

fn candidates(token: &str) -> Vec<String> {
    let mut out = vec![token.to_string()];
    if token.contains('~') {
        out.push(pathutil::expanduser(token));
    }
    let home = home_dir();
    if token.contains("$HOME") {
        out.push(token.replace("$HOME", &home));
    }
    if token.contains("${HOME}") {
        out.push(token.replace("${HOME}", &home));
    }
    out
}

pub fn refuse_command(cmd: &str, cfg: Option<&DenyConfig>) -> Option<String> {
    if cmd.is_empty() {
        return None;
    }
    for tok in tokens_re().split(cmd) {
        if tok.is_empty() {
            continue;
        }
        for cand in candidates(tok) {
            if let Some(why) = refuse(&cand, cfg, None) {
                return Some(why);
            }
        }
    }
    None
}

pub fn check_call(name: &str, args: &Value, cfg: Option<&DenyConfig>) -> Option<String> {
    let obj = args.as_object()?;
    if name == "shell" {
        let cmd = obj.get("command").and_then(|v| v.as_str()).unwrap_or("");
        return refuse_command(cmd, cfg);
    }
    if !FILE_TOOLS.contains(&name) {
        return None;
    }
    for key in PATH_KEYS {
        let Some(value) = obj.get(*key) else {
            continue;
        };
        match value {
            Value::String(s) if !s.is_empty() => {
                if let Some(why) = refuse(s, cfg, None) {
                    return Some(why);
                }
            }
            Value::Array(items) => {
                for item in items {
                    if let Some(s) = item.as_str() {
                        if let Some(why) = refuse(s, cfg, None) {
                            return Some(why);
                        }
                    }
                }
            }
            _ => {}
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_refusal_names_the_file_that_was_tested_v42() {
        let dir = std::env::temp_dir().join(format!("stick-deny-link-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("data/backups")).unwrap();
        std::fs::write(dir.join("data/backups/old.db"), "x").unwrap();
        let link = dir.join("notes.txt");
        std::os::unix::fs::symlink(dir.join("data/backups/old.db"), &link).unwrap();
        let data = dir.join("data").to_string_lossy().into_owned();
        let said = refuse(&link.to_string_lossy(), None, Some(&data)).unwrap();
        assert!(said.contains("notes.txt (a link to ") && said.contains("old.db"), "{said}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn denies_ssh_data_private_files_and_allows_out_and_sibling() {
        let cfg = DenyConfig {
            data_dir: "/tmp/stick-deny-test-data".to_string(),
            deny_paths: vec!["/tmp/stick-deny-extra".to_string()],
            loaded_from: Some("/tmp/stick-cfg/config.yaml".to_string()),
            ..DenyConfig::default()
        };
        assert!(refuse("~/.ssh/id_rsa", Some(&cfg), None).unwrap().starts_with("denied:"));
        assert!(refuse_command("cat $HOME/.ssh/id_rsa", Some(&cfg)).is_some());
        assert!(refuse("/tmp/stick-deny-test-data/stick.db", Some(&cfg), None).is_some());
        assert!(refuse("/tmp/stick-deny-test-data/app_token", None, Some("/tmp/stick-deny-test-data")).is_some());
        assert!(refuse("/tmp/stick-deny-test-data/secrets.json", Some(&cfg), None).is_some());
        let mem_cfg = DenyConfig {
            data_dir: "/tmp/stick-deny-test-data".to_string(),
            ..DenyConfig::default()
        };
        assert!(refuse("/tmp/stick-deny-test-data/stick.env", Some(&mem_cfg), None)
            .unwrap()
            .contains("env file"));
        assert!(refuse("/tmp/stick-deny-test-data/out/notes.txt", Some(&cfg), None).is_none());
        assert!(refuse("/tmp/stick-deny-test-data2/notes.txt", Some(&cfg), None).is_none());
        assert!(refuse("/tmp/stick-deny-extra/secret.txt", Some(&cfg), None).is_some());
        assert!(refuse("/tmp/stick-cfg/stick.env", Some(&cfg), None).unwrap().starts_with("I will not read"));
        assert!(check_call("read_file", &json!({"path": "~/.ssh/id_rsa"}), Some(&cfg)).is_some());
        assert!(check_call("shell", &json!({"command": "cp /tmp/stick-cfg/config.yaml /tmp/x"}), Some(&cfg)).is_some());
    }
}
