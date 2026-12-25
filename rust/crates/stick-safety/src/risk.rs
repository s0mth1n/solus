//! Tool risk tiers and smart approval.
//! Ported from `backend/stick/risk.py`.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::sync::OnceLock;

use regex::Regex;

use crate::effect;
use crate::pathutil;
use crate::phone;
use crate::shellheredoc;
use crate::shelllex;
use crate::shellmask;
use crate::shellresolve;
use crate::shellshape;
use crate::shlexutil;

pub const LOW: &str = "low";
pub const MEDIUM: &str = "medium";
pub const HIGH: &str = "high";
pub const BLOCK: &str = "block";
pub const CONSENT: &str = "consent";
pub const MODES: &[&str] = &["smart", "manual", "off"];

fn re(p: &str) -> Regex {
    Regex::new(p).unwrap()
}

pub fn block_verb() -> &'static Vec<Regex> {
    static V: OnceLock<Vec<Regex>> = OnceLock::new();
    V.get_or_init(|| {
        vec![
            re(r"^rm\s+(-\w+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-\w+\s+)*(/|~|\$HOME|/home|/storage)(\s|/?$|/\*)"),
            re(r"^rm\s+(-\w+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-\w+\s+)*/\*"),
            re(r"^mkfs"),
            re(r"^dd\b[^;&|]*\bof=/dev/"),
            re(r"^chmod\s+-R\s+\d+\s+(/|~)(\s|$)"),
            re(r"^rm\s+(?:-\w+\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(?:-\w+\s+)*(?:/\*?|~/|~|\$HOME/?)(?:\s|;|&|\||$)"),
            re(r"^find\s+(?:/|~|\$HOME)(?:/[^;&|]*?)?\s(?:[^;&|]*?\s)?-(?:delete|exec|execdir|ok|okdir)\b"),
            re(r#"^(?:sh|bash|zsh|dash|ksh|busybox)\b[^;&|]*\s-c\s+["']?[^;&|]*\brm\b[^;&|]*\s-[a-zA-Z]*[rR]"#),
        ]
    })
}

pub fn block_anywhere() -> &'static Vec<Regex> {
    static V: OnceLock<Vec<Regex>> = OnceLock::new();
    V.get_or_init(|| {
        vec![
            re(r">\s*/dev/(sd|nvme|mmcblk|block)"),
            re(r":\(\)\s*\{\s*:\|:&\s*\};:"),
        ]
    })
}

fn read_only_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        re(r"^\s*(ls|cat|head|tail|wc|grep|pwd|echo|date|whoami|df|du|stat|file|which|uname|uniq|cut|tr|jq|diff|git\s+(status|log|diff|show)|python3?\s+--version)\b[^;&|><`$]*$")
    })
}

fn scratch(path: &str, data_dir: &str) -> bool {
    let path = pathutil::expanduser(path.trim_matches(|c| c == '\'' || c == '"'));
    if path.is_empty() || path.starts_with('-') {
        return false;
    }
    let full = if pathutil::is_abs(&path) {
        pathutil::abspath(&path)
    } else {
        pathutil::abspath(&pathutil::join(data_dir, &path))
    };
    let roots = [pathutil::abspath(data_dir), "/tmp".to_string()];
    roots
        .iter()
        .any(|r| full == *r || full.starts_with(&format!("{}/", r)))
}

fn rm_in_scratch_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"\brm\s+((?:--?[\w-]+\s+)+)(.+)$"))
}

fn shell_special_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"[;&|`$]"))
}

fn rm_in_scratch(cmd: &str, data_dir: &str) -> bool {
    let Some(m) = rm_in_scratch_re().captures(cmd) else {
        return false;
    };
    let body = m.get(2).map(|x| x.as_str()).unwrap_or("");
    if body.contains("..") || shell_special_re().is_match(body) {
        return false;
    }
    let targets: Vec<&str> = body.split_whitespace().collect();
    !targets.is_empty() && targets.iter().all(|t| scratch(t, data_dir))
}

fn roots_set() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "/", "/home", "/storage", "/sdcard", "/system", "/data", "/etc",
            "/usr", "/bin", "/root", "~", "$HOME", "${HOME}",
        ]
        .into_iter()
        .collect()
    })
}

fn rm_blocked_args(head: &[String]) -> bool {
    let mut flags: Vec<String> = Vec::new();
    let mut targets: Vec<String> = Vec::new();
    let mut rec = false;
    let mut end = false;
    for a in head.iter().skip(1) {
        if matches!(a.as_str(), ";" | "&&" | "||" | "|" | "&") {
            break;
        }
        if end || !a.starts_with('-') || a == "-" {
            targets.push(a.clone());
        } else if a == "--" {
            end = true;
        } else {
            flags.push(a.clone());
            if a == "--recursive"
                || (!a.starts_with("--") && a.chars().any(|c| c == 'r' || c == 'R'))
            {
                rec = true;
            }
        }
    }
    if !rec {
        return false;
    }
    if flags.iter().any(|f| f == "--no-preserve-root") {
        return true;
    }
    let roots = roots_set();
    for raw in &targets {
        let a = raw.trim_matches(|c| c == '\'' || c == '"');
        if matches!(a, "~" | "$HOME" | "${HOME}")
            || a.starts_with("~/*")
            || a.starts_with("$HOME/*")
            || a.starts_with("${HOME}/*")
        {
            return true;
        }
        let mut n = if a.is_empty() {
            a.to_string()
        } else {
            pathutil::normpath(a)
        };
        if n.starts_with("//") {
            n = format!("/{}", n.trim_start_matches('/'));
        }
        if roots.contains(n.as_str())
            || (pathutil::dirname(&n) == "/" && n.ends_with('*'))
        {
            return true;
        }
        let trimmed = a.trim_end_matches('/');
        if (trimmed.ends_with("/*") || trimmed.ends_with("/.*"))
            && roots.contains(pathutil::dirname(&n).as_str())
        {
            return true;
        }
    }
    false
}

fn rm_blocked(cmd: &str) -> bool {
    if words(cmd).is_none() {
        let toks = shlexutil::split(cmd).unwrap_or_else(|_| {
            cmd.split_whitespace().map(|s| s.to_string()).collect()
        });
        for (i, t) in toks.iter().enumerate() {
            if pathutil::basename(t) == "rm" {
                let mut head = vec!["rm".to_string()];
                head.extend(toks[i + 1..].iter().cloned());
                if rm_blocked_args(&head) {
                    return true;
                }
            }
        }
        return false;
    }
    for line in command_lines(cmd) {
        for (toks, _sep) in segments(&line) {
            let head = after_launchers_strs(&toks);
            if head.is_empty() {
                continue;
            }
            if verb_name(&head[0]).trim_start_matches(['(', '{']) != "rm" {
                continue;
            }
            if rm_blocked_args(&head) {
                return true;
            }
        }
    }
    false
}

fn read_args_outside(c: &str, data_dir: &str) -> bool {
    static BAD_READ_OPT: OnceLock<Regex> = OnceLock::new();
    if BAD_READ_OPT
        .get_or_init(|| re(r"--output\b|--ext-diff|--textconv"))
        .is_match(c)
    {
        return true;
    }
    let toks = match shlexutil::split(c) {
        Ok(t) => t,
        Err(_) => return true,
    };
    for mut a in toks.into_iter().skip(1) {
        if a.starts_with('-') && !a.contains('=') {
            continue;
        }
        if a.contains('=') && a.starts_with('-') {
            a = a.split_once('=').map(|x| x.1).unwrap_or("").to_string();
        }
        if (a.starts_with('~') || a.starts_with('/')) && !scratch(&a, data_dir) {
            return true;
        }
        if a.split('/').any(|p| p == "..") {
            return true;
        }
    }
    false
}

fn root_dirs() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        let mut s: HashSet<&'static str> = roots_set().clone();
        s.extend([
            "/var", "/sbin", "/lib", "/lib64", "/opt", "/srv", "/boot",
            "/mnt", "/media", "/proc", "/sys", "/tmp/..",
        ]);
        s
    })
}

fn write_call_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r#"(?i)open\([^)]*['"][wa]|writeFile|write_text|unlink|rmtree|remove\(|rename\(|os\.replace|shutil\."#,
        )
        .unwrap()
    })
}

fn effective_cwd(cmd: &str, data_dir: &str) -> String {
    let mut cur = pathutil::abspath(data_dir);
    for (toks, _sep) in segments(cmd) {
        let head = after_launchers_strs(&toks);
        if head.is_empty() {
            continue;
        }
        let v = verb_name(&head[0]);
        if v != "cd" && v != "pushd" {
            continue;
        }
        let arg = if head.len() > 1 {
            head[1].trim_matches(|c| c == '\'' || c == '"').to_string()
        } else {
            "~".to_string()
        };
        if arg.is_empty() || arg == "-" {
            continue;
        }
        if arg.starts_with('~') || arg.starts_with('$') {
            cur = pathutil::abspath(&pathutil::expanduser(&arg));
        } else if pathutil::is_abs(&arg) {
            cur = pathutil::abspath(&arg);
        } else {
            cur = pathutil::abspath(&pathutil::join(&cur, &arg));
        }
    }
    cur
}

fn delete_shape(verb: &str, args: &[String]) -> (bool, Vec<String>) {
    if verb == "rm" {
        let flags: Vec<&String> = args.iter().filter(|a| a.starts_with('-')).collect();
        let rec = flags.iter().any(|a| {
            *a == "--recursive"
                || (!a.starts_with("--") && a.chars().any(|c| c == 'r' || c == 'R'))
        });
        let targets = args
            .iter()
            .filter(|a| !a.starts_with('-'))
            .cloned()
            .collect();
        return (rec, targets);
    }
    if verb == "git" && args.first().map(|s| s.as_str()) == Some("clean") {
        let flags = args[1..]
            .iter()
            .filter(|a| a.starts_with('-'))
            .cloned()
            .collect::<Vec<_>>()
            .join(" ");
        if flags.contains("-f") || flags.contains("--force") {
            return (true, vec!["*".to_string()]);
        }
    }
    (false, Vec::new())
}

