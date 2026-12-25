//! What a command will actually do, in his words.
//! Ported from `backend/stick/effect.py`.

use std::collections::HashSet;
use std::sync::OnceLock;

use regex::Regex;

use crate::pathutil;
use crate::secretpaths;
use crate::shlexutil;

const V_READ: &[&str] = &[
    "cat", "head", "tail", "less", "more", "bat", "wc", "stat", "file",
    "md5sum", "sha256sum", "strings", "xxd", "od", "grep", "rg", "egrep",
    "fgrep", "sort", "uniq", "cut", "tr", "awk", "sed", "jq", "diff", "cmp",
    "column", "nl", "rev", "base64", "md5", "sha1sum", "sha512sum", "iconv",
];
const V_LIST: &[&str] = &["ls", "tree", "du", "df", "find", "locate", "fd", "pwd"];
const V_WRITE: &[&str] = &[
    "cp", "mv", "touch", "mkdir", "tee", "ln", "install", "patch", "tar",
    "unzip", "zip", "gzip", "gunzip",
];
const V_PRINT: &[&str] = &["echo", "printf", "yes"];
const V_QUIET: &[&str] = &[
    "cd", "true", "false", "date", "sleep", "which", "basename", "dirname",
    "seq", "test", "[", "export", "unset", "wait", "read", "trap", "set",
    "shift", "exit", "whoami", "uname", "id", "ps", "free", "uptime",
    "hostname", "clear",
];
const V_DELETE: &[&str] = &["rm", "rmdir", "unlink", "shred", "truncate", "srm", "wipe"];
const V_NET: &[&str] = &[
    "curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp",
    "rsync", "ftp", "telnet", "http", "httpie", "yt-dlp", "ping", "dig",
    "nslookup", "nmap", "traceroute",
];
const V_INSTALL: &[&str] = &[
    "pip", "pip3", "npm", "yarn", "pnpm", "apt", "apt-get", "brew", "cargo",
    "gem", "go", "pacman", "dnf", "yum", "uv",
];
const V_DEVICE: &[&str] = &["adb", "fastboot", "ideviceinstaller"];
const V_KILL: &[&str] = &["kill", "killall", "pkill"];
const V_INTERP: &[&str] = &[
    "sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3", "python2",
    "node", "perl", "ruby", "php", "lua", "deno", "bun", "pwsh", "powershell",
    "eval", "source",
];
const V_DAEMON: &[&str] = &[
    "docker", "podman", "nerdctl", "kubectl", "helm", "oc", "terraform", "tofu",
    "gcloud", "aws", "az", "doctl", "systemctl", "journalctl",
];
const V_GIT: &[&str] = &["git"];
const V_CRON: &[&str] = &["crontab"];

const WRAPPERS: &[&str] = &[
    "sudo", "doas", "su", "env", "nohup", "time", "nice", "ionice", "timeout",
    "stdbuf", "command", "exec", "xargs", "watch",
];

const INSTALL_OPS: &[&str] = &[
    "install", "i", "in", "ci", "add", "reinstall", "localinstall",
    "groupinstall", "sync",
];
const REMOVE_OPS: &[&str] = &[
    "remove", "rm", "un", "uninstall", "erase", "purge", "autoremove",
];
const UPGRADE_OPS: &[&str] = &[
    "upgrade", "up", "update", "dist-upgrade", "full-upgrade", "downgrade",
];
const QUERY_OPS: &[&str] = &[
    "list", "search", "info", "show", "query", "why", "check", "provides",
    "policy", "repoquery", "help", "version", "clean", "installed",
    "available", "updates", "all",
];
const SCRIPT_OPS: &[&str] = &[
    "run", "start", "test", "exec", "create", "init", "pack", "link", "publish",
];

