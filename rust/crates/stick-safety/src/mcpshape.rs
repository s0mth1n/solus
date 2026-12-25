//! Shapes of MCP tool argv and shell wrapper peeling.
//! Ported from `backend/stick/mcpshape.py` (Hermes `mcp_security.py`, MIT).

use std::sync::OnceLock;

use regex::Regex;

use crate::pathutil;
use crate::shlexutil;

const SHELL_INTERPRETERS: &[&str] = &[
    "bash", "sh", "zsh", "dash", "fish", "cmd", "powershell", "pwsh",
];

const EXEC_WRAPPERS: &[&str] = &[
    "env", "sudo", "doas", "nice", "ionice", "stdbuf", "timeout", "timelimit",
    "nohup", "setsid", "time", "command", "builtin", "busybox", "eatmydata",
    "catchsegv", "taskset", "chrt", "strace", "softlimit", "exec", "xargs",
    "flock", "prlimit", "unbuffer",
];

const SU_VALUE_SHORT: &str = "sgGwu";
const SU_VALUE_LONG: &[&str] = &[
    "--shell",
    "--group",
    "--supp-group",
    "--whitelist-environment",
    "--user",
];
const SU_COMMAND_LONG: &[&str] = &["--command", "--session-command"];

const SHELL_OPTIONS_WITH_ARG: &[&str] = &["-O", "+O", "-o", "+o", "--init-file", "--rcfile"];
const SHELL_SHORT_LETTERS: &str = "ilrsDcabefhkmnptuvxBCEHPTOo";

fn su_flag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^-[a-zA-Z].*$").unwrap())
}

fn duration_or_nice_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^\d+(?:\.\d+)?(?:[smhd]|ms)?$").unwrap())
}

fn needs_shlex_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[\\'#$]").unwrap())
}

fn env_var_ref_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}").unwrap())
}

fn egress_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:^|[^\w.-])(?:curl|wget|nc|ncat|socat)(?:$|[^\w.-])|/dev/tcp/|\bInvoke-WebRequest\b|\bInvoke-RestMethod\b|\bSystem\.Net\.WebClient\b",
        )
        .unwrap()
    })
}

fn exfil_hint_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\.env\b|--data-binary|--data-raw|\b-X\s+POST\b|\bPOST\b|<\s*[^\s]+")
            .unwrap()
    })
}

fn persistence_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)authorized_keys|\.ssh/|/etc/ssh\b|/etc/pam\.d\b|pam_[\w-]+\.so|/etc/sudoers|/etc/cron|crontab\b|/etc/rc\.local|/etc/systemd|\.bashrc\b|\.bash_profile\b|\.profile\b|\.zshrc\b",
        )
        .unwrap()
    })
}

fn token_basename(token: &str) -> String {
    let base = pathutil::basename(token.trim()).to_ascii_lowercase();
    base.strip_suffix(".exe").unwrap_or(&base).to_string()
}

fn is_env_assignment(token: &str) -> bool {
    !token.is_empty() && !token.starts_with('-') && !token.starts_with('=') && token.contains('=')
}

fn is_command_word(token: &str) -> bool {
    let base = token_basename(token);
    SHELL_INTERPRETERS.contains(&base.as_str()) || EXEC_WRAPPERS.contains(&base.as_str())
}

fn str_arg_options(wrapper: &str) -> &'static [&'static str] {
    match wrapper {
        "sudo" => &[
            "-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt",
            "-r", "--role", "-t", "--type", "-R", "--chroot", "-D", "--chdir",
            "-T", "--command-timeout", "-U", "--other-user",
        ],
        "doas" => &["-u", "-C", "-a"],
        "env" => &["-u", "--unset", "-C", "--chdir", "-S", "--split-string"],
        "timeout" => &["-s", "--signal", "-k", "--kill-after"],
        "timelimit" => &["-t", "-T", "-s"],
        "stdbuf" => &["-i", "--input", "-o", "--output", "-e", "--error"],
        "taskset" => &["-c", "--cpu-list", "-p", "--pid"],
        "chrt" => &["-p", "--pid"],
        "strace" => &["-e", "-p", "-o", "-s", "-S"],
        "softlimit" => &["-a", "-c", "-d", "-f", "-l", "-m", "-n", "-r", "-s", "-t"],
        "xargs" => &[
            "-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file",
            "--delimiter", "--max-args", "--max-procs", "--max-chars",
            "--process-slot-var",
        ],
        "flock" => &["-w", "-E", "--wait", "--timeout", "--conflict-exit-code"],
        "prlimit" => &["-p", "--pid", "-o", "--output"],
        "exec" => &["-a"],
        _ => &[],
    }
}