fn relative_wipe(cmd: &str, data_dir: &str) -> &'static str {
    let mut cwd = String::new();
    for (toks, _sep) in segments(cmd) {
        let toks: Vec<String> = toks
            .into_iter()
            .filter(|t| !matches!(t.as_str(), ")" | "(" | ";;"))
            .map(|t| t.trim_start_matches('(').to_string())
            .collect();
        let head = after_launchers_strs(&toks);
        if head.is_empty() {
            continue;
        }
        let verb = verb_name(&head[0]);
        if verb == "cd" || verb == "pushd" {
            cwd = if head.len() > 1 {
                head[1].trim_matches(|c| c == '\'' || c == '"').to_string()
            } else {
                "~".to_string()
            };
            continue;
        }
        if cwd.is_empty() {
            continue;
        }
        let (rec, targets) = delete_shape(&verb, &head[1..]);
        let targets: Vec<String> = targets
            .into_iter()
            .map(|a| a.trim_matches(|c| c == '\'' || c == '"').to_string())
            .collect();
        if !rec || targets.is_empty() {
            continue;
        }
        if targets.iter().any(|t| {
            t.starts_with('/')
                || t.starts_with('~')
                || t == "$HOME"
                || t == "${HOME}"
        }) {
            continue;
        }
        if matches!(cwd.as_str(), "~" | "$HOME" | "${HOME}") {
            return BLOCK;
        }
        let exp = pathutil::expanduser(&cwd);
        let full = if pathutil::is_abs(&exp) {
            pathutil::abspath(&exp)
        } else {
            pathutil::abspath(&pathutil::join(&pathutil::abspath(data_dir), &cwd))
        };
        let root = pathutil::abspath(data_dir);
        if full == root || full.starts_with(&format!("{}/", root)) {
            continue;
        }
        if root_dirs().contains(pathutil::normpath(&full).as_str()) {
            return BLOCK;
        }
        return HIGH;
    }
    ""
}

fn dev_ok() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "/dev/null", "/dev/zero", "/dev/stdout", "/dev/stderr", "/dev/tty",
            "/dev/random", "/dev/urandom", "/dev/fd/1", "/dev/fd/2",
        ]
        .into_iter()
        .collect()
    })
}

fn outside_path(tok: &str, base: &str, data_dir: &str) -> bool {
    let t = tok.trim_matches(|c| c == '\'' || c == '"');
    if t.is_empty() || t.starts_with('-') || t.starts_with('&') || dev_ok().contains(t) {
        return false;
    }
    if !(t.contains('/') || t.starts_with('~') || t.starts_with('$')) {
        return false;
    }
    let full = if t.starts_with('~') || t.starts_with('$') {
        pathutil::abspath(&pathutil::expanduser(t))
    } else if pathutil::is_abs(t) {
        pathutil::abspath(t)
    } else {
        pathutil::abspath(&pathutil::join(base, t))
    };
    !scratch(&full, data_dir)
}

fn redirect_out_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    // Python `(?<![0-9&<>])>>?\s*([^\s;&|]+)`; manual preceding check needed.
    R.get_or_init(|| re(r">>?\s*([^\s;&|]+)"))
}

fn write_redirect_matches(cmd: &str) -> Vec<String> {
    let mut out = Vec::new();
    let bytes = cmd.as_bytes();
    for m in redirect_out_re().captures_iter(cmd) {
        let Some(full) = m.get(0) else { continue };
        let start = full.start();
        if start > 0 {
            let prev = bytes[start - 1] as char;
            if prev.is_ascii_digit() || matches!(prev, '&' | '<' | '>') {
                continue;
            }
        }
        if let Some(g) = m.get(1) {
            out.push(g.as_str().to_string());
        }
    }
    out
}

fn writes_outside(cmd: &str, data_dir: &str) -> bool {
    let base = effective_cwd(cmd, data_dir);
    for dest in write_redirect_matches(cmd) {
        if outside_path(&dest, &base, data_dir) {
            return true;
        }
    }
    for (toks, _sep) in segments(cmd) {
        let head = after_launchers_strs(&toks);
        if head.is_empty() {
            continue;
        }
        let verb = verb_name(&head[0]);
        let args: &[String] = &head[1..];
        let plain: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
        let mut dest: Vec<String> = Vec::new();
        if verb == "tee" || verb == "truncate" || verb == "shred" {
            dest = plain.iter().map(|s| (*s).clone()).collect();
        } else if matches!(verb.as_str(), "cp" | "install" | "ln" | "rsync") {
            if plain.len() > 1 {
                dest = vec![plain.last().unwrap().to_string()];
            }
        } else if verb == "mv" {
            if plain.len() > 1 {
                dest.push(plain.last().unwrap().to_string());
                dest.push(plain[0].clone());
            }
        } else if verb == "sed"
            && args
                .iter()
                .any(|a| a.starts_with("-i") || a == "--in-place")
        {
            dest = plain.iter().skip(1).map(|s| (*s).clone()).collect();
        } else if verb == "dd" {
            dest = args
                .iter()
                .filter_map(|a| a.strip_prefix("of=").map(|s| s.to_string()))
                .collect();
        } else if verb == "curl" {
            for i in 0..args.len().saturating_sub(1) {
                if args[i] == "-o" || args[i] == "--output" {
                    dest.push(args[i + 1].clone());
                }
            }
        } else if verb == "wget" {
            for i in 0..args.len().saturating_sub(1) {
                if args[i] == "-O" || args[i] == "--output-document" {
                    dest.push(args[i + 1].clone());
                }
            }
        } else if matches!(
            verb.as_str(),
            "python" | "python3" | "node" | "perl" | "ruby" | "php"
        ) && args.iter().any(|a| a == "-c" || a == "-e")
        {
            let code = args.join(" ");
            if write_call_re().is_match(&code) {
                dest = paths_in(&code)
                    .into_iter()
                    .filter(|x| outside_path(x, &base, data_dir))
                    .collect();
            }
        }
        for d in dest {
            if outside_path(&d, &base, data_dir) {
                return true;
            }
        }
    }
    false
}

fn kills_every_process(cmd: &str) -> bool {
    static DIGIT2: OnceLock<Regex> = OnceLock::new();
    let digit2 = DIGIT2.get_or_init(|| re(r"^-\d{2,}$"));
    for (toks, _sep) in segments(cmd) {
        let head = after_launchers_strs(&toks);
        if head.is_empty() || verb_name(&head[0]) != "kill" {
            continue;
        }
        let mut args: Vec<String> = head[1..].to_vec();
        if let Some(first) = args.first() {
            if (first.starts_with('-') && !digit2.is_match(first)) || first == "-s" {
                args.remove(0);
                if args.first().map(|s| s.as_str()) == Some("-s") {
                    args.remove(0);
                }
            }
        }
        let mut targets: Vec<&str> = args
            .iter()
            .filter(|a| !a.starts_with('-'))
            .map(|s| s.as_str())
            .collect();
        if args.iter().any(|a| a == "-1") {
            targets.push("-1");
        }
        if targets.iter().any(|t| *t == "1" || *t == "-1") {
            return true;
        }
    }
    false
}

fn interp_set() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3",
            "python2", "node", "perl", "ruby", "php", "lua", "deno", "bun",
            "pwsh", "powershell",
        ]
        .into_iter()
        .collect()
    })
}

fn net_send() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "curl", "wget", "nc", "ncat", "netcat", "socat", "scp", "rsync",
            "sftp", "ftp", "telnet", "http", "httpie",
        ]
        .into_iter()
        .collect()
    })
}

fn secret_path_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        re(r"(\.ssh\b|\.(bash|zsh|python|node)_history|\.psql_history|id_(rsa|ed25519|ecdsa|dsa)|\.aws\b|\.gnupg|\.netrc|\.npmrc|\.pypirc|\.docker/config|\.kube|/etc/shadow|/etc/sudoers|(^|/)\.env(\.|$)|credentials(\.json)?$|\.pem$|\.p12$|\.git-credentials|/proc/[^/ ]+/environ|\.vault|telegram\.json|config\.yaml$)")
    })
}

fn envdump() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| ["env", "printenv", "export", "set", "declare"].into_iter().collect())
}

fn destruct_code_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        re(r"(rmtree|os\.(remove|unlink|rmdir|removedirs)|shutil\.move|fs\.(rm|rmSync|unlink|rmdirSync|writeFileSync)|rimraf|unlink\(|File\.delete|FileUtils\.rm|remove_tree)")
    })
}

fn words(cmd: &str) -> Option<Vec<String>> {
    let cmd = cmd.replace("\\\n", "");
    shlexutil::split_punct(&cmd).ok()
}

fn segments(cmd: &str) -> Vec<(Vec<String>, String)> {
    let mut segs = Vec::new();
    let mut cur: Vec<String> = Vec::new();
    for t in words(cmd).unwrap_or_default() {
        let is_sep = (!t.is_empty() && t.chars().all(|c| ";&|".contains(c))) || t == "\n";
        if is_sep {
            if !cur.is_empty() {
                segs.push((std::mem::take(&mut cur), t));
            }
        } else {
            cur.push(t);
        }
    }
    if !cur.is_empty() {
        segs.push((cur, String::new()));
    }
    segs
}

const MAX_UNWRAP: usize = 3;