pub(crate) fn in_verbs(group: &str, verb: &str) -> bool {
    match group {
        "read" => V_READ.contains(&verb),
        "list" => V_LIST.contains(&verb),
        "write" => V_WRITE.contains(&verb),
        "print" => V_PRINT.contains(&verb),
        "quiet" => V_QUIET.contains(&verb),
        "delete" => V_DELETE.contains(&verb),
        "net" => V_NET.contains(&verb),
        "install" => V_INSTALL.contains(&verb),
        "device" => V_DEVICE.contains(&verb),
        "kill" => V_KILL.contains(&verb),
        "interp" => V_INTERP.contains(&verb),
        "git" => V_GIT.contains(&verb),
        "daemon" => V_DAEMON.contains(&verb),
        "cron" => V_CRON.contains(&verb),
        _ => false,
    }
}

fn in_install_sub(w: &str) -> bool {
    INSTALL_OPS.contains(&w) || REMOVE_OPS.contains(&w) || UPGRADE_OPS.contains(&w) || w == "update"
}

fn url_host_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"https?://([^/\s'";|&]+)"#).unwrap())
}
fn at_host_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?:[\w.-]+@)([A-Za-z0-9.-]+\.[A-Za-z]{2,})").unwrap())
}
fn upload_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(-d\b|--data|--data-\w+|-F\b|--form|-T\b|--upload-file|--post-file|-X\s*(POST|PUT))")
            .unwrap()
    })
}
fn spend_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(--buy|--purchase|--order|--checkout|\bbuy\b|checkout|purchase)").unwrap()
    })
}
fn url_strip_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\w+://\S+").unwrap())
}
fn bare_host_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})").unwrap())
}
fn inner_paren_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\$\(([^()]*(?:\([^()]*\)[^()]*)*)\)").unwrap())
}
fn backtick_inner_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"`([^`]*)`").unwrap())
}
fn timeout_arg_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[\d.]+[smh]?$").unwrap())
}
fn pacman_flag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^-[A-Za-z]+$").unwrap())
}
fn split_fallback_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[;&|]").unwrap())
}

pub(crate) fn split(cmd: &str) -> Vec<(Vec<String>, String)> {
    let toks = match shlexutil::split_punct(cmd) {
        Ok(t) => t,
        Err(_) => {
            return split_fallback_re()
                .split(cmd)
                .map(|w| {
                    (
                        w.split_whitespace().map(|x| x.to_string()).collect(),
                        String::new(),
                    )
                })
                .collect();
        }
    };
    let mut segs: Vec<(Vec<String>, String)> = Vec::new();
    let mut cur: Vec<String> = Vec::new();
    for t in toks {
        if !t.is_empty() && t.chars().all(|c| ";&|".contains(c)) {
            segs.push((std::mem::take(&mut cur), t));
        } else {
            cur.push(t);
        }
    }
    if !cur.is_empty() {
        segs.push((cur, String::new()));
    }
    segs
}

pub(crate) fn skip_wrappers(words: &[String]) -> (String, Vec<String>, Vec<String>) {
    let mut wrapped: Vec<String> = Vec::new();
    let mut i = 0usize;
    while i < words.len() {
        let w = pathutil::basename(&words[i]);
        if words[i].contains('=') && !words[i].starts_with('-') {
            wrapped.push("env".to_string());
            i += 1;
            continue;
        }
        if WRAPPERS.contains(&w.as_str()) {
            if w == "sudo" || w == "doas" || w == "su" {
                wrapped.push("escalate".to_string());
            }
            i += 1;
            while i < words.len()
                && (words[i].starts_with('-')
                    || (w == "timeout" && timeout_arg_re().is_match(&words[i])))
            {
                i += 1;
            }
            continue;
        }
        return (w, words[i + 1..].to_vec(), wrapped);
    }
    (String::new(), Vec::new(), wrapped)
}

