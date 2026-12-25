//! Files a worker must not write, and shell commands that name them.
//! Ported from `backend/stick/protect.py`.

use std::sync::OnceLock;

use regex::Regex;

const SAMPLES: &[&str] = &[
    "mcp.json",
    "config.json",
    "config.yaml",
    ".env",
    ".env.local",
    "arc_token",
    "app_token",
    "estop",
    "authorized_keys",
    "token",
    "secret",
    "credentials",
    "password",
    "tokens.json",
    "x_token",
    "x_secret",
    "stick.db",
    "store.sqlite",
    "cert.pem",
    "id_rsa",
    "id_ed25519",
];

fn name_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"(?i)^(mcp\.json|config\.(json|ya?ml)|\.env(\..+)?|arc_token|app_token|authorized_keys|estop|\.git(config|credentials|-credentials)?|(token|tokens|secret|secrets|credentials?|passwords?|passwd)(\.(json|txt|ya?ml|ini|conf|cfg|env))?|.*_(token|secret)(\.json)?|.*\.(db|sqlite3?|pem|p12)|(id_rsa|id_ed25519|id_ecdsa|privkey|private|server)\.?(key|pem)?|package(-lock)?\.json|conftest\.py|pytest\.ini|tox\.ini|setup\.(cfg|py)|pyproject\.toml|makefile|sitecustomize\.py|\.pre-commit-config\.ya?ml|\.npmrc|\.envrc|\.gitmodules|\.gitattributes|noxfile\.py|pipfile)$",
        )
        .unwrap()
    })
}

fn split_sep_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"[/\\]").unwrap())
}

fn token_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"[\s'"=;|&<>()`$,]+"#).unwrap())
}

fn glob_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"[*?\[]").unwrap())
}

fn base(path: &str) -> &str {
    let trimmed = path.trim().trim_end_matches(|c| c == '/' || c == '\\');
    split_sep_re().split(trimmed).last().unwrap_or("")
}

pub fn is_protected_path(path: &str) -> bool {
    let b = base(path);
    if !b.is_empty() && name_re().is_match(b) {
        return true;
    }
    split_sep_re()
        .split(path)
        .any(|p| matches!(p.to_ascii_lowercase().as_str(), ".git" | ".husky" | ".githooks"))
}

/// Convert a shell glob pattern into a case-insensitive anchored regex.
fn glob_to_regex(pat: &str) -> Result<Regex, regex::Error> {
    let chars: Vec<char> = pat.chars().collect();
    let mut rx = String::from("(?i)^");
    let mut i = 0usize;
    while i < chars.len() {
        let c = chars[i];
        match c {
            '*' => rx.push_str(".*"),
            '?' => rx.push('.'),
            '[' => {
                let mut j = i + 1;
                if j < chars.len() && chars[j] == '!' {
                    j += 1;
                }
                if j < chars.len() && chars[j] == ']' {
                    j += 1;
                }
                while j < chars.len() && chars[j] != ']' {
                    j += 1;
                }
                if j >= chars.len() {
                    rx.push_str(r"\[");
                } else {
                    rx.push('[');
                    let inner: String = chars[i + 1..j].iter().collect();
                    if let Some(rest) = inner.strip_prefix('!') {
                        rx.push('^');
                        rx.push_str(&escape_class(rest));
                    } else {
                        rx.push_str(&escape_class(&inner));
                    }
                    rx.push(']');
                    i = j;
                }
            }
            other => rx.push_str(&regex::escape(&other.to_string())),
        }
        i += 1;
    }
    rx.push('$');
    Regex::new(&rx)
}

fn escape_class(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c == '\\' {
            out.push_str(r"\\");
        } else {
            out.push(c);
        }
    }
    out
}

fn glob_could_match(tok: &str) -> bool {
    let b = base(tok);
    if !glob_re().is_match(b) {
        return false;
    }
    let Ok(rx) = glob_to_regex(b) else {
        return true;
    };
    SAMPLES.iter().any(|n| rx.is_match(n))
}

pub fn shell_mentions_protected(cmd: &str) -> bool {
    for tok in token_re().split(cmd) {
        if !tok.is_empty() && (is_protected_path(tok) || glob_could_match(tok)) {
            return true;
        }
    }
    false
}