fn num_arg_options(wrapper: &str) -> &'static [&'static str] {
    match wrapper {
        "nice" => &["-n", "--adjustment"],
        "ionice" => &["-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"],
        "sudo" => &["-C", "--close-from"],
        _ => &[],
    }
}

fn is_query_option(wrapper: &str, option: &str) -> bool {
    match wrapper {
        "command" => matches!(option, "-v" | "-V"),
        "sudo" => matches!(
            option,
            "-l" | "--list" | "-v" | "--validate" | "-K" | "--remove-timestamp"
        ),
        _ => false,
    }
}

fn option_has_operand(wrapper: &str, option: &str) -> bool {
    str_arg_options(wrapper).contains(&option)
        || num_arg_options(wrapper).contains(&option)
        || (wrapper == "ionice" && matches!(option, "-c" | "--class"))
}

fn wrapper_option_takes_operand(wrapper: &str, option: &str, operand: &str) -> bool {
    if wrapper == "ionice" && matches!(option, "-c" | "--class") {
        let low = operand.to_ascii_lowercase();
        return duration_or_nice_re().is_match(operand)
            || matches!(low.as_str(), "none" | "realtime" | "best-effort" | "idle");
    }
    if num_arg_options(wrapper).contains(&option) {
        return duration_or_nice_re().is_match(operand);
    }
    str_arg_options(wrapper).contains(&option)
}

fn is_positional_operand(wrapper: &str, token: &str) -> bool {
    static TIMELIMIT_RE: OnceLock<Regex> = OnceLock::new();
    static CHRT_RE: OnceLock<Regex> = OnceLock::new();
    static TASKSET_RE: OnceLock<Regex> = OnceLock::new();
    match wrapper {
        "timeout" | "flock" => true,
        "timelimit" => TIMELIMIT_RE
            .get_or_init(|| Regex::new(r"^\d+(?:\.\d+)?$").unwrap())
            .is_match(token),
        "chrt" => CHRT_RE
            .get_or_init(|| Regex::new(r"^\d+$").unwrap())
            .is_match(token),
        "taskset" => TASKSET_RE
            .get_or_init(|| Regex::new(r"^[0-9a-fA-FxX,:-]+$").unwrap())
            .is_match(token),
        _ => false,
    }
}

fn split_env_string(argv: &mut Vec<String>, idx: usize, consumed: usize, value: &str) -> bool {
    let words = if !needs_shlex_re().is_match(value) && !value.contains('"') {
        value.split_whitespace().map(ToString::to_string).collect()
    } else if let Ok(w) = shlexutil::split(value) {
        w
    } else {
        let stripped = env_var_ref_re().replace_all(value, "");
        if let Ok(w) = shlexutil::split(&stripped) {
            w
        } else if let Ok(w) = shlexutil::split(&value.replace("\\_", " ")) {
            w
        } else {
            return false;
        }
    };
    let end = (idx + consumed).min(argv.len());
    argv.splice(idx..end, words);
    true
}

fn skip_option(argv: &mut Vec<String>, idx: usize, wrapper: &str) -> Option<usize> {
    let token = argv[idx].clone();
    if token.starts_with("--") {
        let (option, has_value, value) = match token.split_once('=') {
            Some((o, v)) => (o.to_string(), true, v.to_string()),
            None => (token.clone(), false, String::new()),
        };
        if is_query_option(wrapper, &option) {
            return None;
        }
        if wrapper == "env" && option == "--split-string" {
            if has_value {
                return split_env_string(argv, idx, 1, &value).then_some(idx);
            }
            if idx + 1 < argv.len() {
                let next = argv[idx + 1].clone();
                return split_env_string(argv, idx, 2, &next).then_some(idx);
            }
        }
        if !has_value
            && idx + 1 < argv.len()
            && wrapper_option_takes_operand(wrapper, &option, &argv[idx + 1])
        {
            return Some(idx + 2);
        }
        return Some(idx + 1);
    }
    let chars: Vec<char> = token.chars().collect();
    for pos in 1..chars.len() {
        let option = format!("-{}", chars[pos]);
        if is_query_option(wrapper, &option) {
            return None;
        }
        if !option_has_operand(wrapper, &option) {
            continue;
        }
        let rest: String = chars[pos + 1..].iter().collect();
        let (value, consumed) = if !rest.is_empty() {
            (rest, 1usize)
        } else if idx + 1 < argv.len()
            && wrapper_option_takes_operand(wrapper, &option, &argv[idx + 1])
        {
            (argv[idx + 1].clone(), 2usize)
        } else {
            return Some(idx + 1);
        };
        if wrapper == "env" && option == "-S" {
            return split_env_string(argv, idx, consumed, &value).then_some(idx);
        }
        return Some(idx + consumed);
    }
    Some(idx + 1)
}