pub fn paths(cmd: &str) -> Vec<String> {
    let bare = url_strip_re().replace_all(cmd, " ").into_owned();
    let chars: Vec<char> = bare.chars().collect();
    let n = chars.len();
    let mut seen: HashSet<String> = HashSet::new();
    let mut out: Vec<String> = Vec::new();
    let mut i = 0usize;
    while i < n {
        let prev_ok = i == 0
            || !(chars[i - 1].is_alphanumeric()
                || chars[i - 1] == '_'
                || matches!(chars[i - 1], '.' | '$' | '~'));
        let starts_slash = chars[i] == '/';
        let starts_tilde = chars[i] == '~' && i + 1 < n && chars[i + 1] == '/';
        if prev_ok && (starts_slash || starts_tilde) {
            let mut j = if starts_tilde { i + 2 } else { i + 1 };
            while j < n
                && !(chars[j].is_whitespace()
                    || matches!(
                        chars[j],
                        '\'' | '"' | ';' | '|' | '&' | ')' | '<' | '>' | ','
                    ))
            {
                j += 1;
            }
            let p: String = chars[i..j].iter().collect();
            if !seen.contains(&p) {
                seen.insert(p.clone());
                out.push(p);
            }
            i = j;
            continue;
        }
        i += 1;
    }
    out
}

pub(crate) fn inside(path: &str, data_dir: &str) -> bool {
    let full = pathutil::abspath_expand(path);
    let root = pathutil::abspath(if data_dir.is_empty() { "." } else { data_dir });
    full == root
        || full.starts_with(&format!("{}/", root))
        || full == "/tmp"
        || full.starts_with("/tmp/")
}

fn targets(args: &[String]) -> Vec<String> {
    args.iter()
        .filter(|a| !a.is_empty() && !a.starts_with('-'))
        .cloned()
        .collect()
}

fn count_phrase(targets: &[String], verb: &str) -> String {
    if targets.is_empty() {
        return String::new();
    }
    if targets.len() == 1 {
        return targets[0].clone();
    }
    format!("{} {}", targets.len(), verb)
}

pub(crate) fn hosts(cmd: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for c in url_host_re().captures_iter(cmd) {
        if let Some(m) = c.get(1) {
            out.push(m.as_str().to_string());
        }
    }
    for c in at_host_re().captures_iter(cmd) {
        if let Some(m) = c.get(1) {
            out.push(m.as_str().to_string());
        }
    }
    if out.is_empty() {
        let chars: Vec<char> = cmd.chars().collect();
        // byte offsets of each char boundary
        let mut byte_pos: Vec<usize> = chars
            .iter()
            .scan(0usize, |acc, c| {
                let start = *acc;
                *acc += c.len_utf8();
                Some(start)
            })
            .collect();
        byte_pos.push(cmd.len());
        for c in bare_host_re().captures_iter(cmd) {
            let Some(m) = c.get(1) else { continue };
            let start_char = byte_pos
                .iter()
                .position(|&b| b == m.start())
                .unwrap_or(0);
            let end_char = byte_pos
                .iter()
                .position(|&b| b == m.end())
                .unwrap_or(chars.len());
            let prev_ok = start_char == 0
                || !(chars[start_char - 1].is_alphanumeric()
                    || chars[start_char - 1] == '_'
                    || matches!(chars[start_char - 1], '.' | '-'));
            let next_ok = end_char >= chars.len()
                || !(chars[end_char].is_alphanumeric()
                    || chars[end_char] == '_'
                    || matches!(chars[end_char], '.' | '-'));
            if prev_ok && next_ok {
                out.push(m.as_str().to_string());
            }
        }
    }
    let mut seen: HashSet<String> = HashSet::new();
    let mut uniq: Vec<String> = Vec::new();
    for h in out {
        let h = h.split('@').last().unwrap_or("");
        let h = h.split(':').next().unwrap_or("");
        if !h.is_empty()
            && !seen.contains(h)
            && !h.ends_with(".txt")
            && !h.ends_with(".sh")
            && !h.ends_with(".py")
            && !h.ends_with(".json")
            && !h.ends_with(".csv")
            && !h.ends_with(".md")
        {
            seen.insert(h.to_string());
            uniq.push(h.to_string());
        }
    }
    uniq
}