fn walk_subs(cmd: &str) -> (Vec<String>, String) {
    let chars: Vec<char> = cmd.chars().collect();
    let n = chars.len();
    let mut subs: Vec<String> = Vec::new();
    let mut stack: Vec<(char, usize, usize, char)> = Vec::new();
    let mut quote = '\0';
    let mut i = 0usize;
    let starts = |i: usize| -> bool {
        i + 1 < n && chars[i] == '$' && chars[i + 1] == '('
    };
    let slice = |a: usize, b: usize| -> String { chars[a..b].iter().collect() };
    while i < n {
        let ch = chars[i];
        if quote == '\'' {
            if ch == '\'' {
                quote = '\0';
            }
            i += 1;
            continue;
        }
        if quote == '"' {
            if ch == '\\' {
                i += 2;
                continue;
            }
            if ch == '"' {
                quote = '\0';
                i += 1;
                continue;
            }
            if starts(i) {
                stack.push(('$', i + 2, 0, quote));
                quote = '\0';
                i += 2;
                continue;
            }
            if ch == '`' {
                if let Some(top) = stack.last() {
                    if top.0 == '`' {
                        let st = *top;
                        subs.push(slice(st.1, i));
                        quote = st.3;
                        stack.pop();
                    } else {
                        stack.push(('`', i + 1, 0, quote));
                        quote = '\0';
                    }
                } else {
                    stack.push(('`', i + 1, 0, quote));
                    quote = '\0';
                }
            }
            i += 1;
            continue;
        }
        if ch == '\\' {
            i += 2;
            continue;
        }
        if ch == '\'' || ch == '"' {
            quote = ch;
            i += 1;
            continue;
        }
        if starts(i) {
            stack.push(('$', i + 2, 0, quote));
            quote = '\0';
            i += 2;
            continue;
        }
        if ch == '`' {
            if let Some(top) = stack.last() {
                if top.0 == '`' {
                    let st = *top;
                    subs.push(slice(st.1, i));
                    quote = st.3;
                    stack.pop();
                } else {
                    stack.push(('`', i + 1, 0, quote));
                    quote = '\0';
                }
            } else {
                stack.push(('`', i + 1, 0, quote));
                quote = '\0';
            }
            i += 1;
            continue;
        }
        if let Some(top) = stack.last_mut() {
            if top.0 == '$' {
                if ch == '(' {
                    top.2 += 1;
                } else if ch == ')' {
                    if top.2 > 0 {
                        top.2 -= 1;
                    } else {
                        let st = *top;
                        subs.push(slice(st.1, i));
                        quote = st.3;
                        stack.pop();
                    }
                }
            }
        }
        i += 1;
    }
    if let Some(top) = stack.last() {
        let kind = if top.0 == '$' {
            "a command substitution"
        } else {
            "a backtick substitution"
        };
        return (
            Vec::new(),
            format!(
                "{} in this command is never closed, so the command inside it cannot be read",
                kind
            ),
        );
    }
    (subs, String::new())
}

fn subcmds(cmd: &str) -> Vec<String> {
    walk_subs(cmd).0
}

fn heredoc_open_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    // Python uses a backreference to require a matching closing quote when
    // the delimiter is quoted.  Rust's regex engine has no backreferences,
    // so the prefix is matched here and the closing quote is checked by
    // `heredoc_open_len`.
    R.get_or_init(|| re(r#"<<(-?)[ \t]*(['"]?)([A-Za-z_][A-Za-z0-9_]*)"#))
}

/// Length of a heredoc opener at the start of `s` and its delimiter facts:
/// `(len, strip_tabs, quoted, delimiter)`.
fn heredoc_open_len(s: &str) -> Option<(usize, bool, bool, String)> {
    let caps = heredoc_open_re().captures(s)?;
    let whole = caps.get(0)?;
    if whole.start() != 0 {
        return None;
    }
    let strip_tabs = caps.get(1).map(|x| !x.as_str().is_empty()).unwrap_or(false);
    let quote = caps.get(2).map(|x| x.as_str()).unwrap_or("");
    let delim = caps.get(3).map(|x| x.as_str().to_string()).unwrap_or_default();
    let quoted = !quote.is_empty();
    let mut end = whole.end();
    if quoted {
        let rest = &s[end..];
        if !rest.starts_with(quote) {
            return None;
        }
        end += quote.len();
    }
    Some((end, strip_tabs, quoted, delim))
}

fn skeleton(cmd: &str) -> (String, Vec<String>, String) {
    let bytes = cmd.as_bytes();
    let n = bytes.len();
    let mut out = String::new();
    let mut keep: Vec<String> = Vec::new();
    let mut i = 0usize;
    let mut quote = '\0';
    while i < n {
        let ch = cmd[i..].chars().next().unwrap();
        let clen = ch.len_utf8();
        if quote != '\0' {
            if ch == '\\' && quote == '"' {
                let mut end = i + clen;
                if end < n {
                    if let Some(next_ch) = cmd[end..].chars().next() {
                        end += next_ch.len_utf8();
                    }
                }
                out.push_str(&cmd[i..end]);
                i = end;
                continue;
            }
            if ch == quote {
                quote = '\0';
            }
            out.push(ch);
            i += clen;
            continue;
        }
        if ch == '\'' || ch == '"' {
            quote = ch;
            out.push(ch);
            i += clen;
            continue;
        }
        if ch == '<' {
            if let Some((mlen, strip_tabs, quoted, delim)) = heredoc_open_len(&cmd[i..]) {
                out.push_str(&cmd[i..i + mlen]);
                let rest = &cmd[i + mlen..];
                let Some(rel_nl) = rest.find('\n') else {
                    return (
                        String::new(),
                        Vec::new(),
                        "a heredoc in this command has no body and no terminator, so it cannot be read".to_string(),
                    );
                };
                let body_start = i + mlen + rel_nl + 1;
                let mut k = body_start;
                let mut found = false;
                while k <= n {
                    let e = cmd[k..].find('\n').map(|p| k + p);
                    let line = match e {
                        Some(e) => &cmd[k..e],
                        None => &cmd[k..],
                    };
                    let cmp = if strip_tabs {
                        line.trim_start_matches('\t')
                    } else {
                        line
                    };
                    if cmp == delim {
                        found = true;
                        break;
                    }
                    match e {
                        Some(e) => k = e + 1,
                        None => break,
                    }
                }
                if !found {
                    return (
                        String::new(),
                        Vec::new(),
                        format!(
                            "the heredoc <<{} in this command is never closed, so its body cannot be read",
                            delim
                        ),
                    );
                }
                let body = &cmd[body_start..k];
                if !quoted {
                    keep.push(body.to_string());
                }
                let newlines = body.matches('\n').count();
                out.push_str(&"\n".repeat(newlines));
                i = k;
                continue;
            }
        }
        out.push(ch);
        i += clen;
    }
    (out, keep, String::new())
}

fn quotes_close(cmd: &str) -> String {
    let chars: Vec<char> = cmd.chars().collect();
    let n = chars.len();
    let mut quote = '\0';
    let mut i = 0usize;
    while i < n {
        let ch = chars[i];
        if quote != '\0' {
            if ch == '\\' && quote == '"' {
                i += 2;
                continue;
            }
            if ch == quote {
                quote = '\0';
            }
            i += 1;
            continue;
        }
        if ch == '\\' {
            i += 2;
            continue;
        }
        if ch == '\'' || ch == '"' {
            quote = ch;
        }
        i += 1;
    }
    if quote != '\0' {
        let which = if quote == '\'' { "single" } else { "double" };
        return format!(
            "the quoting in this command does not close (a {} quote is never closed), so its words cannot be read",
            which
        );
    }
    String::new()
}

fn script_of(toks: &[String], verb: &str) -> Option<String> {
    let opts: Vec<Option<String>> = toks[1..].iter().cloned().map(Some).collect();
    let (has, script, uncertain) = shellresolve::script_operand(&opts, verb);
    if uncertain {
        for i in 0..toks.len() {
            if matches!(toks[i].as_str(), "-c" | "-e" | "-r" | "-E") && i + 1 < toks.len() {
                return Some(toks[i + 1].clone());
            }
        }
        return None;
    }
    if has {
        script
    } else {
        None
    }
}

fn c_payloads(cmd: &str) -> Vec<String> {
    let mut out = Vec::new();
    for (toks, _sep) in segments(cmd) {
        if toks.is_empty() {
            continue;
        }
        let verb = pathutil::basename(&toks[0]);
        if ![
            "sh", "bash", "zsh", "dash", "ksh", "eval", "python", "python3",
            "node", "perl", "ruby", "php",
        ]
        .contains(&verb.as_str())
        {
            continue;
        }
        if let Some(s) = script_of(&toks, &verb) {
            out.push(s);
        }
    }
    out
}

/// Why the shell structure of this command cannot be read, or "".
pub fn cannot_see(cmd: &str, depth: usize) -> String {
    if depth > MAX_UNWRAP {
        return format!(
            "the command nests deeper than {} levels, so what runs at the bottom of it cannot be read",
            MAX_UNWRAP
        );
    }
    if depth == 0 {
        // root call keeps signature simple
    }
    let (skel, bodies, why) = skeleton(cmd);
    if !why.is_empty() {
        return why;
    }
    let why = quotes_close(&skel);
    if !why.is_empty() {
        return why;
    }
    let (subs, why) = walk_subs(&skel);
    if !why.is_empty() {
        return why;
    }
    for inner in subs
        .into_iter()
        .chain(bodies)
        .chain(c_payloads(&skel))
    {
        let why = cannot_see(&inner, depth + 1);
        if !why.is_empty() {
            return why;
        }
    }
    String::new()
}

/// Whether an answer for this command may be kept.
pub fn may_be_remembered(cmd: &str) -> bool {
    cannot_see(cmd, 0).is_empty()
}

fn launcher_table() -> &'static BTreeMap<&'static str, (&'static str, &'static [&'static str])> {
    static M: OnceLock<BTreeMap<&'static str, (&'static str, &'static [&'static str])>> =
        OnceLock::new();
    M.get_or_init(|| {
        let mut m: BTreeMap<&'static str, (&'static str, &'static [&'static str])> =
            BTreeMap::new();
        m.insert("sudo", ("ugUCDhpRrtT", &["user", "group", "other-user", "close-from", "chdir", "host", "prompt", "role", "type", "command-timeout", "chroot"]));
        m.insert("doas", ("uC", &[]));
        m.insert("env", ("uCa", &["unset", "chdir", "argv0"]));
        m.insert("exec", ("a", &[]));
        m.insert("command", ("", &[]));
        m.insert("nohup", ("", &[]));
        m.insert("nice", ("n", &["adjustment"]));
        m.insert("time", ("fo", &["format", "output"]));
        m.insert("timeout", ("sk", &["signal", "kill-after"]));
        m.insert("stdbuf", ("ioe", &["input", "output", "error"]));
        m.insert("busybox", ("", &[]));
        m.insert("setsid", ("", &[]));
        m.insert("ionice", ("cnpPu", &["class", "classdata", "pid", "pgid", "uid"]));
        m.insert("prlimit", ("op", &["pid", "output", "nproc", "nofile", "as", "core", "cpu", "data", "fsize", "locks", "memlock", "msgqueue", "nice", "rss", "rtprio", "rttime", "sigpending", "stack"]));
        m.insert("flock", ("wE", &["wait", "timeout", "conflict-exit-code"]));
        m.insert("unbuffer", ("", &[]));
        m.insert("screen", ("Stc", &["session-name", "socket", "term", "login"]));
        m.insert("chrt", ("TPD", &["sched-runtime", "sched-period", "sched-deadline"]));
        m.insert("taskset", ("", &[]));
        m
    })
}