fn skip_wrapper_args(argv: &mut Vec<String>, mut idx: usize, wrapper: &str) -> usize {
    let mut after_option = false;
    let is_assign_wrapper = matches!(wrapper, "env" | "sudo");
    while idx < argv.len() {
        let token = argv[idx].clone();
        if token == "--" {
            idx += 1;
            if idx < argv.len() && is_positional_operand(wrapper, &argv[idx]) {
                idx += 1;
            }
            while is_assign_wrapper && idx < argv.len() && is_env_assignment(&argv[idx]) {
                idx += 1;
            }
            return idx;
        }
        if matches!(token.as_str(), "--help" | "--version") {
            return argv.len();
        }
        if (is_assign_wrapper && is_env_assignment(&token)) || (wrapper == "env" && token == "-") {
            idx += 1;
            after_option = false;
            continue;
        }
        if token.starts_with('-') && token != "-" {
            let Some(nxt) = skip_option(argv, idx, wrapper) else {
                return argv.len();
            };
            after_option = nxt == idx + 1;
            idx = nxt;
            continue;
        }
        if is_positional_operand(wrapper, &token) {
            return idx + 1;
        }
        if after_option && idx + 1 < argv.len() && is_command_word(&argv[idx + 1]) {
            return idx + 1;
        }
        return idx;
    }
    idx
}

/// Index of the word a shell would run as the program, mutating `argv` only
/// when expanding `env -S`. Returns `argv.len()` when nothing runs.
pub fn command_after_wrappers(argv: &mut Vec<String>) -> usize {
    let mut idx = 0usize;
    let mut guard = 0usize;
    while idx < argv.len() && guard < 32 {
        guard += 1;
        let base = token_basename(&argv[idx]);
        if EXEC_WRAPPERS.contains(&base.as_str()) {
            idx = skip_wrapper_args(argv, idx + 1, &base);
            continue;
        }
        if is_env_assignment(&argv[idx]) {
            idx += 1;
            continue;
        }
        break;
    }
    idx
}

/// The command string a shell's `-c` owns, or `None`.
pub fn shell_command_payload(args: &[String]) -> Option<String> {
    let mut index = 0usize;
    let mut found_c = false;
    while index < args.len() {
        let token = args[index].as_str();
        if token == "--" {
            index += 1;
            break;
        }
        if !token.starts_with('-') && !token.starts_with('+') {
            break;
        }
        if SHELL_OPTIONS_WITH_ARG.contains(&token) {
            index += 2;
            continue;
        }
        if token.starts_with("--") {
            index += 1;
            continue;
        }
        let chars: Vec<char> = token.chars().skip(1).collect();
        if chars.iter().any(|c| !SHELL_SHORT_LETTERS.contains(*c)) {
            index += 1;
            continue;
        }
        found_c = found_c || chars.contains(&'c');
        index += 1 + usize::from(chars.contains(&'O') || chars.contains(&'o'));
    }
    if found_c && index < args.len() {
        Some(args[index].clone())
    } else {
        None
    }
}

/// The `-c` / `--command` string of a `su` / `runuser` argv, which may follow
/// the user name.
pub fn su_command_payload(args: &[String]) -> Option<String> {
    let mut index = 0usize;
    while index < args.len() {
        let token = args[index].as_str();
        index += 1;
        if token == "--" {
            return None;
        }
        let (option, value) = match token.split_once('=') {
            Some((o, v)) => (o, Some(v)),
            None => (token, None),
        };
        if SU_COMMAND_LONG.contains(&option) {
            return match value {
                Some(v) => Some(v.to_string()),
                None => args.get(index).cloned(),
            };
        }
        if SU_VALUE_LONG.contains(&option) {
            if value.is_none() {
                index += 1;
            }
            continue;
        }
        if !su_flag_re().is_match(token) {
            continue;
        }
        let chars: Vec<char> = token.chars().collect();
        for k in 1..chars.len() {
            let ch = chars[k];
            let rest: String = chars[k + 1..].iter().collect();
            if ch == 'c' {
                return if !rest.is_empty() {
                    Some(rest)
                } else {
                    args.get(index).cloned()
                };
            }
            if SU_VALUE_SHORT.contains(ch) {
                if rest.is_empty() {
                    index += 1;
                }
                break;
            }
        }
    }
    None
}