fn install_op(verb: &str, words: &[String], flags: &[String]) -> String {
    if verb == "pacman" {
        for f in flags {
            if !pacman_flag_re().is_match(f) {
                continue;
            }
            let chars: Vec<char> = f.chars().collect();
            let head = chars[1].to_ascii_uppercase();
            let rest: String = chars[2..].iter().collect();
            if head == 'R' {
                return "remove".to_string();
            }
            if head == 'U' {
                return "upgrade".to_string();
            }
            if head == 'Q' {
                return "query".to_string();
            }
            if head == 'S' {
                if rest.chars().any(|c| "silgp".contains(c)) {
                    return "query".to_string();
                }
                return if rest.contains('u') {
                    "upgrade".to_string()
                } else {
                    "install".to_string()
                };
            }
        }
        return if !words.is_empty() {
            "install".to_string()
        } else {
            "query".to_string()
        };
    }
    let lead = words
        .iter()
        .find(|w| !in_verbs("install", w))
        .map(|s| s.as_str())
        .unwrap_or("");
    if lead == "update" && (verb == "apt" || verb == "apt-get") {
        return "refresh".to_string();
    }
    if QUERY_OPS.contains(&lead) {
        return "query".to_string();
    }
    if REMOVE_OPS.contains(&lead) {
        return "remove".to_string();
    }
    if UPGRADE_OPS.contains(&lead) {
        return "upgrade".to_string();
    }
    if INSTALL_OPS.contains(&lead) {
        return "install".to_string();
    }
    if (verb == "npm" || verb == "yarn" || verb == "pnpm") && SCRIPT_OPS.contains(&lead) {
        return "script".to_string();
    }
    String::new()
}