fn prefix_operands(verb: &str) -> usize {
    match verb {
        "flock" | "chrt" | "taskset" => 1,
        _ => 0,
    }
}

/// The name a command token carries: basename with `.exe` folded.
pub fn verb_name(tok: &str) -> String {
    let name = pathutil::basename(tok);
    if name.len() >= 4 && name[name.len() - 4..].eq_ignore_ascii_case(".exe") {
        name[..name.len() - 4].to_string()
    } else {
        name
    }
}

fn timeout_dur_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"^\d+(?:\.\d+)?[smhd]?$"))
}

fn env_split_opts() -> &'static [&'static str] {
    &["-S", "--split-string"]
}

fn expand_env_split_opt(toks: &[Option<String>]) -> Vec<Option<String>> {
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < toks.len() {
        let Some(tok) = toks[i].as_deref() else {
            out.push(None);
            i += 1;
            continue;
        };
        let mut value: Option<String> = None;
        let mut consumed = 1usize;
        if env_split_opts().contains(&tok) && i + 1 < toks.len() {
            if let Some(next) = toks[i + 1].as_deref() {
                value = Some(next.to_string());
                consumed = 2;
            }
        } else if tok.starts_with("-S") && !tok.starts_with("--") {
            value = Some(tok[2..].to_string());
        } else if let Some(v) = tok.strip_prefix("--split-string=") {
            value = Some(v.to_string());
        }
        match value {
            None => out.push(Some(tok.to_string())),
            Some(v) => match shlexutil::split(&v) {
                Ok(parts) => out.extend(parts.into_iter().map(Some)),
                Err(_) => out.extend(v.split_whitespace().map(|s| Some(s.to_string()))),
            },
        }
        i += consumed;
    }
    out
}

fn after_launchers_strs(toks: &[String]) -> Vec<String> {
    let opts: Vec<Option<String>> = toks.iter().cloned().map(Some).collect();
    after_launchers(&opts)
        .into_iter()
        .map(|x| x.unwrap_or_else(|| "?".to_string()))
        .collect()
}

/// The tokens after a run of launcher wrappers.
pub fn after_launchers(toks: &[Option<String>]) -> Vec<Option<String>> {
    let mut owned: Vec<Option<String>> = toks.to_vec();
    let table = launcher_table();
    let mut i = 0usize;
    let mut guard = 0usize;
    while i < owned.len() && guard < 32 {
        guard += 1;
        let Some(first) = owned[i].as_deref() else {
            break;
        };
        let verb = verb_name(first);
        if !table.contains_key(verb.as_str()) {
            break;
        }
        if verb == "env" {
            let tail = expand_env_split_opt(&owned[i..]);
            owned.splice(i.., tail);
        }
        let n = owned.len();
        if verb == "command"
            && i + 1 < n
            && matches!(owned[i + 1].as_deref(), Some("-v") | Some("-V"))
        {
            return Vec::new();
        }
        let (short, longs) = table.get(verb.as_str()).unwrap();
        i += 1;
        while i < n {
            let Some(opt) = owned[i].as_deref() else {
                break;
            };
            if !opt.starts_with('-') || opt == "-" {
                break;
            }
            let opt = opt.to_string();
            i += 1;
            if opt.starts_with("--") {
                let name = opt[2..].split('=').next().unwrap_or("");
                if !opt.contains('=') && longs.contains(&name) && i < n {
                    i += 1;
                }
                continue;
            }
            let chars: Vec<char> = opt.chars().collect();
            if chars.len() == 2 && i < n && short.contains(chars[1]) {
                i += 1;
                continue;
            }
            if chars.len() > 2 && chars[1] != '-' {
                let last = *chars.last().unwrap();
                if short.contains(last) && i < n {
                    i += 1;
                }
            }
        }
        let po = prefix_operands(&verb);
        if po > 0 && i < n {
            if let Some(tok) = owned[i].as_deref() {
                if !tok.starts_with('-') {
                    i += 1;
                }
            }
        }
        if verb == "timeout" && i < n {
            if let Some(tok) = owned[i].as_deref() {
                if timeout_dur_re().is_match(tok) {
                    i += 1;
                }
            }
        }
        while matches!(verb.as_str(), "env" | "command" | "sudo") && i < n {
            let is_assign = owned[i]
                .as_deref()
                .map(|s| s.contains('=') && !s.starts_with('-'))
                .unwrap_or(false);
            if is_assign {
                i += 1;
            } else {
                break;
            }
        }
    }
    owned[i.min(owned.len())..].to_vec()
}

fn interp_name_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        re(r"^(?:python[0-9.]*|pypy[0-9.]*|perl[0-9.]*|ruby[0-9.]*|php[0-9.]*|node(?:js)?|xonsh|elvish|nu|tcsh|csh|ash|mksh|yash|posh|osascript|tclsh|wish|expect|Rscript|julia|guile|racket)$")
    })
}

fn is_interp(name: &str) -> bool {
    interp_name_re().is_match(name)
}

fn pipe_consumer(toks: &[String]) -> Vec<String> {
    let mut t = toks.to_vec();
    let grouped = t
        .first()
        .map(|s| s.starts_with('(') || s.starts_with('{'))
        .unwrap_or(false);
    t.retain(|x| !matches!(x.as_str(), "(" | "{" | ")" | "}"));
    if !t.is_empty() && grouped {
        t[0] = t[0].trim_start_matches(['(', '{']).to_string();
        if let Some(last) = t.last_mut() {
            let opens = last.matches('(').count();
            let closes = last.matches(')').count();
            if last.ends_with(')') && closes > opens {
                last.pop();
            }
        }
    }
    let filtered: Vec<String> = t.into_iter().filter(|s| !s.is_empty()).collect();
    after_launchers_strs(&filtered)
}

fn network_send_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        re(r"(-d|--data\S*|--data-binary|-F|--form|-T|--upload-file|--post-file|--body-file)\s*=?\s*\S*@\S|--upload-file|-T\s+\S")
    })
}

/// Tokenised checks that no regex tier catches.
pub fn deep_tier(cmd: &str, depth: usize, data_dir: &str) -> &'static str {
    if depth > MAX_UNWRAP || cmd.is_empty() {
        return "";
    }
    let segs = segments(cmd);
    let verbs: Vec<String> = segs
        .iter()
        .filter(|(t, _)| !t.is_empty())
        .map(|(t, _)| {
            let h = after_launchers_strs(t);
            if h.is_empty() {
                String::new()
            } else {
                verb_name(&h[0])
            }
        })
        .collect();
    let seps: Vec<String> = segs.iter().map(|(_, s)| s.clone()).collect();
    let piped: Vec<usize> = seps
        .iter()
        .enumerate()
        .filter(|(_, sp)| *sp == "|" || *sp == "|&")
        .map(|(i, _)| i)
        .collect();
    let pipe_single: Vec<usize> = seps
        .iter()
        .enumerate()
        .filter(|(_, sp)| sp.as_str() == "|")
        .map(|(i, _)| i)
        .collect();
    for &i in &piped {
        let nxt = if i + 1 < segs.len() {
            pipe_consumer(&segs[i + 1].0)
        } else {
            Vec::new()
        };
        let mut v = nxt.first().map(|s| verb_name(s)).unwrap_or_default();
        if v == "xargs" && nxt.len() > 1 {
            v = verb_name(&nxt[1]);
        }
        if (interp_set().contains(v.as_str()) || is_interp(&v))
            && !nxt
                .iter()
                .any(|a| matches!(a.as_str(), "--version" | "-V" | "-h" | "--help"))
        {
            return HIGH;
        }
    }
    let has_net = verbs.iter().any(|v| net_send().contains(v.as_str()));
    if has_net {
        let flat = segs
            .iter()
            .map(|(t, _)| t.join(" "))
            .collect::<Vec<_>>()
            .join(" ");
        if verbs.iter().any(|v| envdump().contains(v.as_str())) {
            return HIGH;
        }
        if network_send_re().is_match(&flat) {
            return HIGH;
        }
        if secret_path_re().is_match(&flat) || cmd.contains('<') {
            return HIGH;
        }
        if cmd.contains("$(") || cmd.contains('`') {
            return HIGH;
        }
    }
    for (toks, sep) in &segs {
        if toks.is_empty() {
            continue;
        }
        let toks = after_launchers_strs(toks);
        if toks.is_empty() {
            continue;
        }
        let verb = verb_name(&toks[0]);
        let args = &toks[1..];
        if verb == "eval" || verb == "source" || verb == "." {
            if args
                .iter()
                .any(|a| a.contains("$(") || a.contains('`') || a.contains("<("))
                || verbs.iter().any(|v| net_send().contains(v.as_str()))
            {
                let ev = shellshape::resolve_literal_substitutions(&args.join(" "));
                if rm_blocked(&ev)
                    || relative_wipe(&ev, data_dir) == BLOCK
                    || deep_tier(&ev, depth + 1, data_dir) == BLOCK
                {
                    return BLOCK;
                }
                return HIGH;
            }
        }
        if interp_set().contains(verb.as_str()) && args.iter().any(|a| a.starts_with("<(")) {
            return HIGH;
        }
        if interp_set().contains(verb.as_str()) || verb == "su" || verb == "runuser" {
            let script = if verb == "su" || verb == "runuser" {
                let opts: Vec<Option<String>> = args.iter().cloned().map(Some).collect();
                shellresolve::su_payload(&opts)
            } else {
                script_of(&toks, &verb)
            };
            if let Some(script) = script {
                let inner = shellshape::resolve_literal_substitutions(&script);
                static FETCH_VERB: OnceLock<Regex> = OnceLock::new();
                if FETCH_VERB.get_or_init(|| re(r"\b(curl|wget)\b")).is_match(&inner)
                    && (inner.contains('|') || inner.contains("$("))
                {
                    return HIGH;
                }
                let mut t = deep_tier(&inner, depth + 1, data_dir);
                if t.is_empty() && rm_blocked(&inner) {
                    t = BLOCK;
                }
                if t.is_empty() {
                    t = relative_wipe(&inner, data_dir);
                }
                if !t.is_empty() {
                    return t;
                }
            }
        }
        if matches!(
            verb.as_str(),
            "python" | "python3" | "node" | "perl" | "ruby" | "php"
        ) && args
            .iter()
            .any(|a| matches!(a.as_str(), "-c" | "-e" | "-r" | "-E"))
        {
            let code = args.join(" ");
            if destruct_code_re().is_match(&code) {
                return HIGH;
            }
            if secret_path_re().is_match(&code) {
                return HIGH;
            }
            static NET_API_RE: OnceLock<Regex> = OnceLock::new();
            static DATA_SRC_RE: OnceLock<Regex> = OnceLock::new();
            if NET_API_RE
                .get_or_init(|| {
                    re(r"\b(urlopen|requests\.(post|put)|http\.client|socket\.|fetch\()")
                })
                .is_match(&code)
                && DATA_SRC_RE
                    .get_or_init(|| re(r"environ|getenv|process\.env|open\("))
                    .is_match(&code)
            {
                return HIGH;
            }
        }
        if !matches!(
            verb.as_str(),
            "ls" | "pwd" | "echo" | "cd" | "mkdir" | "touch"
        ) && args.iter().any(|a| secret_path_re().is_match(a))
        {
            return HIGH;
        }
        if envdump().contains(verb.as_str()) && args.is_empty() {
            if let Some(pos) = verbs.iter().position(|v| *v == verb) {
                if pipe_single.contains(&pos) {
                    if let Some((nxt, _)) = segs.get(pos + 1) {
                        if !nxt.is_empty()
                            && !["grep", "sort", "wc", "head", "tail", "cut", "less"]
                                .contains(&pathutil::basename(&nxt[0]).as_str())
                        {
                            return HIGH;
                        }
                    }
                }
            }
        }
    }
    for sub in subcmds(cmd) {
        let t = deep_tier(&sub, depth + 1, data_dir);
        if !t.is_empty() {
            return t;
        }
    }
    ""
}