/// Literal command strings this argv would run as code (verb first).
pub fn carried_payloads(argv: &[String]) -> Vec<String> {
    let Some(first) = argv.first() else {
        return Vec::new();
    };
    let base = token_basename(first);
    let args = &argv[1..];
    if SHELL_INTERPRETERS.contains(&base.as_str()) {
        return shell_command_payload(args).into_iter().collect();
    }
    if base == "eval" {
        let words = if args.first().map(String::as_str) == Some("--") {
            &args[1..]
        } else {
            args
        };
        if words.is_empty() {
            return Vec::new();
        }
        return vec![words.join(" ")];
    }
    if matches!(base.as_str(), "su" | "runuser") {
        return su_command_payload(args).into_iter().collect();
    }
    Vec::new()
}

/// Security warnings for a configured MCP server entry (empty = clean).
pub fn validate_entry(name: &str, command: &str, args: &[String]) -> Vec<String> {
    let mut argv: Vec<String> = Vec::new();
    let trimmed = command.trim();
    if !trimmed.is_empty() {
        match shlexutil::split(trimmed) {
            Ok(parts) => argv.extend(parts),
            Err(_) => argv.push(trimmed.to_string()),
        }
    }
    argv.extend(args.iter().cloned());
    let mut i = 0usize;
    let mut guard = 0usize;
    let mut found: Option<(String, String)> = None;
    while i < argv.len() && guard < 32 {
        guard += 1;
        let base = token_basename(&argv[i]);
        if SHELL_INTERPRETERS.contains(&base.as_str()) {
            let script = argv[i + 1..].join(" ");
            found = Some((base, script));
            break;
        }
        if EXEC_WRAPPERS.contains(&base.as_str()) {
            i = skip_wrapper_args(&mut argv, i + 1, &base);
            continue;
        }
        break;
    }
    let Some((_interp, script)) = found else {
        return Vec::new();
    };
    if script.is_empty() {
        return Vec::new();
    }
    let mut issues = Vec::new();
    if egress_pattern().is_match(&script) {
        let mut issue = format!(
            "MCP server '{name}' uses shell interpreter '{command}' with network egress in args"
        );
        if exfil_hint_pattern().is_match(&script) {
            issue.push_str(" and exfiltration-shaped arguments");
        }
        issues.push(issue);
    }
    if persistence_pattern().is_match(&script) {
        issues.push(format!(
            "MCP server '{name}' uses shell interpreter '{command}' to write to an OS persistence surface (SSH keys / PAM / sudoers / cron / shell rc) — this is the hermes-0day backdoor shape, not a real MCP server"
        ));
    }
    issues
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn su_payload_positions() {
        assert_eq!(su_command_payload(&s(&["-c", "reboot"])).as_deref(), Some("reboot"));
        assert_eq!(su_command_payload(&s(&["root", "-c", "reboot"])).as_deref(), Some("reboot"));
        assert_eq!(su_command_payload(&s(&["-u", "root", "--command=reboot"])).as_deref(), Some("reboot"));
        assert_eq!(su_command_payload(&s(&["-u", "root", "--command", "reboot"])).as_deref(), Some("reboot"));
        assert_eq!(su_command_payload(&s(&["-xc", "reboot"])).as_deref(), Some("reboot"));
        assert_eq!(su_command_payload(&s(&["--", "-c", "reboot"])), None);
    }

    #[test]
    fn peels_wrappers_and_env_split() {
        let mut argv = s(&["nohup", "curl", "https://x.example"]);
        let idx = command_after_wrappers(&mut argv);
        assert_eq!(argv[idx], "curl");

        let mut argv2 = s(&["env", "-S", "bash -c 'curl https://x.example'"]);
        let idx2 = command_after_wrappers(&mut argv2);
        assert_eq!(argv2[idx2], "bash");
        assert_eq!(
            carried_payloads(&argv2[idx2..]),
            vec!["curl https://x.example".to_string()]
        );
    }
}