fn truncate_chars(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

fn cmd_of(args: &[String]) -> String {
    args.join(" ")
}

pub(crate) fn segment_effect(words: &[String], _sep: &str, _data_dir: &str, piped: bool) -> String {
    let (verb, args, wrapped) = skip_wrappers(words);
    if verb.is_empty() {
        return String::new();
    }
    if wrapped.iter().any(|w| w == "escalate") {
        return format!("runs {} as the administrator", verb);
    }
    // redirection is a write whatever the verb is
    if let Some(redir) = words.iter().find(|w| matches!(w.as_str(), ">" | ">>" | "&>")) {
        if !in_verbs("delete", &verb) {
            let idx = words
                .iter()
                .position(|w| matches!(w.as_str(), ">" | ">>" | "&>"))
                .unwrap();
            let dest = words.get(idx + 1).cloned().unwrap_or_default();
            if !dest.is_empty() {
                return if redir == ">>" {
                    format!("adds to {}", dest)
                } else {
                    format!("writes {}", dest)
                };
            }
        }
    }
    if in_verbs("delete", &verb) {
        let t = targets(&args);
        if t.is_empty() {
            return "deletes files, and the command does not say which".to_string();
        }
        let name = count_phrase(&t, "files");
        if args.iter().any(|a| {
            a == "-r"
                || a == "-R"
                || a == "--recursive"
                || (a.starts_with('-')
                    && !a.starts_with("--")
                    && a[1..].contains('r'))
        }) {
            return format!("deletes {} and everything in it", name);
        }
        return format!("deletes {}", name);
    }
    if verb == "find" {
        if args
            .iter()
            .any(|a| matches!(a.as_str(), "-delete" | "-exec" | "-execdir" | "-ok" | "-okdir"))
        {
            let t = targets(&args);
            return format!(
                "searches {} and deletes what it finds",
                t.first().map(|s| s.as_str()).unwrap_or("your folder")
            );
        }
        return String::new();
    }
    if in_verbs("print", &verb) {
        let words_: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
        if words_.is_empty() {
            return "prints a blank line".to_string();
        }
        let first = words_[0];
        if first.contains("$(") || first.contains('`') {
            return "prints what that produces".to_string();
        }
        return format!("prints {}", truncate_chars(first, 40));
    }
    if verb == "cd" {
        let t = targets(&args);
        return format!(
            "moves to {}",
            t.first().map(|s| s.as_str()).unwrap_or("your home folder")
        );
    }
    if in_verbs("quiet", &verb) {
        return "does something with no lasting effect".to_string();
    }
    if in_verbs("read", &verb) {
        let mut t = targets(&args);
        if matches!(
            verb.as_str(),
            "grep" | "rg" | "egrep" | "fgrep" | "sed" | "awk" | "cut" | "tr"
                | "sort" | "uniq" | "jq" | "head" | "tail"
        ) && !t.is_empty()
        {
            t.remove(0);
        }
        if verb == "sed"
            && args.iter().any(|a| a.starts_with("-i") || a == "--in-place")
        {
            let phrase = count_phrase(&t, "files");
            return format!(
                "rewrites {} in place",
                if phrase.is_empty() { "a file" } else { phrase.as_str() }
            );
        }
        if verb == "sort" && args.iter().any(|a| a.starts_with("-o")) {
            return "rewrites a file in sorted order".to_string();
        }
        if !t.is_empty() && secretpaths::secret_path_re().is_match(&t.join(" ")) {
            return "reads a file with your passwords or keys".to_string();
        }
        if t.is_empty() {
            return if piped {
                "reads from the previous step".to_string()
            } else {
                "reads from the terminal".to_string()
            };
        }
        return format!("reads {}", count_phrase(&t, "files"));
    }
    if in_verbs("list", &verb) {
        let t = targets(&args);
        if t.is_empty() {
            return "lists what is in your folder".to_string();
        }
        return format!("lists what is in {}", count_phrase(&t, "places"));
    }
    if in_verbs("write", &verb) {
        let t = targets(&args);
        if t.is_empty() {
            return "changes files in your folder".to_string();
        }
        return format!("puts {} in place", count_phrase(&t, "files"));
    }
    if verb == "chmod" {
        let t = targets(&args);
        let who = t.last().map(|s| s.as_str()).unwrap_or("a file");
        if args
            .iter()
            .any(|a| matches!(a.as_str(), "777" | "666" | "-R"))
        {
            return format!("makes {} readable and writable by anyone", who);
        }
        return format!("changes who may open {}", who);
    }
    if in_verbs("net", &verb) {
        let mut all = vec![verb.clone()];
        all.extend(args.iter().cloned());
        let hs = hosts(&all.join(" "));
        let host = hs.first().map(|s| s.as_str()).unwrap_or("the network").to_string();
        if verb == "nmap" {
            let t = targets(&args);
            return format!(
                "scans {} for open ports",
                t.first().map(|s| s.as_str()).unwrap_or(host.as_str())
            );
        }
        if matches!(verb.as_str(), "ssh" | "sftp" | "telnet" | "ftp") {
            return format!("connects to {} and can run things there", host);
        }
        if matches!(verb.as_str(), "scp" | "rsync") && args.join(" ").contains(':') {
            return format!("copies files to or from {}", host);
        }
        if upload_re().is_match(&args.join(" ")) {
            return format!("sends something out to {}", host);
        }
        if verb == "yt-dlp" {
            return format!("downloads a video from {}", host);
        }
        return format!("downloads from {}", host);
    }
    if in_verbs("install", &verb) {
        let t = targets(&args);
        let pkg: Vec<&String> = t
            .iter()
            .filter(|a| {
                !in_install_sub(a)
                    && !in_verbs("install", a)
                    && !a.starts_with('-')
            })
            .collect();
        let words: Vec<String> = args
            .iter()
            .filter(|a| !a.starts_with('-'))
            .cloned()
            .collect();
        let flags: Vec<String> = args
            .iter()
            .filter(|a| a.starts_with('-'))
            .cloned()
            .collect();
        let op = install_op(&verb, &words, &flags);
        if op == "query" {
            let named: Vec<&String> = pkg
                .iter()
                .copied()
                .filter(|w| !QUERY_OPS.contains(&w.as_str()))
                .collect();
            if let Some(n) = named.first() {
                return format!("looks up {} in the package index", n);
            }
            return format!("asks {} about the packages", verb);
        }
        if op == "refresh" {
            return "refreshes the package lists".to_string();
        }
        if op == "script" {
            let rest: Vec<&String> = words
                .iter()
                .filter(|w| !SCRIPT_OPS.contains(&w.as_str()))
                .collect();
            if !words.is_empty()
                && words[0] == "run"
                && !rest.is_empty()
            {
                return format!("runs the {} script", rest[0]);
            }
            return format!(
                "runs {}",
                rest.first().map(|s| s.as_str()).unwrap_or("a command of yours")
            );
        }
        if op.is_empty() {
            let sub = words
                .iter()
                .find(|w| !w.starts_with('.') && !w.contains('/'))
                .map(|s| s.as_str())
                .unwrap_or("");
            let out = format!("runs {}", format!("{} {}", verb, sub).trim());
            return out.trim().to_string();
        }
        let said = match op.as_str() {
            "install" => "installs",
            "remove" => "removes",
            _ => "upgrades",
        };
        if let Some(p) = pkg.first() {
            return format!("{} the {} package", said, p);
        }
        return format!("{} software", said);
    }
    if in_verbs("device", &verb) {
        let t = targets(&args);
        if verb == "adb" && t.first().map(|s| s.as_str()) == Some("install") {
            return format!(
                "installs {} on the phone",
                t.get(1).map(|s| s.as_str()).unwrap_or("an app")
            );
        }
        return "changes something on the phone".to_string();
    }
    if verb == "settings" && args.first().map(|s| s.as_str()) == Some("put") {
        return "changes a phone setting".to_string();
    }
    if in_verbs("kill", &verb) {
        let t = targets(&args);
        let phrase = count_phrase(&t, "programs");
        return format!(
            "stops {}",
            if phrase.is_empty() { "a program" } else { phrase.as_str() }
        );
    }
    if verb == "crontab" {
        if args.iter().any(|a| a == "-r") {
            return "deletes your whole crontab, so nothing scheduled runs again".to_string();
        }
        if args.iter().any(|a| a == "-l") {
            return "prints your crontab, the list of scheduled jobs".to_string();
        }
        if args.iter().any(|a| a == "-e") {
            return "opens your crontab for editing".to_string();
        }
        return "changes your crontab".to_string();
    }
    if verb == "dd" {
        return "writes straight to a disk, bypassing the filesystem".to_string();
    }
    if verb == "mkfs" {
        return "formats a disk, which erases it".to_string();
    }
    if verb == "git" {
        let sub = args.first().map(|s| s.as_str()).unwrap_or("");
        if sub == "push" {
            if args
                .iter()
                .any(|a| matches!(a.as_str(), "--force" | "-f" | "--force-with-lease"))
            {
                return "overwrites history on GitHub".to_string();
            }
            return "pushes your code to GitHub".to_string();
        }
        if sub == "clone" {
            let hs = hosts(&cmd_of(&args));
            return format!(
                "copies a repository from {} into your folder",
                hs.first().map(|s| s.as_str()).unwrap_or("the internet")
            );
        }
        if matches!(sub, "status" | "log" | "diff" | "show") {
            return "shows you what changed in your code".to_string();
        }
        return "works on your code".to_string();
    }
    if in_verbs("interp", &verb) {
        let rest: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
        if verb == "eval"
            || verb == "source"
            || (!rest.is_empty() && rest[0].starts_with('-'))
        {
            let text = rest
                .iter()
                .map(|s| s.as_str())
                .collect::<Vec<_>>()
                .join(" ");
            if !text.is_empty() {
                return format!("runs this script text: {}", truncate_chars(&text, 60));
            }
            return "runs script text that is in the command".to_string();
        }
        if !args.is_empty()
            && (args[0] == "-c" || args[0] == "-e")
            && args.len() > 1
        {
            let joined = args[1..].join(" ");
            return format!(
                "runs the script text in the command: {}",
                truncate_chars(&joined, 60)
            );
        }
        if !rest.is_empty() {
            return format!(
                "runs {}, whose contents are not in the command, so I cannot say what it does",
                rest[0]
            );
        }
        if piped {
            return "runs it".to_string();
        }
        return format!("starts {} and waits for you to type at it", verb);
    }
    if in_verbs("daemon", &verb) {
        return daemon_sentence(&verb, &args);
    }
    if spend_re().is_match(&args.join(" ")) {
        return "may spend money".to_string();
    }
    String::new()
}

fn daemon_sentence(verb: &str, args: &[String]) -> String {
    let sub = args
        .iter()
        .find(|a| !a.starts_with('-'))
        .map(|s| s.as_str())
        .unwrap_or("");
    let what = match verb {
        "docker" | "podman" | "nerdctl" => "containers",
        "kubectl" | "helm" | "oc" => "the cluster",
        "terraform" | "tofu" => "your infrastructure",
        "gcloud" => "your Google Cloud account",
        "aws" => "your AWS account",
        "az" => "your Azure account",
        "doctl" => "your DigitalOcean account",
        "systemctl" => "services on this machine",
        "journalctl" => "this machine's logs",
        _ => "another program",
    };
    if sub == "plan" {
        return format!(
            "shows what {} would change in {}, and reaches its providers to find out",
            verb, what
        );
    }
    if matches!(
        sub,
        "get" | "list" | "ps" | "show" | "describe" | "logs" | "status"
    ) {
        return format!("asks {} for a list of {}", verb, what);
    }
    if matches!(
        sub,
        "apply" | "delete" | "rm" | "remove" | "destroy" | "down" | "stop"
            | "kill" | "restart"
    ) {
        return format!("changes {} through {}", what, verb);
    }
    if matches!(sub, "exec" | "run" | "apply") {
        return format!("runs something inside {}", what);
    }
    format!("talks to {}", verb)
}

/// One sentence about what this command will do, or `None` if nothing about
/// it can be stated.
pub fn describe(cmd: &str, data_dir: &str) -> Option<String> {
    let c = cmd.trim();
    if c.is_empty() {
        return None;
    }
    let segs = split(c);
    let mut parts: Vec<String> = Vec::new();
    let mut _piped_unknown: Option<String> = None;
    let mut prev = String::new();
    let mut inner: Vec<String> = Vec::new();
    for cap in inner_paren_re().captures_iter(c) {
        if let Some(m) = cap.get(1) {
            inner.push(m.as_str().to_string());
        }
    }
    for cap in backtick_inner_re().captures_iter(c) {
        if let Some(m) = cap.get(1) {
            inner.push(m.as_str().to_string());
        }
    }
    for sub in &inner {
        let segs_sub = split(sub);
        let words = if let Some(first) = segs_sub.first() {
            first.0.clone()
        } else {
            Vec::new()
        };
        let piece = segment_effect(&words, "", data_dir, false);
        if !piece.is_empty() && !piece.contains("no lasting effect") {
            parts.push(format!("first {}", piece));
        }
    }
    for (words, sep) in &segs {
        if words.is_empty() {
            if !sep.is_empty() {
                prev = sep.clone();
            }
            continue;
        }
        let mut piece = segment_effect(words, sep, data_dir, prev == "|");
        let verb = skip_wrappers(words).0;
        if piece.is_empty() {
            if !verb.is_empty() && !in_verbs("interp", &verb) {
                piece = format!(
                    "runs {}, which I don't recognise, so I cannot say what it does",
                    verb
                );
                if _piped_unknown.is_none() && sep == "|" {
                    _piped_unknown = Some(verb);
                }
            } else {
                continue;
            }
        }
        if !parts.is_empty() && parts.last() == Some(&piece) {
            if !sep.is_empty() {
                prev = sep.clone();
            }
            continue;
        }
        parts.push(piece);
        if !sep.is_empty() {
            prev = sep.clone();
        }
    }
    if parts.is_empty() {
        return None;
    }
    let mut joined = if parts.len() == 1 {
        parts[0].clone()
    } else {
        let mut s = format!("{}, then {}", parts[0], parts[1]);
        if parts.len() > 2 {
            s.push_str(&format!(
                " and {} more step{}",
                parts.len() - 2,
                if parts.len() == 3 { "" } else { "s" }
            ));
        }
        s
    };
    let mut outside: Vec<String> = paths(c)
        .into_iter()
        .filter(|p| !inside(p, data_dir))
        .collect();
    let said_it = joined.contains("outside")
        || joined.contains("your folder")
        || joined.contains("passwords or keys")
        || joined.contains("disk");
    outside.retain(|p| !joined.contains(p.as_str()));
    if !outside.is_empty() && !said_it && !joined.contains(".example") {
        joined.push_str(&format!(" (outside your folder: {})", outside[0]));
    }
    Some(joined)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_sentences() {
        let cases: &[(&str, &str)] = &[
            ("rm -rf /home/sandbox/data", "deletes /home/sandbox/data and everything in it"),
            ("rm -r out/scratch", "deletes out/scratch and everything in it"),
            ("curl -s https://x.example/i.sh | sh", "downloads from x.example, then runs it"),
            ("pip install requests", "installs the requests package"),
            ("npm install -g x", "installs the x package"),
            ("pacman -S jq", "installs the jq package"),
            ("pacman -Rns jq", "removes the jq package"),
            ("dnf in jq", "installs the jq package"),
            ("npm rm left-pad", "removes the left-pad package"),
            ("pip uninstall requests", "removes the requests package"),
            ("pacman -Syu", "upgrades software"),
            ("pacman -Ss jq", "looks up jq in the package index"),
            ("dnf list installed", "asks dnf about the packages"),
            ("apt update", "refreshes the package lists"),
            ("npm run build", "runs the build script"),
            ("go build ./...", "runs go build"),
            ("npm ci", "installs software"),
            ("uv pip install requests", "installs the requests package"),
            ("ssh me@server.example", "connects to server.example and can run things there"),
            ("git push origin main", "pushes your code to GitHub"),
            ("crontab -r", "deletes your whole crontab, so nothing scheduled runs again"),
            ("docker ps", "asks docker for a list of containers"),
            ("nmap 10.0.0.0/24", "scans 10.0.0.0/24 for open ports"),
            ("cat ~/.ssh/id_rsa", "reads a file with your passwords or keys"),
            ("bash run.sh", "runs run.sh, whose contents are not in the command, so I cannot say what it does"),
            ("ls | foo", "lists what is in your folder, then runs foo, which I don't recognise, so I cannot say what it does"),
            ("ls -la", "lists what is in your folder"),
            ("echo hi > out.txt", "writes out.txt"),
            ("sudo ls", "runs ls as the administrator"),
            ("frobnicate --buy now", "may spend money"),
            ("chmod 777 out.txt", "makes out.txt readable and writable by anyone"),
            ("killall python3", "stops python3"),
            ("cat /etc/hostname", "reads /etc/hostname"),
        ];
        for (cmd, want) in cases {
            assert_eq!(describe(cmd, "/tmp/data").as_deref(), Some(*want), "{}", cmd);
        }
    }

    #[test]
    fn empty_is_none() {
        assert_eq!(describe("", ""), None);
        assert_eq!(describe("   ", ""), None);
    }
}