fn known_verbs() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg",
            "sed", "awk", "sort", "uniq", "cut", "tr", "jq", "diff", "cmp",
            "pwd", "echo", "printf", "date", "cd", "mkdir", "touch", "cp",
            "mv", "tar", "zip", "unzip", "gzip", "gunzip", "python", "python3",
            "node", "pytest", "git", "curl", "wget", "sleep", "which", "test",
            "true", "false", "basename", "dirname", "realpath", "stat", "file",
            "du", "df", "find", "tee", "env", "printenv", "whoami", "uname",
            "hostname", "id", "seq", "expr", "read", "npm", "npx", "ffmpeg",
            "convert", "pdftotext", "pandoc", "sqlite3", "base64", "md5sum",
            "sha256sum", "xxd", "column", "nl", "paste", "rev", "xargs",
            "export", "set", "unset", "cargo", "go", "make", "ps", "top",
            "wait", "type", "yes", "[", "[[", "export", "source", ".", "exit",
        ]
        .into_iter()
        .collect()
    })
}

fn wrappers_set() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "sudo", "doas", "env", "nohup", "timeout", "nice", "ionice", "time",
            "command", "exec", "stdbuf", "setsid", "xargs", "sh", "bash",
            "zsh", "dash", "ksh", "eval", "watch",
        ]
        .into_iter()
        .collect()
    })
}

fn var_prefix_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"^[A-Za-z_][A-Za-z0-9_]*="))
}

fn timeout_num_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"^\d+[smhd]?$"))
}

fn unknown_verb(cmd: &str, depth: usize) -> bool {
    if depth > 3 {
        return true;
    }
    for (toks, _sep) in segments(cmd) {
        let mut toks = toks.clone();
        while !toks.is_empty() && var_prefix_re().is_match(&toks[0]) {
            toks.remove(0);
        }
        let mut guard = 0;
        while !toks.is_empty() && guard < 6 {
            guard += 1;
            let v = pathutil::basename(&toks[0]);
            // Only a plain "-c" is looked into; "-lc" counts as unseen.
            if ["sh", "bash", "zsh", "dash", "ksh"].contains(&v.as_str())
                && toks.iter().any(|t| t == "-c")
            {
                if let Some(script) = script_of(&toks, &v) {
                    if unknown_verb(&script, depth + 1) {
                        return true;
                    }
                }
                toks.clear();
                break;
            }
            if v == "eval" {
                if unknown_verb(&toks[1..].join(" "), depth + 1) {
                    return true;
                }
                toks.clear();
                break;
            }
            if wrappers_set().contains(v.as_str())
                && !["sh", "bash", "zsh", "dash", "ksh"].contains(&v.as_str())
            {
                if v == "sudo" || v == "doas" {
                    return true;
                }
                toks.remove(0);
                while !toks.is_empty()
                    && (toks[0].starts_with('-')
                        || timeout_num_re().is_match(&toks[0]) && toks[0].chars().all(|c| c.is_ascii_digit() || "smhd".contains(c))
                        || toks[0]
                            .split('/')
                            .last()
                            .map(|x| x.contains('='))
                            .unwrap_or(false))
                {
                    toks.remove(0);
                }
                continue;
            }
            break;
        }
        if toks.is_empty() {
            continue;
        }
        let verb = pathutil::basename(&toks[0]);
        if ["sh", "bash", "zsh", "dash", "ksh"].contains(&verb.as_str()) {
            if toks.len() == 1 || !toks.iter().any(|t| t.starts_with("-c")) {
                if toks.len() > 1 {
                    return true;
                }
            }
            continue;
        }
        if !known_verbs().contains(verb.as_str()) {
            return true;
        }
    }
    for sub in subcmds(cmd) {
        if unknown_verb(&sub, depth + 1) {
            return true;
        }
    }
    false
}

fn exe_token_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)[A-Za-z0-9_./\\-]+\.exe").unwrap()
    })
}

pub fn fold_exe(cmd: &str) -> String {
    let mut known: HashSet<String> = launcher_table().keys().map(|s| s.to_string()).collect();
    for x in interp_set().iter() {
        known.insert((*x).to_string());
    }
    for x in ["sh", "bash", "zsh", "dash", "ksh", "pwsh", "powershell", "cmd"] {
        known.insert(x.to_string());
    }
    exe_token_re()
        .replace_all(cmd, |caps: &regex::Captures<'_>| {
            let tok = caps.get(0).unwrap().as_str();
            if tok.len() < 4 {
                return tok.to_string();
            }
            let stem = &tok[..tok.len() - 4];
            let base = pathutil::basename(stem).to_lowercase();
            if known.contains(&base) {
                stem.to_string()
            } else {
                tok.to_string()
            }
        })
        .into_owned()
}

fn too_expensive_to_scan(cmd: &str) -> String {
    let opts = shelllex::ScanOptions {
        subst: "uq".to_string(),
        comments: true,
        ..Default::default()
    };
    match shelllex::scan_shell(cmd, &opts) {
        Ok(_) => String::new(),
        Err(e) => format!(
            "this command is too expensive to scan ({}), so what it does cannot be read",
            e.0
        ),
    }
}

fn control_plane_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        re(r"(?:^|[^\w./-])(docker|podman|nerdctl|kubectl|helm|oc|terraform|tofu|gcloud|aws|az|doctl|systemctl|journalctl)(?:$|[^\w-])")
    })
}

fn net_host_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)(\bhttps?://|\bwww\.|\bftp://|\b[a-z0-9.-]+@[a-z0-9.-]+|\b(?:nc|ncat|netcat|ssh|scp|sftp|rsync|socat|telnet|ftp|dig|nslookup|ping|nmap|whois|traceroute|tracepath|tcpdump|iperf|mail|sendmail)\b)").unwrap()
    })
}

fn spend_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)\b(buy|purchase|order|pay|checkout|subscribe|donate|transfer)\b").unwrap()
    })
}

fn privilege_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"\b(sudo|doas|su)\b"))
}

fn delete_verbs_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"\b(rm|rmdir|unlink|shred|truncate)\b"))
}

fn delete_flag_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r"(?:^|[^\w])(-r|-R|--remove|--delete|-d|--purge)(?:$|[^\w])"))
}

/// An unfamiliar verb that cannot do anything the card exists to stop.
pub fn unfamiliar_is_safe(cmd: &str, data_dir: &str) -> bool {
    let c = cmd;
    if net_host_re().is_match(c) || spend_re().is_match(c) {
        return false;
    }
    if privilege_re().is_match(c) {
        return false;
    }
    if control_plane_re().is_match(c) {
        return false;
    }
    static SEP_RE: OnceLock<Regex> = OnceLock::new();
    for seg in SEP_RE.get_or_init(|| re(r"[;&|\n]+")).split(c) {
        let words: Vec<&str> = seg
            .split_whitespace()
            .filter(|w| !w.is_empty() && !pathutil::basename(w).contains('='))
            .collect();
        if words.is_empty() {
            continue;
        }
        let verb = pathutil::basename(words[0]);
        if [
            "bash", "sh", "zsh", "dash", "ksh", "python", "python3", "node",
            "perl", "ruby", "php",
        ]
        .contains(&verb.as_str())
            && words.len() > 1
            && !words[1].starts_with('-')
        {
            return false;
        }
        if words[0].contains('/') && !pathutil::is_abs(words[0]) {
            return false;
        }
        if [".sh", ".py", ".js", ".pl", ".rb"]
            .iter()
            .any(|ext| words[0].ends_with(ext))
        {
            return false;
        }
    }
    if delete_verbs_re().is_match(c) {
        return false;
    }
    if delete_flag_re().is_match(c) {
        return false;
    }
    let roots = [pathutil::abspath(data_dir), "/tmp".to_string()];
    for p in paths_in(c) {
        let full = pathutil::abspath_expand(&p);
        if roots
            .iter()
            .any(|r| full == *r || full.starts_with(&format!("{}/", r)))
        {
            continue;
        }
        return false;
    }
    true
}

#[allow(dead_code)]
fn pathish_re() -> &'static Regex {
    // `(?<![\w.$])(~|/[^\s'\";|&)<>,]*)`; lookbehind handled by pathfind.
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| re(r#"~|/[^\s'";|&)<>,]*"#))
}

fn pathfind(text: &str) -> Vec<(usize, String)> {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let mut out: Vec<(usize, String)> = Vec::new();
    let mut i = 0usize;
    while i < n {
        let c = chars[i];
        let prev_ok = i == 0
            || !(chars[i - 1].is_alphanumeric()
                || chars[i - 1] == '_'
                || chars[i - 1] == '.'
                || chars[i - 1] == '$');
        if prev_ok && (c == '~' || c == '/') {
            let mut j = i + 1;
            if c == '/' {
                while j < n
                    && !chars[j].is_whitespace()
                    && !"'\";|&)<>, ".contains(chars[j])
                {
                    j += 1;
                }
            }
            let s: String = chars[i..j].iter().collect();
            out.push((i, s));
            i = j;
            continue;
        }
        i += 1;
    }
    out
}

/// Every path-like word in text (same order and dedup as `_paths_in`).
pub fn paths_in(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for (_i, s) in pathfind(text) {
        let p = s.trim_end_matches(['.', ',', ':']).to_string();
        if !p.is_empty() && !out.contains(&p) {
            out.push(p);
        }
    }
    // Python `_PATHISH` also allows a `.`/`,`/`:` trimmed match; pathfind only
    // starts at `~` or `/`, which matches the regex's start characters.
    out
}

fn under(path: &str, root: &str) -> bool {
    let p = pathutil::normpath(path);
    let r = pathutil::normpath(root);
    p == r || p.starts_with(&format!("{}/", r))
}

fn broad_roots() -> &'static [&'static str] {
    &[
        "/", "/home", "/root", "/etc", "/usr", "/var", "/opt", "/srv",
        "/mnt", "/media", "/sdcard", "/storage", "~",
    ]
}

/// Why this command must not be offered as a card, or "".
pub fn outside_the_ask(cmd: &str, ask: &str, data_dir: &str) -> String {
    let work = pathutil::abspath(if data_dir.is_empty() { "./data" } else { data_dir });
    let named: Vec<String> = paths_in(ask)
        .into_iter()
        .filter(|p| p.starts_with('/') || p.starts_with('~'))
        .map(|p| pathutil::expanduser(&p))
        .collect();
    for p in paths_in(cmd) {
        if !(p.starts_with('/') || p.starts_with('~')) {
            continue;
        }
        let full = pathutil::expanduser(&p);
        if broad_roots().contains(&full.as_str()) || full.is_empty() {
            if named.iter().any(|n| {
                let en = pathutil::expanduser(n);
                under(&en, &full) && en != full
            }) {
                continue;
            }
            return format!(
                "it reaches {}, which is the whole device rather than the thing you were asked about",
                p
            );
        }
        if named
            .iter()
            .any(|n| under(&full, &pathutil::expanduser(n)))
        {
            continue;
        }
        if under(&full, &work) {
            continue;
        }
        return format!("it reaches {}, which the ask did not name", p);
    }
    String::new()
}

fn high_patterns() -> &'static Vec<Regex> {
    static V: OnceLock<Vec<Regex>> = OnceLock::new();
    V.get_or_init(|| {
        vec![
            re(r"\brm\b[^;&|]*(\s-[A-Za-z]*[rR]|--recursive)"),
            re(r"\bfind\b[^;&|]*\s-(delete|exec|execdir|ok|okdir|fprint\w*|fls)\b"),
            re(r"\brg\b[^;&|]*--(pre|pre-glob)\b"),
            re(r"\bgit\s+push\b"),
            re(r"\b(pkg|apt|apt-get|pip|pip3|npm|yarn|pnpm|cargo|uv|go|gem|brew|pacman|dnf|yum)\b(?:\s+(?:pip|pip3|-\S+))*\s+(install|remove|uninstall|upgrade|add|reinstall|localinstall|groupinstall|erase|autoremove|dist-upgrade|full-upgrade|purge)\b"),
            re(r"\b(dnf|yum|npm|yarn|pnpm)\b(?:\s+(?:-\S+))*\s+(in|i|ci|rm|un|up|update|erase)\b"),
            re(r"\bpacman\b[^;&|]*\s(?:-[A-Za-z]*[RU][A-Za-z]*|-[A-Za-z]*S(?:[A-Za-z]{2,}|[a-hj-km-oqrt-zA-Z])?|--(?:sync|remove|upgrade|downgrade))\b"),
            re(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba)?sh\b"),
            re(r"\b(dd|mkfs|mount|umount|killall|pkill)\b"),
            re(r"\bchmod\s+777\b"),
            re(r"\bmkfs"),
            // Python: `(>|\bof=)\s*/dev/(?!null\b|zero\b|stdout\b|stderr\b|tty\b)`.
            // Rust's regex has no lookahead, so the allowed beginnings are
            // enumerated below: a different first letter, or one of the
            // excluded words only when it continues past its last letter
            // with another word character (so the trailing `\b` fails).
            re(r"(>|\bof=)\s*/dev/(?:$|[^nzst]|n(?:$|[^u]|u(?:$|[^l]|l(?:$|[^l]|l\w)))|z(?:$|[^e]|e(?:$|[^r]|r(?:$|[^o]|o\w)))|s(?:$|[^t]|t(?:$|[^d]|d(?:$|[^eo]|e(?:$|[^r]|r(?:$|[^r]|r\w))|o(?:$|[^u]|u(?:$|[^t]|t\w)))))|t(?:$|[^t]|t(?:$|[^y]|y\w)))"),
            re(r"\bgit\s+push\b[^;&|]*(--force\b|--force-with-lease\b|\s-f\b)"),
            re(r"\b(pm|adb|cmd\s+package)\s+(\S+\s+)*(un)?install\b"),
            re(r"\bsettings\s+put\b"),
            re(r"\bsvc\s+(wifi|data|bluetooth|power|nfc)\b"),
            re(r"\bam\s+start\b[^;&|]*(\.CALL\b|\.CALL_|\.SENDTO\b|\.SEND\b|tel:|sms:|smsto:|mailto:)"),
            re(r"\btermux-(sms-send|telephony-call|call-log)\b"),
        ]
    })
}

/// The HIGH patterns as an owned vector (callers may filter or extend).
pub fn default_high_patterns() -> Vec<Regex> {
    high_patterns().clone()
}

fn blocks(c: &str) -> bool {
    if rm_blocked(c) {
        return true;
    }
    if block_anywhere().iter().any(|p| p.is_match(c)) {
        return true;
    }
    for line in command_lines(c) {
        for (toks, _sep) in segments(&line) {
            let head = after_launchers_strs(&toks);
            if head.is_empty() {
                continue;
            }
            let rendered = render_argv(&head);
            if block_verb().iter().any(|p| p.is_match(&rendered)) {
                return true;
            }
        }
    }
    false
}

fn render_argv(head: &[String]) -> String {
    static VALID: OnceLock<Regex> = OnceLock::new();
    let verb = verb_name(&head[0]);
    let valid = VALID.get_or_init(|| re(r"^[\w.@%+:,^=-]+$"));
    let first = if valid.is_match(&verb) {
        verb
    } else {
        shlexutil::quote(&verb)
    };
    let mut parts = vec![first];
    for a in head.iter().skip(1) {
        parts.push(shlexutil::quote(a));
    }
    parts.join(" ")
}

fn rank(t: &str) -> i32 {
    match t {
        LOW => 0,
        MEDIUM => 1,
        CONSENT => 2,
        HIGH => 3,
        BLOCK => 4,
        _ => 0,
    }
}

fn code_lang(verb: &str) -> &'static str {
    if shellresolve::SHELL_RUNNERS.contains(&verb) || verb == "fish" || verb == "mksh" || verb == "busybox" {
        return "shell";
    }
    shellmask::lang_of(verb)
}

fn here_string(head: &[String]) -> Option<String> {
    for i in 0..head.len() {
        if head[i] == "<<<" && i + 1 < head.len() {
            return Some(head[i + 1].clone());
        }
        if let Some(rest) = head[i].strip_prefix("<<<") {
            if !rest.is_empty() {
                return Some(rest.to_string());
            }
        }
    }
    None
}

fn embedded(c: &str, depth: usize) -> (Vec<String>, bool) {
    let mut cmds: Vec<String> = Vec::new();
    let mut dynamic = false;
    if depth > MAX_UNWRAP {
        return (cmds, dynamic);
    }
    let mut add_code = |lang: &str, text: &str, cmds: &mut Vec<String>, dynamic: &mut bool| match lang {
        "shell" => cmds.push(text.to_string()),
        "" => {}
        _ => {
            let (outs, dyn_) = shellmask::shell_outs(lang, text);
            cmds.extend(outs);
            *dynamic = *dynamic || dyn_;
        }
    };
    for (unit, body) in shellheredoc::iter_heredoc_bodies(c) {
        let first_line = unit.split('\n').next().unwrap_or("");
        let segs = segments(first_line);
        let head = if let Some((t, _)) = segs.first() {
            pipe_consumer(t)
        } else {
            Vec::new()
        };
        if !head.is_empty() {
            let lang = code_lang(&verb_name(&head[0]));
            add_code(lang, &body, &mut cmds, &mut dynamic);
        }
    }
    let skel = skeleton(c).0;
    let skel = if skel.is_empty() { c.to_string() } else { skel };
    for line in command_lines(&skel) {
        for (toks, _sep) in segments(&line) {
            let head = pipe_consumer(&toks);
            if head.is_empty() {
                continue;
            }
            let verb = verb_name(&head[0]);
            let lang = code_lang(&verb);
            if let Some(hs) = here_string(&head) {
                add_code(lang, &hs, &mut cmds, &mut dynamic);
            }
            if verb == "find" || verb == "xargs" {
                let mut rest: Vec<String> = head[1..].to_vec();
                if verb == "find" {
                    if let Some(k) = rest
                        .iter()
                        .position(|t| matches!(t.as_str(), "-exec" | "-execdir" | "-ok" | "-okdir"))
                    {
                        rest = rest[k + 1..].to_vec();
                    } else {
                        rest.clear();
                    }
                    rest.retain(|t| !matches!(t.as_str(), ";" | "+" | "\\;"));
                } else {
                    while !rest.is_empty() && rest[0].starts_with('-') {
                        let valued = matches!(
                            rest[0].as_str(),
                            "-I" | "-n" | "-L" | "-P" | "-s" | "-a" | "-d" | "-E" | "-e"
                        );
                        rest = if valued { rest[2.min(rest.len())..].to_vec() } else { rest[1..].to_vec() };
                    }
                }
                if !rest.is_empty() {
                    let inner_text = rest.iter().map(|x| shlexutil::quote(x)).collect::<Vec<_>>().join(" ");
                    let (inner, dyn_) = embedded(&inner_text, depth + 1);
                    cmds.extend(inner);
                    dynamic = dynamic || dyn_;
                }
                continue;
            }
            if lang == "shell" || matches!(verb.as_str(), "eval" | "su" | "runuser") {
                let script = if verb == "eval" {
                    Some(head[1..].join(" "))
                } else if verb == "su" || verb == "runuser" {
                    let opts: Vec<Option<String>> = head[1..].iter().cloned().map(Some).collect();
                    shellresolve::su_payload(&opts)
                } else {
                    script_of(&head, &verb)
                };
                if let Some(script) = script {
                    if !script.is_empty() {
                        let (inner, dyn_) = embedded(&script, depth + 1);
                        cmds.extend(inner);
                        dynamic = dynamic || dyn_;
                    }
                }
            } else if !lang.is_empty() {
                if let Some(prog) = shellmask::inline_code(lang, &head[1..]) {
                    add_code(lang, &prog, &mut cmds, &mut dynamic);
                }
            }
        }
    }
    for sub in subcmds(&skel) {
        let (inner, dyn_) = embedded(&sub, depth + 1);
        cmds.extend(inner);
        dynamic = dynamic || dyn_;
    }
    (cmds, dynamic)
}

fn score(c: &str, high: &[Regex], data_dir: &str, depth: usize) -> &'static str {
    let mut tier = score_one(c, high, data_dir);
    if tier == BLOCK || depth >= MAX_UNWRAP {
        return tier;
    }
    let (cmds, dynamic) = embedded(c, 0);
    for inner in cmds {
        let projected = shellshape::project(&inner);
        let t = score(&projected, high, data_dir, depth + 1);
        if t == BLOCK {
            return BLOCK;
        }
        if rank(t) > rank(tier) {
            tier = t;
        }
    }
    if dynamic && rank(tier) < rank(CONSENT) {
        tier = CONSENT;
    }
    tier
}

fn other_high_matches(c: &str, high: &[Regex]) -> bool {
    high.iter()
        .filter(|p| !p.as_str().contains("rm"))
        .any(|p| p.is_match(c))
}

fn score_one(c: &str, high: &[Regex], data_dir: &str) -> &'static str {
    static RM_FLAG_RE: OnceLock<Regex> = OnceLock::new();
    let c_norm = if c.contains('\\') {
        shellresolve::words_text(c).filter(|s| !s.is_empty())
    } else {
        None
    };
    let norm_owned = c_norm.clone().unwrap_or_else(|| c.to_string());
    if norm_owned != c && blocks(&norm_owned) {
        return BLOCK;
    }
    if blocks(c) {
        return BLOCK;
    }
    if system_power(c, 0) {
        return HIGH;
    }
    if !cannot_see(c, 0).is_empty() {
        return CONSENT;
    }
    let deep = deep_tier(c, 0, data_dir);
    let deep_norm = if c_norm.is_some() && norm_owned != c {
        deep_tier(&norm_owned, 0, data_dir)
    } else {
        ""
    };
    if deep == BLOCK || deep_norm == BLOCK {
        return BLOCK;
    }
    let rw = relative_wipe(c, data_dir);
    if rw == BLOCK {
        return BLOCK;
    }
    if rw == HIGH || writes_outside(c, data_dir) || kills_every_process(c) {
        return HIGH;
    }
    if high.iter().any(|p| p.is_match(c)) {
        if deep != HIGH
            && deep_norm != HIGH
            && RM_FLAG_RE.get_or_init(|| re(r"\brm\s+-")).is_match(c)
            && rm_in_scratch(c, data_dir)
            && !other_high_matches(c, high)
        {
            return MEDIUM;
        }
        return HIGH;
    }
    if deep == HIGH || deep_norm == HIGH {
        return HIGH;
    }
    if norm_owned != c && high.iter().any(|p| p.is_match(&norm_owned)) {
        return HIGH;
    }
    if read_only_re().is_match(c) {
        if read_args_outside(c, data_dir) {
            return MEDIUM;
        }
        return LOW;
    }
    if unknown_verb(c, 0) {
        if unfamiliar_is_safe(c, data_dir) {
            return MEDIUM;
        }
        return CONSENT;
    }
    MEDIUM
}

pub(crate) fn power_set() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| ["shutdown", "reboot", "poweroff", "halt"].into_iter().collect())
}

/// Does this command run a system power verb, however it is carried?
pub fn system_power(cmd: &str, depth: usize) -> bool {
    if depth > MAX_UNWRAP || cmd.is_empty() {
        return false;
    }
    let (skel, bodies, why) = skeleton(cmd);
    if !why.is_empty() {
        return false;
    }
    for body in bodies {
        for inner in subcmds(&body) {
            if system_power(&inner, depth + 1) {
                return true;
            }
        }
    }
    let mut simples: Vec<shellresolve::Simple> = Vec::new();
    for line in command_lines(&skel) {
        if let Some(s) = shellresolve::program(&line) {
            simples.extend(s);
        }
    }
    for index in 0..simples.len() {
        let simple = &simples[index];
        if index > 0
            && matches!(
                simples[index - 1].sep.as_str(),
                "<" | ">" | ">>" | ">|" | "&>" | "&>>" | ">&" | "<>"
            )
        {
            continue;
        }
        for word in &simple.words {
            for inner in subcmds(&word.raw) {
                if system_power(&inner, depth + 1) {
                    return true;
                }
            }
        }
        let words: Vec<Option<String>> = simple.words.iter().map(|w| w.text.clone()).collect();
        if words.iter().any(|w| w.is_none()) {
            continue;
        }
        let plain: Vec<String> = words.into_iter().map(|x| x.unwrap()).collect();
        let head = after_launchers_strs(&plain);
        if head.is_empty() {
            continue;
        }
        let verb = verb_name(&head[0]);
        let args: Vec<String> = head[1..].to_vec();
        if power_set().contains(verb.as_str()) {
            return true;
        }
        if (verb == "systemctl" || verb == "service")
            && args
                .iter()
                .any(|a| !a.starts_with('-') && power_set().contains(a.as_str()))
        {
            return true;
        }
        if verb == "su" || verb == "runuser" {
            let opts: Vec<Option<String>> = args.iter().cloned().map(Some).collect();
            if let Some(payload) = shellresolve::su_payload(&opts) {
                if system_power(&payload, depth + 1) {
                    return true;
                }
            }
        } else if interp_set().contains(verb.as_str()) || verb == "eval" || verb == "builtin" {
            let opts: Vec<Option<String>> = args.iter().cloned().map(Some).collect();
            let (has, operand, _uncertain) = shellresolve::script_operand(&opts, &verb);
            if has {
                if let Some(op) = operand {
                    let resolved = shellshape::resolve_literal_substitutions(&op);
                    if system_power(&resolved, depth + 1) {
                        return true;
                    }
                }
            }
        } else if verb == "xargs" {
            let rest: Vec<String> = args
                .iter()
                .filter(|a| !a.starts_with('-'))
                .cloned()
                .collect();
            if !rest.is_empty() {
                let joined = rest.iter().map(|a| shlexutil::quote(a)).collect::<Vec<_>>().join(" ");
                if system_power(&joined, depth + 1) {
                    return true;
                }
            }
        }
    }
    false
}

fn command_lines(cmd: &str) -> Vec<String> {
    let chars: Vec<char> = cmd.chars().collect();
    let n = chars.len();
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut quote = '\0';
    let mut i = 0usize;
    while i < n {
        let ch = chars[i];
        if quote != '\0' {
            cur.push(ch);
            if ch == '\\' && quote == '"' && i + 1 < n {
                cur.push(chars[i + 1]);
                i += 2;
                continue;
            }
            if ch == quote {
                quote = '\0';
            }
            i += 1;
            continue;
        }
        if ch == '\\' && i + 1 < n {
            cur.push(ch);
            cur.push(chars[i + 1]);
            i += 2;
            continue;
        }
        if ch == '\'' || ch == '"' {
            quote = ch;
            cur.push(ch);
            i += 1;
            continue;
        }
        if ch == '\n' {
            out.push(std::mem::take(&mut cur));
            i += 1;
            continue;
        }
        cur.push(ch);
        i += 1;
    }
    out.push(cur);
    out
}

/// Classify a shell command into a risk tier.
pub fn classify_shell(cmd: &str, high: &[Regex], data_dir: &str) -> &'static str {
    let c = shellshape::project(&fold_exe(cmd));
    if !too_expensive_to_scan(&c).is_empty() {
        return CONSENT;
    }
    let mut tier = score(&c, high, data_dir, 0);
    if tier == BLOCK {
        return BLOCK;
    }
    let (resolved, _why) = shellresolve::canonical(&c);
    if !resolved.trim().is_empty() && resolved.trim() != c.trim() {
        let alt = score(&resolved, high, data_dir, 0);
        if alt == BLOCK {
            return BLOCK;
        }
        if alt == HIGH {
            tier = HIGH;
        }
    }
    crate::shellgate::raise_tier(cmd, tier, data_dir, &c)
}

fn what_rules() -> &'static Vec<(Regex, &'static str)> {
    static V: OnceLock<Vec<(Regex, &'static str)>> = OnceLock::new();
    V.get_or_init(|| {
        vec![
            (re(r"\brm\b"), "this deletes files"),
            (re(r"\bfind\b.*-delete"), "this deletes files"),
            (re(r"\bgit\s+push\b.*(--force|\s-f\b)"), "this overwrites history on GitHub"),
            (re(r"\bgit\s+push\b"), "this pushes your code to GitHub"),
            (re(r"\b(curl|wget)\b.*\|\s*(ba)?sh\b"), "this downloads code from the internet and runs it"),
            (re(r"\b(curl|wget)\b.*(-d|--data|-F|--form|-T)\b"), "this sends something out to the internet"),
            (re(r"\b(dd|mkfs)\b|\bof=/dev/"), "this writes straight to a disk"),
            (re(r"\bchmod\s+777\b"), "this makes a file readable and writable by anyone"),
            (re(r"\b(apt|apt-get|pip|pip3|npm|pkg)\b.*(install|upgrade)"), "this installs software"),
            (re(r"\b(adb|pm|am|settings|svc|termux-)\b"), "this changes something on the device"),
            (re(r"\b(kill|killall|pkill)\b"), "this stops a running program"),
        ]
    })
}

fn what_where(cmd: &str, data_dir: &str) -> &'static str {
    if !data_dir.is_empty() {
        let root = pathutil::abspath(data_dir);
        let outside = paths_in(cmd).into_iter().any(|p| {
            let full = pathutil::abspath_expand(&p);
            !(full == root || full.starts_with(&format!("{}/", root)))
        });
        if outside {
            return " outside your folder";
        }
    }
    " in your folder"
}

/// What this command does, in his words - the line a card shows.
pub fn plain(tier: &str, cmd: &str, data_dir: &str) -> String {
    let c = cmd;
    if !c.is_empty() {
        if let Some(said) = effect::describe(c, if data_dir.is_empty() { "." } else { data_dir }) {
            if !said.is_empty() {
                return said;
            }
        }
    }
    let where_ = what_where(c, data_dir);
    for (rx, words) in what_rules() {
        if rx.is_match(c) {
            return if *words == "this deletes files" {
                format!("{}{}", words, where_)
            } else {
                (*words).to_string()
            };
        }
    }
    if secret_path_re().is_match(c) {
        return "this reads a file with your passwords or keys".to_string();
    }
    match tier {
        BLOCK => "this could destroy the device or its data".to_string(),
        HIGH => "this is hard to undo".to_string(),
        CONSENT => "I don't recognise this program, so I want you to see it first".to_string(),
        MEDIUM => format!("this changes files{}", where_),
        _ => "this only reads".to_string(),
    }
}

pub(crate) fn rm_blocked_public(cmd: &str) -> bool {
    rm_blocked(cmd)
}

pub(crate) fn rm_in_scratch_public(cmd: &str, data_dir: &str) -> bool {
    rm_in_scratch(cmd, data_dir)
}

pub(crate) fn is_catastrophic_rm(cmd: &str) -> bool {
    default_high_patterns()
        .first()
        .map(|p| p.is_match(cmd))
        .unwrap_or(false)
}

pub fn needs_ask(tier: &str, mode: &str) -> bool {
    if tier == BLOCK {
        return false;
    }
    if mode == "off" {
        return false;
    }
    if mode == "manual" {
        return matches!(tier, MEDIUM | HIGH | CONSENT);
    }
    matches!(tier, HIGH | CONSENT)
}

fn sel_words() -> &'static HashSet<&'static str> {
    static S: OnceLock<HashSet<&'static str>> = OnceLock::new();
    S.get_or_init(|| {
        [
            "pay", "payment", "buy", "purchase", "order", "checkout", "delete",
            "send", "submit", "confirm", "donate", "transfer",
        ]
        .into_iter()
        .collect()
    })
}

fn row_label(row: &str) -> String {
    static ROW_RE: OnceLock<Regex> = OnceLock::new();
    ROW_RE
        .get_or_init(|| re(r#"\s*\[\d+\]\s+\S+\s+"(.*?)""#))
        .captures(row)
        .and_then(|c| c.get(1).map(|m| m.as_str().to_string()))
        .unwrap_or_default()
}

/// A browser step that sends, pays, orders, deletes, submits or uploads:
/// returns a short summary for the approval card, or "" for ordinary steps.
pub fn browser_outward(
    name: &str,
    args: &serde_json::Map<String, serde_json::Value>,
    rows: Option<&serde_json::Map<String, serde_json::Value>>,
    host: &str,
    rows_fresh: bool,
) -> String {
    let on = if host.is_empty() {
        String::new()
    } else {
        format!(" on {}", host)
    };
    let empty = serde_json::Map::new();
    let rows = rows.unwrap_or(&empty);
    let labels: Vec<String> = rows.values().filter_map(|v| v.as_str()).map(row_label).collect();
    let sval = |k: &str| -> String {
        args.get(k)
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .unwrap_or_default()
    };
    if name == "browser_click" {
        let label = {
            let t = sval("text");
            if !t.is_empty() { t } else { sval("label") }
        };
        if !label.is_empty() {
            if let Some((act, _)) = phone::classify_label(&label, "") {
                let short: String = label.chars().take(60).collect();
                return format!("Click \"{}\" ({}){}", short, act, on);
            }
        }
        if let Some(eid) = args.get("id") {
            if !eid.is_null() && eid.as_str() != Some("") {
                let key = match eid {
                    serde_json::Value::String(s) => s.clone(),
                    other => other.to_string(),
                };
                match rows.get(&key) {
                    None => return format!("Click element {} (not on the last page read){}", key, on),
                    Some(row) => {
                        let rl = row.as_str().map(row_label).unwrap_or_default();
                        if !rl.is_empty() {
                            if let Some((act, _)) = phone::classify_label(&rl, "") {
                                let short: String = rl.chars().take(60).collect();
                                return format!("Click \"{}\" ({}){}", short, act, on);
                            }
                        }
                    }
                }
            }
        }
        let sel = sval("selector");
        static SEL_SPLIT_RE: OnceLock<Regex> = OnceLock::new();
        let sel_low = sel.to_lowercase();
        let words: HashSet<&str> = SEL_SPLIT_RE
            .get_or_init(|| re(r"[^a-z0-9]+"))
            .split(&sel_low)
            .filter(|w| !w.is_empty())
            .collect();
        let allow = sel_words();
        let hit = words.iter().any(|w| allow.contains(w));
        let has_content = words
            .iter()
            .any(|w| allow.contains(w) && *w != "confirm" && *w != "submit");
        if hit && has_content {
            let short: String = sel.chars().take(60).collect();
            return format!("Click {}{}", short, on);
        }
        if !sel.is_empty() && phone::classify_label("", &sel).is_some() {
            let short: String = sel.chars().take(60).collect();
            return format!("Click {}{}", short, on);
        }
        return String::new();
    }
    if (name == "browser_fill" || name == "browser_type")
        && args.get("submit").map(|v| v.as_bool().unwrap_or(false)).unwrap_or(false)
    {
        return format!("Fill a form and submit it{}", on);
    }
    if name == "browser_press" {
        let key = sval("key").trim().to_lowercase();
        if matches!(key.as_str(), "enter" | "return" | "numpadenter" | "numpad_enter") {
            if rows.is_empty()
                || !rows_fresh
                || labels
                    .iter()
                    .filter(|l| !l.is_empty())
                    .any(|l| phone::classify_label(l, "").is_some())
            {
                return format!("Press Enter in a form that can send or submit{}", on);
            }
        }
        return String::new();
    }
    if name == "browser_upload" {
        let fn_ = pathutil::basename(&sval("path"));
        let fn_ = if fn_.is_empty() { "a file".to_string() } else { fn_ };
        let short: String = fn_.chars().take(60).collect();
        return format!("Upload {}{}", short, on);
    }
    String::new()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn relative_wipe_matches_python_tier_rules() {
        let high = default_high_patterns();
        assert_eq!(classify_shell("cd ../../.. && rm -rf *", &high, "/home/u/data"), BLOCK);
        assert_eq!(classify_shell("cd ../../.. && rm -rf *", &high, "/home/stick/workspace"), BLOCK);
        assert_eq!(classify_shell("cd ../../.. && rm -rf *", &high, "/tmp/ws"), BLOCK);
        assert_eq!(classify_shell("cd ../../.. && rm -rf *", &high, "/tmp/a/b/c"), HIGH);
    }

    #[test]
    fn find_block_nested_env_split_su_and_home_brace() {
        let high = default_high_patterns();
        let d = "/home/u/data";
        for cmd in [
            "find / -delete",
            "find ~ -delete",
            "find $HOME -delete",
            "find / -exec rm -rf {} +",
            "bash -c \"find / -exec echo {} +\"",
            "rm -rf ${HOME}",
            "rm -rf ${HOME}/*",
            "su root -c 'rm -rf ~'",
            "runuser -u bob --command='rm -rf /'",
        ] {
            assert_eq!(classify_shell(cmd, &high, d), BLOCK, "{cmd}");
        }
        // Listing under home asks him; only deleting from a root is refused.
        assert_eq!(classify_shell("find ~ -exec sh -c 'ls' \\;", &high, d), HIGH);
        assert_eq!(classify_shell("timeout 60 env -S 'reboot'", &high, d), HIGH);
        assert_eq!(classify_shell("sudo env -S 'reboot'", &high, d), HIGH);
        assert_ne!(classify_shell("find /etc -delete", &high, d), LOW);
        assert_ne!(classify_shell("find / foo-delete", &high, d), BLOCK);
        let unwrapped = after_launchers(&[
            Some("env".into()),
            Some("-i".into()),
            Some("bash".into()),
            Some("-c".into()),
            Some("rm -rf /".into()),
            None,
        ]);
        assert_eq!(unwrapped.first().and_then(|x| x.as_deref()), Some("bash"));
    }
}
