//! Secret scrubbing for anything that reaches the model or the logs.
//!
//! Ported from `backend/stick/redact.py`.  The order of passes is part of the
//! contract: placeholders, registered literals, PEM blocks, stored secrets,
//! assignment judgement, prose patterns, credential classes, cards.

use std::collections::{HashMap, HashSet};
use std::fmt;
use std::fs;
use std::path::Path;
use std::sync::{Mutex, OnceLock};

use regex::{Captures, Regex};
use serde_json::{Map, Value};

const REDACTED: &str = "[redacted]";
pub const SECRET_MARKER: &str = "[secret redacted]";
pub const PEM_CAP: usize = 8192;
pub const CARD_MIN: usize = 13;
pub const CARD_MAX: usize = 19;
pub const RUN_MAX: usize = 256;

static LITERALS: OnceLock<Mutex<Vec<String>>> = OnceLock::new();

fn literals() -> &'static Mutex<Vec<String>> {
    LITERALS.get_or_init(|| Mutex::new(Vec::new()))
}

/// A key the app saved: scrubbed by exact value from then on, whatever
/// shape it has (the patterns only know common shapes).
pub fn register_secret(value: &str) {
    if value.chars().count() >= 8 {
        let mut g = literals().lock().unwrap_or_else(|e| e.into_inner());
        if !g.iter().any(|x| x == value) {
            g.push(value.to_string());
        }
    }
}

pub fn forget_secret(value: &str) {
    let mut g = literals().lock().unwrap_or_else(|e| e.into_inner());
    g.retain(|x| x != value);
}

fn registered_literals() -> Vec<String> {
    let mut out = {
        let g = literals().lock().unwrap_or_else(|e| e.into_inner());
        g.clone()
    };
    out.sort_by(|a, b| b.chars().count().cmp(&a.chars().count()));
    out
}

fn replace_literals(text: &str) -> String {
    let mut out = text.to_string();
    for lit in registered_literals() {
        if out.contains(&lit) {
            out = out.replace(&lit, REDACTED);
        }
    }
    out
}

#[derive(Debug, Clone)]
pub struct ScrubFailed(pub String);

impl fmt::Display for ScrubFailed {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for ScrubFailed {}

fn rx(pattern: &str) -> Regex {
    Regex::new(pattern).unwrap_or_else(|e| panic!("bad safety regex {pattern:?}: {e}"))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum RuleKind {
    Whole,
    Group1,
    Group1At,
    Password,
    ProseSecret,
    CookieNoQuery,
    GenericPrefix,
    DiscordBot,
    VendorDigit,
    UrlAtToken,
    AuthHeader,
    CredGenericValue,
    CredHexValue,
    Group1NoRedacted,
    NoWordBeforeWhole,
}

#[derive(Clone)]
struct Rule {
    re: Regex,
    kind: RuleKind,
}

fn whole(pattern: &str) -> Rule {
    Rule {
        re: rx(pattern),
        kind: RuleKind::Whole,
    }
}
fn group1(pattern: &str) -> Rule {
    Rule {
        re: rx(pattern),
        kind: RuleKind::Group1,
    }
}
fn group1_at(pattern: &str) -> Rule {
    Rule {
        re: rx(pattern),
        kind: RuleKind::Group1At,
    }
}

struct Patterns {
    pw_keyword: Regex,
    key_keyword: Regex,
    strong_keyword: Regex,
    glued_env: Regex,
    env_lookup_value: Regex,
    path_or_var_value: Regex,
    call_value: Regex,
    name_value: Regex,
    password_assign_re: Regex,
    placeholder: Regex,
    held: Regex,
    pem_begin: Regex,
    pem_end: Regex,
    ssn_re: Regex,
    card_re: Regex,
    card_groups: Regex,
    stamp: Regex,
    ingest_pass_re: Regex,
    ingest_key_extra: Regex,
    generic_prefix: Regex,
    named_prefixes: Regex,
    generic_prefix_rule: Rule,
    named_prefix_rule: Rule,
    patterns: Vec<Rule>,
    key_shapes: Vec<Rule>,
    chat_shapes: Vec<Rule>,
    cred_classes: Vec<Rule>,
    entropy_run: Regex,
    b64_run: Regex,
}

impl Patterns {
    fn new() -> Self {
        let pw_keyword = rx(
            r#"(?i)(?:^|[_.\- ])(?:password|passwd|passphrase|pass|pwd)(?:$|[_.\- :=])"#,
        );
        let key_keyword = rx(
            r#"(?i)(?:^|[_.\- ])(?:key|token|secret|credential|auth|bearer|session)(?:$|[_.\- :=])"#,
        );
        let strong_keyword =
            rx(r#"(?i)(?:signing[_-]?key|private[_-]?key|secret|credential|auth|bearer)"#);
        let glued_env = rx(r#"(?i)^(?:PGPASSWORD|MYSQL_PWD|SSHPASS)$"#);
        let env_lookup_value = rx(r#"^(?:os\.(?:getenv|environ)|process\.env|\$ENV\{)"#);
        let path_or_var_value =
            rx(r#"^(?:\$[A-Za-z_]\w*(?:/[\w./@+-]*)?|~?/[\w./@+-]*)$"#);
        let call_value = rx(r#"^[\w.]+\(|^[\w.]+\(.*\)?$"#);
        let name_value = rx(r#"^[A-Z][A-Z0-9]*_[A-Z0-9_]+$"#);

        let password_assign_re = rx(
            r##"(?i)(\b(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key|access[_-]?token|auth[_-]?token|credential)\b["']?\s*[:=]\s*["']?)(?P<val>[^\s"',;]{1,})"##,
        );

        let placeholder = rx(r"\{\{\s*secret:[A-Za-z0-9_.-]{1,40}\s*\}\}");
        let held = rx(
            r"\{\{\s*secret:[A-Za-z0-9_.-]{1,40}\s*\}\}|\bdata:(?:image|audio|video|font)/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/]+={0,2}",
        );
        let pem_begin = rx(r"^-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----");
        let pem_end = rx(r"-----END [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----");

        let ssn_re = rx(r"\b\d{3}-\d{2}-\d{4}\b");
        let card_re = rx(r"\b(?:\d[ -]?){12,18}\d\b");
        let card_groups = rx(
            r"\b[3-6]\d{3}[ ,\-]\d{6}[ ,\-]\d{5}\b|\b[3-6]\d{3}(?:[ ,\-]\d{4}){1,4}\b|\b(?:\d[ \-]?){12,18}\d\b",
        );
        let stamp = rx(r"^(20\d\d)(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)$");
        let ingest_pass_re = rx(r"(?i)pass(?:word|wd|phrase)?\b|pwd");
        let ingest_key_extra = rx(
            r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|token|credential)\b",
        );

        let generic_prefix = rx(
            r"\b(?:(?:sk|pk|rk|nvapi|xox[abeprs])[-_][A-Za-z0-9_-]{14,}|AIza[A-Za-z0-9_-]{30,40})",
        );
        let named_prefixes = rx(
            r"\b(?:sk-ant-|sk-or-v1-|sk-proj-|hf_|glpat-|npm_|shpat_|rk_live_|sk_live_|pk_live_|SG\.|ya29\.|dop_v1_|xapp-|AKID|sq0atp-)[A-Za-z0-9._-]{12,}",
        );

        let generic_prefix_rule = Rule {
            re: generic_prefix.clone(),
            kind: RuleKind::GenericPrefix,
        };
        let named_prefix_rule = Rule {
            re: named_prefixes.clone(),
            kind: RuleKind::Whole,
        };

        let password_rule = Rule {
            re: password_assign_re.clone(),
            kind: RuleKind::Password,
        };

        let userinfo_re = rx(
            r#"(?i)(\b[a-z][a-z0-9+.-]*://)(?:[^/\s@"':]+:[^/\s@"']+|[^/\s@"':]{20,})@"#,
        );
        let query_secret_re = rx(
            r#"(?i)([?&](?:api[_-]?key|apikey|key|token|access[_-]?token|signature|secret|password|passwd|pwd|sessionid)=)[^&\s"'#]+"#,
        );
        let query_short_re = rx(
            r#"(?i)([?&](?:auth|sig|session|sid|code|tok)=)[^&\s"'#]{16,}"#,
        );
        let cookie_header_re = rx(r"(?i)(\b(?:set-)?cookie\s*:\s*)[^\r\n]+");
        let session_set_re = rx(
            r#"(?i)(\b(?:sessionid|session[_-]?token|csrf[_-]?token)\s*=\s*)[^\s;&"']{3,}"#,
        );
        let cookie_pair_re = rx(
            r#"(?i)(\b(?:session|sid|tok)\s*=\s*)[^\s;&"']{3,}"#,
        );
        let labelled_api_re = rx(
            r#"(?i)(\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret)\b["']?\s*[:=]\s*["']?)[^\s"']{6,}"#,
        );
        let prose_secret_re = rx(
            r#"(?i)(\b(?:password|passcode|passphrase|pin|gate\s*code|locker\s*code|passport(?:\s*number)?|card\s*number|account\s*number|aadhaar|aadhar|ssn|code)\b\s*(?:is|=|:)\s*["']?)(\d{2,}(?:[ \-]\d{2,})+|[^\s"',.]{4,})"#,
        );
        let bare_pin_re = rx(
            r#"(?i)(\b(?:atm\s*pin|pin|passcode)\b\s+)(\d{4,8})\b"#,
        );
        let bearer_re = rx(r#"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{10,}"#);
        let auth_header_6_re = rx(
            r#"(?i)(\b(?:proxy-)?authorization\s*[:=]\s*["']?(?:basic|bearer|token|digest|apikey|hmac)?\s*)([A-Za-z0-9._~+/=:-]{6,})"#,
        );
        let x_header_re = rx(
            r#"(?i)(\bx-(?:api|auth|access|goog-api)[a-z-]*(?:key|token)\s*[:=]\s*["']?)[^\s"',;]{6,}"#,
        );
        let conn_string_re = rx(
            r#"(?i)((?:\b(?:server|host|data source|uid|user id)=[^;\r\n]*;\s*)?\b(?:pwd|password|pass)=)[^;\s"']{1,}"#,
        );
        let db_url_userinfo_re = rx(
            r#"(?i)(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqps?|mssql|sqlserver|oracle|clickhouse|ftps?|sftp|smtps?|imaps?)://[^\s:/@]*:)[^\s@/]+@"#,
        );
        let json_key_re = rx(
            r#"(?i)(["'](?:[a-z0-9_.-]*(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|credential)s?)["']\s*:\s*["'])[^"'\r\n]{6,}"#,
        );
        let env_style_re = rx(
            r#"(\b[A-Z][A-Z0-9_]*(?:API_?KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIALS?)\s*=\s*["']?)[^\s"']{6,}"#,
        );
        let cut_short_re = rx(
            r#"\b(?:sk-ant-|sk-or-v1-|sk-proj-|sk-|hf_|gh[pousr]_|github_pat_|glpat-|nvapi-|gsk_|xox[baprs]-|AIza|AKIA|npm_)[A-Za-z0-9_-]{6,}(?:\.{2,}|…|\*{2,}|x{4,})"#,
        );

        let patterns = vec![
            whole(r"\bgsk_[A-Za-z0-9]{20,}"),
            whole(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
            whole(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
            Rule {
                re: userinfo_re,
                kind: RuleKind::Group1At,
            },
            Rule {
                re: query_secret_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: query_short_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: cookie_header_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: session_set_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: cookie_pair_re,
                kind: RuleKind::CookieNoQuery,
            },
            password_rule.clone(),
            Rule {
                re: labelled_api_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: prose_secret_re,
                kind: RuleKind::ProseSecret,
            },
            Rule {
                re: bare_pin_re,
                kind: RuleKind::Group1,
            },
            whole(r#"\bgh[pousr]_[A-Za-z0-9]{20,}\b"#),
            whole(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
            Rule {
                re: bearer_re,
                kind: RuleKind::Group1,
            },
            whole(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
            generic_prefix_rule.clone(),
            Rule {
                re: auth_header_6_re,
                kind: RuleKind::AuthHeader,
            },
            Rule {
                re: x_header_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: conn_string_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: db_url_userinfo_re,
                kind: RuleKind::Group1At,
            },
            Rule {
                re: json_key_re,
                kind: RuleKind::Group1,
            },
            Rule {
                re: env_style_re,
                kind: RuleKind::Group1,
            },
            named_prefix_rule.clone(),
            Rule {
                re: cut_short_re,
                kind: RuleKind::Whole,
            },
        ];

        let mut key_shapes = vec![
            whole(r"\bgsk_[A-Za-z0-9]{20,}"),
            whole(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
            whole(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
            whole(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
            whole(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
            whole(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
            generic_prefix_rule.clone(),
            whole(r"\b1//0[A-Za-z0-9_-]{30,}"),
            whole(r"\bGOCSPX-[A-Za-z0-9_-]{20,}"),
            whole(r"\bhttps://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{20,}"),
            whole(
                r#"(?i)\bhttps://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]{20,}"#,
            ),
            Rule {
                re: rx(r"\b[MNO][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}"),
                kind: RuleKind::DiscordBot,
            },
            whole(r"\bhv[sbr]\.[A-Za-z0-9_-]{20,}"),
            whole(r"\bATATT3[A-Za-z0-9_=-]{20,}"),
            whole(r"\bsb(?:p|_secret)_[A-Za-z0-9_-]{32,}"),
            whole(r"\bshp(?:at|ss|ca|pa)_[0-9a-fA-F]{32}\b"),
            whole(r"\bSK[0-9a-f]{32}\b"),
            whole(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
            whole(r"\bAGE-SECRET-KEY-1[0-9A-Z]{58}\b"),
            whole(r"\bPMAK-[0-9a-f]{24}-[0-9a-f]{34}\b"),
            whole(r"\bNRAK-[A-Z0-9]{27}\b"),
            whole(r"\bdapi[0-9a-f]{32}(?:-\d)?\b"),
            whole(r"\bwhsec_[A-Za-z0-9+/=]{24,}"),
            whole(r"\bxapp-\d-[A-Za-z0-9-]{20,}"),
            whole(r"\b(?:pplx|xai)-[A-Za-z0-9]{32,}"),
            whole(r"\bsntry[su]_[A-Za-z0-9_=+/-]{30,}"),
            Rule {
                re: rx(r"\b((?:dckr_pat|lin_api|ntn|figd|glsa|glc|r8)_)([A-Za-z0-9_-]{20,})"),
                kind: RuleKind::VendorDigit,
            },
            whole(r"\bpypi-AgE[A-Za-z0-9_-]{50,}"),
            whole(r"\bdo[opr]_v1_[0-9a-f]{64}\b"),
            Rule {
                re: rx(r"[A-Za-z0-9_-]{20,}@"),
                kind: RuleKind::UrlAtToken,
            },
        ];
        // Keep the two name lookups explicit: named shapes are not key shapes
        // for redact_credentials, but are part of the chat-reply scrub.
        let _ = &mut key_shapes;

        let mut chat_shapes = key_shapes.clone();
        chat_shapes.push(named_prefix_rule.clone());

        let cred_classes = vec![
            Rule {
                re: rx(
                    r#"(?i)(\b[a-z][a-z0-9+.-]*://[^/\s@"'{}]*:)[^/\s@"'{}]{1,}@"#,
                ),
                kind: RuleKind::Group1At,
            },
            Rule {
                re: rx(
                    r#"(?i)(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|mssql|sqlserver|oracle|clickhouse|amqps?|jdbc:[a-z0-9]+)://[^\s"'<>]*?[?&](?:password|passwd|pwd)=)[^&\s"'<>]+"#,
                ),
                kind: RuleKind::Group1,
            },
            Rule {
                re: rx(r#"(?i)(\bAccountKey=)[A-Za-z0-9+/=]{8,}"#),
                kind: RuleKind::Group1,
            },
            Rule {
                re: rx(
                    r#"(?i)(\b(?:proxy-)?authorization\s*[:=]\s*(?:(?:basic|bearer|digest|token|apikey|hmac)\s*)?)([A-Za-z0-9._~+/=:-]{4,})"#,
                ),
                kind: RuleKind::AuthHeader,
            },
            Rule {
                re: rx(
                    r#"(?i)(\b(?:x-api-key|x-auth-token|x-amz-security-token|x-goog-api-key|api-key|x-csrf-token|x-xsrf-token)\s*[:=]\s*)([^\s"',;]+)"#,
                ),
                kind: RuleKind::Group1NoRedacted,
            },
            Rule {
                re: rx(
                    r#"(?i)(\b(?:api[_-]?key|apikey|access[_-]?key|secret[_-]?key|client[_-]?secret|auth[_-]?token|access[_-]?token|refresh[_-]?token|private[_-]?key|credential|token|secret|passwd|password|pwd)\b["']?\s*[:=]\s*["']?)([A-Za-z0-9_\-+/=.~:]{8,})"#,
                ),
                kind: RuleKind::CredGenericValue,
            },
            Rule {
                re: rx(
                    r#"(?i)(\b(?:api[_-]?key|apikey|access[_-]?key|secret[_-]?key|client[_-]?secret|auth[_-]?token|access[_-]?token|refresh[_-]?token|private[_-]?key|credential|token|secret)\b["']?\s*[:=]\s*["']?)([A-Za-z0-9]+)"#,
                ),
                kind: RuleKind::CredHexValue,
            },
            password_rule.clone(),
            Rule {
                re: rx(
                    r#"(?:sk-ant-|sk-or-v1-|sk-proj-|sk-|hf_|gh[pousr]_|github_pat_|glpat-|nvapi-|gsk_|xox[baprs]-|AIza|AKIA|ASIA|npm_|SG\.|ya29\.|dop_v1_|xapp-)[A-Za-z0-9_-]{6,}"#,
                ),
                kind: RuleKind::NoWordBeforeWhole,
            },
        ];

        let entropy_run = rx(r"[A-Za-z0-9_+-]{24,}");
        let b64_run = rx(r"[A-Za-z0-9+][A-Za-z0-9+/]{22,}[A-Za-z0-9+]={0,2}");

        Self {
            pw_keyword,
            key_keyword,
            strong_keyword,
            glued_env,
            env_lookup_value,
            path_or_var_value,
            call_value,
            name_value,
            password_assign_re,
            placeholder,
            held,
            pem_begin,
            pem_end,
            ssn_re,
            card_re,
            card_groups,
            stamp,
            ingest_pass_re,
            ingest_key_extra,
            generic_prefix,
            named_prefixes,
            generic_prefix_rule,
            named_prefix_rule,
            patterns,
            key_shapes,
            chat_shapes,
            cred_classes,
            entropy_run,
            b64_run,
        }
    }
}

fn patterns() -> &'static Patterns {
    static PATTERNS: OnceLock<Patterns> = OnceLock::new();
    PATTERNS.get_or_init(Patterns::new)
}

fn char_before(text: &str, byte_pos: usize) -> Option<char> {
    text[..byte_pos].chars().next_back()
}

fn char_after(text: &str, byte_pos: usize) -> Option<char> {
    text[byte_pos..].chars().next()
}

fn sub_captures<F>(text: &str, re: &Regex, mut f: F) -> (String, usize)
where
    F: FnMut(&Captures<'_>, &str) -> Option<String>,
{
    let mut out = String::new();
    let mut last = 0usize;
    let mut count = 0usize;
    for caps in re.captures_iter(text) {
        let m = match caps.get(0) {
            Some(m) => m,
            None => continue,
        };
        out.push_str(&text[last..m.start()]);
        match f(&caps, text) {
            Some(rep) => {
                count += 1;
                out.push_str(&rep);
            }
            None => out.push_str(m.as_str()),
        }
        last = m.end();
    }
    out.push_str(&text[last..]);
    (out, count)
}

fn trim_quotes(s: &str) -> &str {
    s.trim_matches(|c| c == '"' || c == '\'')
}

fn looks_like_opaque_credential(value: &str) -> bool {
    if value == "***" || value.starts_with("[REDACTED") || value.starts_with("«redacted") {
        return true;
    }
    let n = value.chars().count();
    if n >= 16 && value.chars().all(|c| c.is_ascii_hexdigit()) {
        return true;
    }
    if n >= 20
        && value
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || "_./+=-".contains(c))
    {
        return true;
    }
    if n < 12 {
        return false;
    }
    let has = |pred: fn(char) -> bool| value.chars().any(pred);
    let mut kinds = 0usize;
    if has(|c| c.is_ascii_lowercase()) {
        kinds += 1;
    }
    if has(|c| c.is_ascii_uppercase()) {
        kinds += 1;
    }
    if has(|c| c.is_ascii_digit()) {
        kinds += 1;
    }
    kinds >= 2
}

pub fn should_redact_assignment(key: &str, value: &str) -> bool {
    let p = patterns();
    if p.env_lookup_value.is_match(value) {
        return false;
    }
    if p.name_value.is_match(value) {
        return false;
    }
    if p.call_value.is_match(value) {
        return false;
    }
    if value == "***" || value.starts_with("[REDACTED") || value.starts_with("«redacted") {
        return false;
    }
    if matches!(
        value.to_ascii_lowercase().as_str(),
        "true" | "false" | "yes" | "no" | "on" | "off" | "null" | "none"
    ) {
        return false;
    }
    let password_key = p.pw_keyword.is_match(key);
    if p.path_or_var_value.is_match(value) && !password_key {
        return false;
    }
    if password_key || p.strong_keyword.is_match(key) || p.glued_env.is_match(key) {
        return true;
    }
    looks_like_opaque_credential(value)
}

fn password_assign_sub(caps: &Captures<'_>) -> String {
    let p = patterns();
    let original = caps.get(0).map(|m| m.as_str()).unwrap_or("");
    let label = match caps.get(1) {
        Some(m) => m.as_str(),
        None => return original.to_string(),
    };
    let val = match caps.name("val") {
        Some(m) => m.as_str(),
        None => return original.to_string(),
    };
    let quoted = matches!(label.trim_end().chars().next_back(), Some('"') | Some('\''));
    let vlen = val.chars().count();
    if !quoted && vlen < 10 && !(vlen >= 4 && val.chars().any(|c| c.is_ascii_digit())) {
        return original.to_string();
    }
    if quoted && (p.pw_keyword.is_match(label) || p.key_keyword.is_match(label)) {
        return format!("{label}{REDACTED}");
    }
    if !should_redact_assignment(label, trim_quotes(val)) {
        return original.to_string();
    }
    format!("{label}{REDACTED}")
}

fn marker_prefix(marker: &str) -> String {
    marker.chars().take(7).collect()
}

fn is_assign_key_start(c: char) -> bool {
    c.is_ascii_alphabetic() || c == '_'
}

fn is_assign_key_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-')
}

fn skip_ws(text: &str, mut i: usize) -> usize {
    while let Some(c) = char_at(text, i) {
        if c.is_whitespace() {
            i += c.len_utf8();
        } else {
            break;
        }
    }
    i
}

fn char_at(text: &str, i: usize) -> Option<char> {
    if i >= text.len() {
        return None;
    }
    text.get(i..).and_then(|s| s.chars().next())
}

/// Python `"[^"\n]{1,200}"` / `'[^'\n]{1,200}'`, including the closing quote.
fn quoted_val_end(text: &str, start: usize, quote: char) -> Option<usize> {
    if char_at(text, start) != Some(quote) {
        return None;
    }
    let mut p = start + quote.len_utf8();
    let mut count = 0usize;
    while p < text.len() && count < 200 {
        let c = match char_at(text, p) {
            Some(c) => c,
            None => break,
        };
        if c == quote || c == '\n' {
            break;
        }
        p += c.len_utf8();
        count += 1;
    }
    if count >= 1 && char_at(text, p) == Some(quote) {
        Some(p + quote.len_utf8())
    } else {
        None
    }
}

/// Find the next `_ASSIGN_EQ` match: returns (match_start, key_end, val_start, val_end).
fn find_assign_eq(text: &str, from: usize) -> Option<(usize, usize, usize, usize)> {
    let len = text.len();
    let mut i = from;
    while i < len {
        let c = match char_at(text, i) {
            Some(c) => c,
            None => break,
        };
        if !is_assign_key_start(c) {
            i += c.len_utf8();
            continue;
        }
        let mut j = i + 1;
        let mut kcount = 1usize;
        while j < len && kcount < 61 {
            let kc = match char_at(text, j) {
                Some(c) => c,
                None => break,
            };
            if is_assign_key_char(kc) {
                j += kc.len_utf8();
                kcount += 1;
            } else {
                break;
            }
        }
        let key_end = j;
        let mut k = skip_ws(text, key_end);
        if char_at(text, k) == Some('=') {
            k += 1;
            k = skip_ws(text, k);
            let val_start = k;
            let mut val_end = quoted_val_end(text, k, '"')
                .or_else(|| quoted_val_end(text, k, '\''));
            if val_end.is_none() {
                let mut p = k;
                let mut count = 0usize;
                while p < len && count < 200 {
                    let vc = match char_at(text, p) {
                        Some(c) => c,
                        None => break,
                    };
                    let allowed = if vc == '#' {
                        match char_before(text, p) {
                            Some(prev) => !(prev.is_whitespace() || prev == '='),
                            None => false,
                        }
                    } else {
                        !(vc.is_whitespace() || matches!(vc, ',' | ';' | ')' | '&'))
                    };
                    if !allowed {
                        break;
                    }
                    p += vc.len_utf8();
                    count += 1;
                }
                if count >= 1 {
                    val_end = Some(p);
                }
            }
            if let Some(end) = val_end {
                return Some((i, key_end, val_start, end));
            }
        }
        i += c.len_utf8();
    }
    None
}

/// Find the next `_ASSIGN_COLON` match:
/// (match_start, key_start, key_end, val_start, val_end, match_end, key_quote, val_quote).
fn find_assign_colon(
    text: &str,
    from: usize,
) -> Option<(usize, usize, usize, usize, usize, usize, char, char)> {
    let len = text.len();
    let mut i = from;
    while i < len {
        let qk = match char_at(text, i) {
            Some(c) if c == '"' || c == '\'' => c,
            Some(c) => {
                i += c.len_utf8();
                continue;
            }
            None => break,
        };
        let key_start = i + qk.len_utf8();
        let first = match char_at(text, key_start) {
            Some(c) if is_assign_key_start(c) => c,
            _ => {
                i += qk.len_utf8();
                continue;
            }
        };
        let mut j = key_start + first.len_utf8();
        let mut kcount = 1usize;
        while j < len && kcount < 61 {
            let kc = match char_at(text, j) {
                Some(c) => c,
                None => break,
            };
            if is_assign_key_char(kc) {
                j += kc.len_utf8();
                kcount += 1;
            } else {
                break;
            }
        }
        let key_end = j;
        if char_at(text, key_end) == Some(qk) {
            let mut k = key_end + qk.len_utf8();
            k = skip_ws(text, k);
            if char_at(text, k) == Some(':') {
                k += 1;
                k = skip_ws(text, k);
                if let Some(qv) = char_at(text, k) {
                    if qv == '"' || qv == '\'' {
                        let val_start = k + qv.len_utf8();
                        let mut p = val_start;
                        let mut count = 0usize;
                        while p < len && count < 200 {
                            let vc = match char_at(text, p) {
                                Some(c) => c,
                                None => break,
                            };
                            if vc == '"' || vc == '\'' || vc == '\n' {
                                break;
                            }
                            p += vc.len_utf8();
                            count += 1;
                        }
                        if count >= 1 && char_at(text, p) == Some(qv) {
                            let match_end = p + qv.len_utf8();
                            return Some((
                                i, key_start, key_end, val_start, p, match_end, qk, qv,
                            ));
                        }
                    }
                }
            }
        }
        i += qk.len_utf8();
    }
    None
}

fn redact_assignments_impl(
    text: &str,
    marker: &str,
    label_ok: Option<&dyn Fn(&str) -> bool>,
) -> (String, usize) {
    let p = patterns();
    let prefix = marker_prefix(marker);

    let mut out = String::new();
    let mut last = 0usize;
    let mut search = 0usize;
    let mut count = 0usize;
    while let Some((start, key_end, val_start, val_end)) = find_assign_eq(text, search) {
        let key = &text[start..key_end];
        let val = &text[val_start..val_end];
        out.push_str(&text[last..start]);
        let recognised = p.key_keyword.is_match(key)
            || p.pw_keyword.is_match(key)
            || p.strong_keyword.is_match(key)
            || p.glued_env.is_match(key);
        let mut allowed = recognised;
        if allowed {
            if let Some(ok) = label_ok {
                if !ok(key)
                    || val.contains(marker)
                    || val
                        .trim_start_matches(|c| c == '"' || c == '\'')
                        .starts_with(prefix.as_str())
                {
                    allowed = false;
                }
            }
        }
        let mut replacement: Option<String> = None;
        if allowed {
            let in_query = matches!(char_before(text, start), Some('?') | Some('&'));
            let clean = trim_quotes(val);
            let passes = if in_query && !p.pw_keyword.is_match(key) {
                looks_like_opaque_credential(clean)
            } else {
                should_redact_assignment(key, clean)
            };
            if passes {
                let q = match val.chars().next() {
                    Some('"') => "\"",
                    Some('\'') => "'",
                    _ => "",
                };
                replacement = Some(format!("{key}={q}{marker}{q}"));
            }
        }
        match replacement {
            Some(r) => {
                count += 1;
                out.push_str(&r);
            }
            None => out.push_str(&text[start..val_end]),
        }
        last = val_end;
        search = val_end;
    }
    out.push_str(&text[last..]);

    let after_eq = out;
    let mut out2 = String::new();
    let mut last = 0usize;
    let mut search = 0usize;
    while let Some((start, key_start, key_end, val_start, val_end, match_end, qk, qv)) =
        find_assign_colon(&after_eq, search)
    {
        let key = &after_eq[key_start..key_end];
        let val = &after_eq[val_start..val_end];
        out2.push_str(&after_eq[last..start]);
        let recognised = p.pw_keyword.is_match(key)
            || p.key_keyword.is_match(key)
            || p.strong_keyword.is_match(key);
        let mut allowed = recognised;
        if allowed {
            if let Some(ok) = label_ok {
                if !ok(key) || val.contains(marker) {
                    allowed = false;
                }
            }
        }
        let mut replacement: Option<String> = None;
        if allowed && should_redact_assignment(key, val) {
            replacement = Some(format!("{qk}{key}{qk}: {qv}{marker}{qv}"));
        }
        match replacement {
            Some(r) => {
                count += 1;
                out2.push_str(&r);
            }
            None => out2.push_str(&after_eq[start..match_end]),
        }
        last = match_end;
        search = match_end;
    }
    out2.push_str(&after_eq[last..]);
    (out2, count)
}

fn starts_ci(s: &str, ascii_prefix: &str) -> bool {
    s.as_bytes()
        .get(..ascii_prefix.len())
        .map(|b| b.eq_ignore_ascii_case(ascii_prefix.as_bytes()))
        .unwrap_or(false)
}

fn word_or_dot_before(text: &str, pos: usize) -> bool {
    match char_before(text, pos) {
        Some(c) => c == '.' || c == '_' || c.is_alphanumeric(),
        None => false,
    }
}

fn floor_boundary(s: &str, mut i: usize) -> usize {
    i = i.min(s.len());
    while i > 0 && !s.is_char_boundary(i) {
        i -= 1;
    }
    i
}

fn ceil_boundary(s: &str, mut i: usize) -> usize {
    i = i.min(s.len());
    while i < s.len() && !s.is_char_boundary(i) {
        i += 1;
    }
    i
}

fn apply_rule(text: &str, rule: &Rule, marker: &str) -> (String, usize) {
    let p = patterns();
    sub_captures(text, &rule.re, |caps, full| {
        let m = caps.get(0)?;
        match rule.kind {
            RuleKind::Whole => Some(marker.to_string()),
            RuleKind::Group1 => {
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}"))
            }
            RuleKind::Group1At => {
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}@"))
            }
            RuleKind::Password => Some(password_assign_sub(caps)),
            RuleKind::ProseSecret => {
                if matches!(char_before(full, m.start()), Some('?') | Some('&')) {
                    return None;
                }
                let val = caps.get(2)?.as_str();
                let vlen = val.chars().count();
                if !val.chars().any(|c| c.is_ascii_digit()) && vlen < 10 {
                    return None;
                }
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}"))
            }
            RuleKind::CookieNoQuery => {
                if matches!(char_before(full, m.start()), Some('?') | Some('&')) {
                    return None;
                }
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}"))
            }
            RuleKind::GenericPrefix => {
                let s = m.as_str();
                if s.starts_with("AIza") {
                    if let Some(ch) = char_after(full, m.end()) {
                        if ch.is_ascii_alphanumeric() || ch == '_' || ch == '-' {
                            return None;
                        }
                    }
                }
                Some(marker.to_string())
            }
            RuleKind::DiscordBot => {
                let s = m.as_str();
                let first = s.split('.').next().unwrap_or("");
                if !first.chars().skip(1).any(|c| c.is_ascii_digit()) {
                    return None;
                }
                if let Some(ch) = char_after(full, m.end()) {
                    if ch.is_ascii_alphanumeric() || ch == '_' || ch == '-' {
                        return None;
                    }
                }
                Some(marker.to_string())
            }
            RuleKind::VendorDigit => {
                let tail = caps.get(2)?.as_str();
                if !tail.chars().any(|c| c.is_ascii_digit()) {
                    return None;
                }
                Some(marker.to_string())
            }
            RuleKind::UrlAtToken => {
                let before = &full[..m.start()];
                if !(before.ends_with("http://") || before.ends_with("https://")) {
                    return None;
                }
                Some(format!("{marker}@"))
            }
            RuleKind::AuthHeader => {
                let value = caps.get(2)?.as_str();
                if ["basic", "bearer", "digest", "token", "apikey", "hmac"]
                    .iter()
                    .any(|s| value.eq_ignore_ascii_case(s))
                    || starts_ci(value, "[redacted")
                {
                    return None;
                }
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}"))
            }
            RuleKind::CredGenericValue => {
                if word_or_dot_before(full, m.start()) {
                    return None;
                }
                let value = caps.get(2)?.as_str();
                let has_digit = value.chars().any(|c| c.is_ascii_digit());
                let has_upper = value.chars().any(|c| c.is_ascii_uppercase());
                let has_lower = value.chars().any(|c| c.is_ascii_lowercase());
                if !(has_digit && has_upper && has_lower) {
                    return None;
                }
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}"))
            }
            RuleKind::CredHexValue => {
                if word_or_dot_before(full, m.start()) {
                    return None;
                }
                let value = caps.get(2)?.as_str();
                let n = value.chars().count();
                let all_hex = value.chars().all(|c| c.is_ascii_hexdigit());
                if !((all_hex && n >= 16) || n >= 24) {
                    return None;
                }
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                Some(format!("{g}{marker}"))
            }
            RuleKind::Group1NoRedacted => {
                let g = caps.get(1).map(|x| x.as_str()).unwrap_or("");
                let value = &m.as_str()[g.len()..];
                if starts_ci(value, "[redacted") {
                    return None;
                }
                Some(format!("{g}{marker}"))
            }
            RuleKind::NoWordBeforeWhole => {
                if let Some(ch) = char_before(full, m.start()) {
                    if ch.is_ascii_alphanumeric() || ch == '_' {
                        return None;
                    }
                }
                Some(marker.to_string())
            }
        }
    })
}

fn apply_rules(text: &str, rules: &[Rule], marker: &str) -> (String, usize) {
    let mut out = text.to_string();
    let mut count = 0usize;
    for rule in rules {
        let (next, n) = apply_rule(&out, rule, marker);
        out = next;
        count += n;
    }
    (out, count)
}

fn sub_shapes(text: &str, shapes: &[Rule], repl: &str) -> (String, usize) {
    apply_rules(text, shapes, repl)
}

fn redact_pem(text: &str) -> String {
    if !text.contains("-----BEGIN") {
        return text.to_string();
    }
    let p = patterns();
    let mut out = String::new();
    let mut pos = 0usize;
    let n = text.len();
    loop {
        let rel = match text[pos..].find("-----BEGIN") {
            Some(i) => i,
            None => break,
        };
        let i = pos + rel;
        let slice = &text[i..];
        let m = match p.pem_begin.find(slice) {
            Some(m) if m.start() == 0 => m,
            _ => {
                let end = (i + 10).min(n);
                out.push_str(&text[pos..end]);
                pos = end;
                continue;
            }
        };
        let header_end = i + m.end();
        let limit = ceil_boundary(text, header_end.saturating_add(PEM_CAP));
        let search_end = floor_boundary(text, limit.saturating_add(60));
        let end = if header_end <= search_end {
            let tail = &text[header_end..search_end];
            match p.pem_end.find(tail) {
                Some(e) => header_end + e.end(),
                None => limit,
            }
        } else {
            limit
        };
        out.push_str(&text[pos..i]);
        out.push_str(REDACTED);
        pos = end;
        if pos < i {
            break;
        }
    }
    out.push_str(&text[pos..]);
    out
}

pub fn hold_placeholders(text: &str) -> (String, Vec<String>) {
    let p = patterns();
    let mut held = Vec::new();
    let mut out = String::new();
    let mut last = 0usize;
    for m in p.held.find_iter(text) {
        out.push_str(&text[last..m.start()]);
        let idx = held.len();
        held.push(m.as_str().to_string());
        out.push_str(&format!("\x00ph{idx}\x00"));
        last = m.end();
    }
    out.push_str(&text[last..]);
    (out, held)
}

pub fn release_placeholders(text: &str, held: &[String]) -> String {
    let mut out = text.to_string();
    for (i, ph) in held.iter().enumerate() {
        out = out.replace(&format!("\x00ph{i}\x00"), ph);
    }
    out
}

pub fn redact_literals(text: &str) -> String {
    if text.is_empty() {
        return text.to_string();
    }
    let mut out = replace_literals(text);
    out = redact_pem(&out);
    let (held_out, held) = hold_placeholders(&out);
    let p = patterns();
    out = sub_shapes(&held_out, &p.chat_shapes, REDACTED).0;
    release_placeholders(&out, &held)
}

fn scrub_credential_classes(text: &str) -> String {
    let p = patterns();
    let mut out = sub_shapes(text, &p.key_shapes, REDACTED).0;
    out = redact_assignments_impl(&out, REDACTED, None).0;
    out = apply_rules(&out, &p.cred_classes, REDACTED).0;

    let mut changed = String::new();
    let mut last = 0usize;
    for m in p.entropy_run.find_iter(&out) {
        let start = m.start();
        let end = m.end();
        let left_ok = char_before(&out, start)
            .map(|c| !(c.is_ascii_alphanumeric() || "_/.:=+-".contains(c)))
            .unwrap_or(true);
        let right = char_after(&out, end);
        let right_ok = match right {
            None => true,
            Some(c) if c.is_ascii_alphanumeric() || "_+=/-".contains(c) => false,
            Some('.') => !matches!(char_after(&out, end + 1), Some(c) if c.is_ascii_alphanumeric()),
            Some(_) => true,
        };
        changed.push_str(&out[last..start]);
        if left_ok && right_ok && looks_random(m.as_str()) {
            changed.push_str(REDACTED);
        } else {
            changed.push_str(m.as_str());
        }
        last = end;
    }
    changed.push_str(&out[last..]);
    out = changed;

    let mut changed = String::new();
    let mut last = 0usize;
    for m in p.b64_run.find_iter(&out) {
        let start = m.start();
        let end = m.end();
        let left_ok = char_before(&out, start)
            .map(|c| !(c.is_ascii_alphanumeric() || "_/.:=+-".contains(c)))
            .unwrap_or(true);
        let right = char_after(&out, end);
        let right_ok = match right {
            None => true,
            Some(c) if c.is_ascii_alphanumeric() || "_+/=-".contains(c) => false,
            Some('.') => !matches!(char_after(&out, end + 1), Some(c) if c.is_ascii_alphanumeric()),
            Some(_) => true,
        };
        let s = m.as_str();
        changed.push_str(&out[last..start]);
        if left_ok && right_ok && (s.contains('/') || s.contains('+')) && looks_random(s) {
            changed.push_str(REDACTED);
        } else {
            changed.push_str(s);
        }
        last = end;
    }
    changed.push_str(&out[last..]);
    changed
}

pub fn has_key_shape(text: &str) -> bool {
    let p = patterns();
    if p.pem_begin.is_match(text) {
        return true;
    }
    p.key_shapes
        .iter()
        .any(|rule| apply_rule(text, rule, REDACTED).1 > 0)
}

pub fn redact(text: &str) -> String {
    if text.is_empty() {
        return text.to_string();
    }
    let p = patterns();
    let (held_out, held) = hold_placeholders(text);
    let mut out = replace_literals(&held_out);
    out = redact_pem(&out);
    out = crate::secrets::scrub(&out);
    out = redact_assignments_impl(&out, REDACTED, None).0;
    for rule in &p.patterns {
        out = apply_rule(&out, rule, REDACTED).0;
    }
    out = scrub_credential_classes(&out);
    out = scrub_cards(&out);
    release_placeholders(&out, &held)
}

pub fn redact_credentials(text: &str) -> String {
    if text.is_empty() {
        return text.to_string();
    }
    let p = patterns();
    let (held_out, held) = hold_placeholders(text);
    let mut out = replace_literals(&held_out);
    out = redact_pem(&out);
    out = crate::secrets::scrub(&out);
    out = scrub_credential_classes(&out);
    out = p.ssn_re.replace_all(&out, REDACTED).into_owned();
    out = scrub_cards(&out);
    release_placeholders(&out, &held)
}

pub fn redact_egress(text: &str) -> String {
    if text.is_empty() {
        return text.to_string();
    }
    let p = patterns();
    let (held_out, held) = hold_placeholders(text);
    let mut out = replace_literals(&held_out);
    out = redact_pem(&out);
    out = crate::secrets::scrub(&out);
    out = scrub_credential_classes(&out);
    out = p.ssn_re.replace_all(&out, REDACTED).into_owned();
    out = scrub_cards(&out);
    release_placeholders(&out, &held)
}

fn ingest_key_label(label: &str) -> bool {
    let p = patterns();
    let trimmed = label.trim().trim_end_matches(|c| c == ':' || c == '=' || c == '"' || c == '\'' || c == ' ');
    if p.pw_keyword.is_match(trimmed) || p.ingest_pass_re.is_match(trimmed) {
        return false;
    }
    p.key_keyword.is_match(trimmed) || p.ingest_key_extra.is_match(trimmed)
}

pub fn scrub_ingest(text: &str) -> (String, usize) {
    if text.is_empty() {
        return (text.to_string(), 0);
    }
    let p = patterns();
    let (held_out, held) = hold_placeholders(text);
    let (mut out, n) = sub_shapes(&held_out, &p.chat_shapes, SECRET_MARKER);
    let mut count = n;
    let (assigned, n_assign) = redact_assignments_impl(&out, SECRET_MARKER, Some(&ingest_key_label));
    out = assigned;
    count += n_assign;

    let prefix = marker_prefix(SECRET_MARKER);
    let (labelled, n_lab) = sub_captures(&out, &p.password_assign_re, |caps, _full| {
        let label = caps.get(1)?.as_str();
        let val = caps.name("val")?.as_str();
        if !ingest_key_label(label) || val.contains(prefix.as_str()) {
            return None;
        }
        if password_assign_sub(caps) == caps.get(0)?.as_str() {
            return None;
        }
        Some(format!("{label}{SECRET_MARKER}"))
    });
    out = labelled;
    count += n_lab;
    (release_placeholders(&out, &held), count)
}

pub fn luhn_ok(digits: &str) -> bool {
    let mut tot = 0i32;
    let mut alt = false;
    for ch in digits.chars().rev() {
        let mut d = match ch.to_digit(10) {
            Some(v) => v as i32,
            None => return false,
        };
        if alt {
            d *= 2;
            if d > 9 {
                d -= 9;
            }
        }
        tot += d;
        alt = !alt;
    }
    tot % 10 == 0
}

pub fn _luhn_ok(digits: &str) -> bool {
    luhn_ok(digits)
}

pub fn is_card_number(digits: &str) -> bool {
    let n = digits.chars().count();
    CARD_MIN <= n && n <= CARD_MAX && luhn_ok(digits)
}

pub fn is_stamp(text: &str) -> bool {
    let p = patterns();
    let caps = match p.stamp.captures(text.trim()) {
        Some(c) => c,
        None => return false,
    };
    let num = |i: usize| -> Option<i32> { caps.get(i)?.as_str().parse::<i32>().ok() };
    let (_y, mo, d, h, mi, se) = match (
        num(1),
        num(2),
        num(3),
        num(4),
        num(5),
        num(6),
    ) {
        (Some(y), Some(mo), Some(d), Some(h), Some(mi), Some(se)) => (y, mo, d, h, mi, se),
        _ => return false,
    };
    (1..=12).contains(&mo)
        && (1..=31).contains(&d)
        && (0..=23).contains(&h)
        && (0..=59).contains(&mi)
        && (0..=59).contains(&se)
}

pub fn _is_stamp(text: &str) -> bool {
    is_stamp(text)
}

fn scrub_cards(text: &str) -> String {
    let p = patterns();
    sub_captures(text, &p.card_re, |caps, _full| {
        let m = caps.get(0)?;
        let s = m.as_str();
        if is_stamp(s) {
            return None;
        }
        let digits: String = s.chars().filter(|c| c.is_ascii_digit()).collect();
        if is_card_number(&digits) {
            Some(REDACTED.to_string())
        } else {
            None
        }
    })
    .0
}

fn card_group(text: &str) -> String {
    let p = patterns();
    sub_captures(text, &p.card_groups, |caps, _full| {
        let m = caps.get(0)?;
        let s = m.as_str();
        if is_stamp(s) {
            return None;
        }
        let digits: String = s.chars().filter(|c| c.is_ascii_digit()).collect();
        if digits.chars().count() < CARD_MIN || is_card_number(&digits) {
            Some(REDACTED.to_string())
        } else {
            None
        }
    })
    .0
}

pub fn log_text(text: &str) -> String {
    if text.is_empty() {
        return text.to_string();
    }
    card_group(&redact(text))
}

pub fn shannon_entropy(data: &str) -> f64 {
    if data.is_empty() {
        return 0.0;
    }
    let mut counts: HashMap<char, usize> = HashMap::new();
    let mut n = 0usize;
    for ch in data.chars() {
        *counts.entry(ch).or_insert(0) += 1;
        n += 1;
    }
    let nf = n as f64;
    -counts
        .values()
        .map(|&c| {
            let p = c as f64 / nf;
            p * p.log2()
        })
        .sum::<f64>()
}

fn structure(run: &str) -> f64 {
    let chars: Vec<char> = run.chars().collect();
    let mut good = 0usize;
    let mut i = 0usize;
    while i < chars.len() {
        let c = chars[i];
        let is_up = c.is_ascii_uppercase();
        let is_low = c.is_ascii_lowercase();
        let is_digit = c.is_ascii_digit();
        if is_low {
            let start = i;
            while i < chars.len() && chars[i].is_ascii_lowercase() {
                i += 1;
            }
            let seg_len = i - start;
            if seg_len >= 4 {
                good += seg_len;
            }
        } else if is_up && i + 1 < chars.len() && chars[i + 1].is_ascii_lowercase() {
            let start = i;
            i += 1;
            while i < chars.len() && chars[i].is_ascii_lowercase() {
                i += 1;
            }
            let seg_len = i - start;
            if seg_len >= 4 {
                good += seg_len;
            }
        } else if is_up {
            let start = i;
            let mut j = i;
            while j < chars.len() && chars[j].is_ascii_uppercase() {
                j += 1;
            }
            if j < chars.len() && chars[j].is_ascii_lowercase() && j - start > 1 {
                j -= 1;
            }
            i = j.max(start + 1);
            let seg_len = i - start;
            if seg_len >= 4 {
                good += seg_len;
            }
        } else if is_digit {
            let start = i;
            while i < chars.len() && chars[i].is_ascii_digit() {
                i += 1;
            }
            let seg_len = i - start;
            if seg_len >= 4 {
                good += seg_len;
            }
        } else {
            good += 1;
            i += 1;
        }
    }
    good as f64 / chars.len().max(1) as f64
}

fn is_cid(run: &str) -> bool {
    if run.chars().count() != 46 || !run.starts_with("Qm") {
        return false;
    }
    run[2..]
        .chars()
        .all(|c| c.is_ascii_alphanumeric() && !"0OIl".contains(c))
}

pub fn looks_random(run: &str) -> bool {
    let n = run.chars().count();
    if n < 24 || n > RUN_MAX {
        return false;
    }
    let lower = run.chars().any(|c| c.is_ascii_lowercase());
    let upper = run.chars().any(|c| c.is_ascii_uppercase());
    if !run.chars().any(|c| c.is_ascii_digit()) || !upper {
        return false;
    }
    if !lower && n < 32 {
        return false;
    }
    if run.chars().all(|c| c.is_ascii_hexdigit()) || is_cid(run) {
        return false;
    }
    let ceiling = (n.min(if lower { 64 } else { 36 }) as f64).log2();
    if shannon_entropy(run) < 0.8 * ceiling {
        return false;
    }
    structure(run) < 0.75
}

fn is_data_uri(v: &str) -> bool {
    v.as_bytes().len() >= 5 && v.as_bytes()[..5].eq_ignore_ascii_case(b"data:")
}

pub fn scrub_obj(v: &Value) -> (Value, usize) {
    fn walk(x: &Value, changed: &mut usize) -> Value {
        match x {
            Value::String(s) => {
                let y = redact(s);
                if y != *s {
                    *changed += 1;
                }
                Value::String(y)
            }
            Value::Object(map) => {
                let mut out = Map::new();
                for (k, val) in map {
                    out.insert(k.clone(), walk(val, changed));
                }
                Value::Object(out)
            }
            Value::Array(arr) => {
                Value::Array(arr.iter().map(|i| walk(i, changed)).collect())
            }
            other => other.clone(),
        }
    }
    let mut changed = 0usize;
    let out = walk(v, &mut changed);
    (out, changed)
}

pub fn scrub_messages(v: &Value) -> (Value, usize) {
    fn walk(x: &Value, key: Option<&str>, changed: &mut usize) -> Value {
        match x {
            Value::String(s) => {
                if s.chars().count() < 8
                    || is_data_uri(s)
                    || matches!(key, Some("id") | Some("tool_call_id"))
                {
                    return Value::String(s.clone());
                }
                let out = redact_egress(s);
                if out != *s {
                    *changed += 1;
                }
                Value::String(out)
            }
            Value::Object(map) => {
                if map.get("type").and_then(Value::as_str) == Some("image_url") {
                    return Value::Object(map.clone());
                }
                let mut out = Map::new();
                for (k, val) in map {
                    out.insert(k.clone(), walk(val, Some(k), changed));
                }
                Value::Object(out)
            }
            Value::Array(arr) => Value::Array(
                arr.iter()
                    .map(|i| walk(i, key, changed))
                    .collect(),
            ),
            other => other.clone(),
        }
    }
    let mut changed = 0usize;
    let out = walk(v, None, &mut changed);
    (out, changed)
}

pub fn scrub_log_obj(v: &Value) -> (Value, usize) {
    fn walk(x: &Value, changed: &mut usize) -> Value {
        match x {
            Value::String(s) => {
                let y = log_text(s);
                if y != *s {
                    *changed += 1;
                }
                Value::String(y)
            }
            Value::Object(map) => {
                let mut out = Map::new();
                for (k, val) in map {
                    out.insert(k.clone(), walk(val, changed));
                }
                Value::Object(out)
            }
            Value::Array(arr) => {
                Value::Array(arr.iter().map(|i| walk(i, changed)).collect())
            }
            Value::Number(n) => {
                let digits = if let Some(i) = n.as_i64() {
                    Some(i.unsigned_abs().to_string())
                } else {
                    n.as_u64().map(|u| u.to_string())
                };
                if let Some(d) = digits {
                    if is_card_number(&d) {
                        *changed += 1;
                        return Value::String(REDACTED.to_string());
                    }
                }
                x.clone()
            }
            other => other.clone(),
        }
    }
    let mut changed = 0usize;
    let out = walk(v, &mut changed);
    (out, changed)
}

fn io_error_text(e: &std::io::Error) -> String {
    let s = e.to_string();
    match s.rfind(" (os error ") {
        Some(i) => s[..i].to_string(),
        None => s,
    }
}

pub fn scrub_log_file<P: AsRef<Path>>(path: P, limit_bytes: usize) -> Result<usize, ScrubFailed> {
    let path = path.as_ref();
    let meta = match fs::metadata(path) {
        Ok(m) => m,
        Err(_) => return Ok(0),
    };
    if meta.len() as usize > limit_bytes {
        return Ok(0);
    }
    let raw = match fs::read_to_string(path) {
        Ok(s) => s,
        Err(_) => return Ok(0),
    };
    if raw.is_empty() {
        return Ok(0);
    }
    let mut out: Vec<String> = Vec::new();
    let mut changed = 0usize;
    for line in raw.lines() {
        let new_line = match serde_json::from_str::<Value>(line) {
            Ok(obj) => {
                let (obj2, n) = scrub_log_obj(&obj);
                if n > 0 {
                    serde_json::to_string(&obj2).unwrap_or_else(|_| line.to_string())
                } else {
                    line.to_string()
                }
            }
            Err(_) => log_text(line),
        };
        if new_line.as_str() != line {
            changed += 1;
            out.push(new_line);
        } else {
            out.push(line.to_string());
        }
    }
    if changed == 0 {
        return Ok(0);
    }
    let tmp = format!("{}.scrub", path.display());
    let body = format!("{}\n", out.join("\n"));
    if let Err(e) = fs::write(&tmp, body.as_bytes()) {
        let _ = fs::remove_file(&tmp);
        let base = path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or_else(|| path.to_str().unwrap_or("log"));
        return Err(ScrubFailed(format!("{base}: {}", io_error_text(&e))));
    }
    if let Err(e) = fs::rename(&tmp, path) {
        let _ = fs::remove_file(&tmp);
        let base = path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or_else(|| path.to_str().unwrap_or("log"));
        return Err(ScrubFailed(format!("{base}: {}", io_error_text(&e))));
    }
    Ok(changed)
}

pub fn scrub_logs<P: AsRef<Path>>(data_dir: P) -> Result<usize, ScrubFailed> {
    let dir = data_dir.as_ref();
    let mut changed = 0usize;
    let mut failed: Vec<String> = Vec::new();
    for name in ["log.jsonl", "log.jsonl.1"] {
        match scrub_log_file(dir.join(name), 8 * 1024 * 1024) {
            Ok(n) => changed += n,
            Err(e) => failed.push(e.0),
        }
    }
    if !failed.is_empty() {
        return Err(ScrubFailed(failed.join("; ")));
    }
    Ok(changed)
}

pub fn scrub_log_file_default<P: AsRef<Path>>(path: P) -> Result<usize, ScrubFailed> {
    scrub_log_file(path, 8 * 1024 * 1024)
}

pub fn cut<T: AsRef<str>>(text: T, n: usize) -> String {
    let red = redact(text.as_ref());
    red.chars().take(n).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn assignment_and_prose_rules() {
        for text in [
            "password = \"hunter2\"",
            "api_key: \"abc123\"",
            "client_secret=\"s3cr3t\"",
            "password: hunter2",
            "token=8f3kd9sKd0alsQ",
            "TOKEN=tok-from-env-777",
        ] {
            assert!(redact(text).contains("[redacted]"), "{text} => {}", redact(text));
        }
        assert_eq!(redact("CPU=30"), "CPU=30");
        assert_eq!(redact("KEYBOARD=us"), "KEYBOARD=us");
        assert_eq!(
            redact("SSH_AUTH_SOCK=$HOME/.ssh/agent.sock"),
            "SSH_AUTH_SOCK=$HOME/.ssh/agent.sock"
        );
        assert_eq!(
            redact("the password: it changed yesterday"),
            "the password: it changed yesterday"
        );
    }

    #[test]
    fn cards_and_stamps() {
        assert!(luhn_ok("20261223093614") || luhn_ok("20261223093638"));
        let name = "pre-migration-tasks.ack_sent-20261223-093638.db";
        assert_eq!(redact(name), name);
        assert_eq!(redact("pay with 4111 1111 1111 1111"), "pay with [redacted]");
        assert!(is_card_number("4111111111111111"));
        assert!(!is_card_number("1234567890123"));
    }

    #[test]
    fn placeholders_and_data_uri_survive() {
        let ph = "fill {{secret:SHOP_PASSWORD_LONG}} here";
        assert_eq!(redact(ph), ph);
        assert_eq!(redact_credentials(ph), ph);
        let uri = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB";
        assert_eq!(redact(uri), uri);
    }

    #[test]
    fn entropy_gate() {
        assert!(looks_random("A9f8K2mQ7pX4vB1nC6sD3gH5"));
        assert!(!looks_random("ThisIsAVeryLongJavaClassNameFactoryBean2"));
        assert!(!looks_random("QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG"));
    }

    #[test]
    fn log_object_scrubs_values_and_int_cards() {
        let (v, changed) = scrub_log_obj(&json!({"x": 4111111111111111i64, "y": "ok"}));
        assert_eq!(changed, 1);
        assert_eq!(v["x"], json!("[redacted]"));
        assert_eq!(v["y"], json!("ok"));
        assert_eq!(scrub_log_obj(&json!(41111111)), (json!(41111111), 0));
    }

    #[test]
    fn messages_keep_codes_and_skip_data() {
        let fake_gsk = format!("key {}{} here", "gsk_", "A".repeat(24));
        let msgs = json!([
            {"role": "user", "content": "the gate code is 4417, save it"},
            {"role": "user", "content": fake_gsk},
            {"type": "image_url", "image_url": {"url": "x"}}
        ]);
        let (out, changed) = scrub_messages(&msgs);
        assert!(changed >= 1);
        assert!(out[0]["content"].as_str().unwrap().contains("4417"));
        assert!(!out[1]["content"].as_str().unwrap().contains("gsk_"));
    }

    #[test]
    fn auth_header_with_hyphenated_token_is_redacted() {
        let out = redact("Authorization: Bearer token-abc123def456");
        assert!(!out.contains("token-abc123def456"), "{out}");
        assert!(out.contains("[redacted]"), "{out}");
        let out2 = redact_credentials("Authorization: basic.secret.jwt");
        assert!(!out2.contains("basic.secret.jwt"), "{out2}");
    }

    #[test]
    fn pem_with_multibyte_utf8_near_cap_does_not_panic() {
        let prefix = format!("-----BEG{} PRIVATE KEY-----\n", "IN");
        let body = "é".repeat(PEM_CAP / 2 + 50);
        let text = format!("{prefix}{body}\n-----END PRIVATE KEY-----");
        let out = redact(&text);
        assert!(out.contains("[redacted]"), "{out}");
    }

    #[test]
    fn secret_leak_table_shapes_and_benign_shapes() {
        let leaks: Vec<(&str, String, bool)> = vec![
            ("openai project", format!("sk-proj-{}", "aB1cD2eF".repeat(8)), true),
            ("anthropic", format!("sk-ant-api03-{}", "aB1cD2eF".repeat(10)), true),
            ("google api", format!("AIza{}", "aB1cD2eF90".repeat(3) + "AbCdE"), true),
            ("google oauth", format!("GOCSPX-{}", "aB1cD2eF90".repeat(3)), true),
            ("google refresh", format!("1//0g{}", "aB1cD2eF90".repeat(6)), true),
            ("github classic", format!("ghp_{}", "aB1cD2eF9".repeat(4)), true),
            ("github oauth", format!("{}_{}", "gho", "aB1cD2eF9".repeat(4)), true),
            ("github fine", format!("github_pat_11{}_{}", "aB1cD2eF90".repeat(2), "xY9zW8vU7t".repeat(5) + "AbCdEfGhI"), true),
            ("slack bot", format!("xo{}b-1234567890123-1234567890123-{}", "x", "aB1cD2eF".repeat(3)), true),
            ("slack refresh", format!("{}-{}-{}", "xoxe", "1", "aB1cD2eF90".repeat(14)), true),
            ("slack webhook", format!("https://hooks.slack.com/services/T0ABCDEF12/B0ABCDEF12/{}", "aB1cD2eF".repeat(3)), true),
            ("discord webhook", format!("https://discord.com/api/webhooks/1234567890123456/{}", "aB1cD2eF".repeat(8)), true),
            ("discord bot", format!("MTA{}.{}.{}", "aB1cD2eF90".repeat(2) + "xyz", "aB1cD2", "aB1cD2eF90".repeat(3) + "abcdefgh"), true),
            ("telegram bot", format!("123456789:AA{}", "aB1cD2eF90_".repeat(3)), true),
            ("aws key id", format!("AK{}AIOSFODNN7EXAMPLE", "I"), true),
            ("stripe live", format!("sk_live_51{}", "aB1cD2eF90".repeat(4)), true),
            ("stripe webhook", format!("whsec_{}", "aB1cD2eF".repeat(4)), true),
            ("jwt", format!("eyJ{}.eyJ{}.{}", "aB1cD2eF90".repeat(2), "aB1cD2eF90".repeat(3), "aB1cD2eF90".repeat(4) + "abc"), true),
            ("vault", format!("hvs.{}", "aB1cD2eF90".repeat(9)), true),
            ("atlassian", format!("ATATT3x{}={}", "aB1cD2eF90".repeat(15), "ABCDEF12"), true),
            ("supabase", format!("sbp_{}", "0123456789abcdef".repeat(2) + "01234567"), true),
            ("shopify", format!("shpss_{}", "0123456789abcdef".repeat(2)), true),
            ("twilio", format!("SK{}", "0123456789abcdef".repeat(2)), true),
            ("sendgrid", format!("SG.{}.{}", "aB1cD2eF90".repeat(2) + "xy", "aB1cD2eF90".repeat(4) + "xyz"), true),
            ("age", format!("AGE-SECRET-KEY-1{}", "ABCDEFGHIJ0123456789".repeat(2) + "ABCDEFGHIJKLMNOPQR"), true),
            ("postman", format!("PMAK-{}-{}", "0123456789abcdef01234567", "0123456789abcdef0123456789abcdef01"), true),
            ("new relic", format!("NRAK-{}", "ABCDEFGHI0123456789ABCDEFGH"), true),
            ("databricks", format!("dapi{}", "0123456789abcdef".repeat(2)), true),
            ("pem", format!("-----BEG{} OPENSSH PRIVATE KEY-----\nabcdefghij0123456789abcdefghij0123456789\n-----END OPENSSH PRIVATE KEY-----", "IN"), true),
            ("url userinfo", "https://admin:SecretPass1234@example.com/p".to_string(), false),
            ("postgres url", "postgresql://app:SecretPass123456@db.example.com/app".to_string(), false),
            ("dotenv secret", format!("SECRET_KEY_BASE={}", "0123456789abcdef".repeat(2) + "01234567"), false),
            ("dotenv hash", "DJANGO_SECRET=k#9xq!2mz@7vw$4pQ".to_string(), false),
            ("sentry dsn", format!("SENTRY_DSN=https://{}@o123456.ingest.sentry.io/1234567", "0123456789abcdef".repeat(2)), false),
            ("aws secret unlabelled", "k7P2m9Q4r1T6w/8xZ3b5N0c/4vY1h6J9d2F8g3K5".to_string(), false),
            ("b64 unlabelled", "a9B8c7D6e5F4g3H2i1J0+k9L8m7N6o5P4q3R2s1/t9U8v7W6".to_string(), false),
            ("urlsafe unlabelled", "a9B8c7D6e5F4g3H2i1J0_k9L8m7N6o5P4q3R2s1-t9U".to_string(), false),
        ];

        for (name, val, chat) in &leaks {
            let needle = if val.starts_with("-----BEGIN") {
                val.lines().nth(1).unwrap()
            } else if let Some((_, rhs)) = val.split_once('=') {
                if !val.starts_with("eyJ") && !val.starts_with("ATATT3") { rhs } else { val.as_str() }
            } else {
                val.as_str()
            };
            let needle = if needle.contains("://") && needle.contains('@') && !needle.contains("/api/") {
                let auth = needle.split("://").nth(1).unwrap().split('@').next().unwrap();
                auth.split(':').next_back().unwrap()
            } else {
                needle
            };
            let tail: String = needle.chars().rev().take(12).collect::<Vec<_>>().into_iter().rev().collect();
            let text = format!("here it is: {val} - keep it safe");
            for (label, out) in [
                ("redact", redact(&text)),
                ("redact_credentials", redact_credentials(&text)),
                ("redact_egress", redact_egress(&text)),
                ("log_text", log_text(&text)),
            ] {
                assert!(!out.contains(&tail), "{name} leaked via {label}: {out}");
            }
            if *chat {
                let out = redact_literals(&format!("Here is the key: {val}"));
                assert!(!out.contains(&tail), "{name} leaked via redact_literals: {out}");
            }
        }

        let end_tok = "a9B8c7D6e5F4g3H2i1J0_k9L8m7N6o5P4q3R2s1-";
        for s in [
            format!("the key is {end_tok}."),
            format!("the key is {end_tok}. Next"),
        ] {
            assert!(!redact(&s).contains(end_tok), "{s}");
            assert!(!redact_credentials(&s).contains(end_tok), "{s}");
        }

        let png_body = format!("iVBORw0KGgo{}=={}", "aB1c+D2e/F".repeat(40), "");
        let png_text = format!("the image: data:image/png;base64,{png_body}");
        let png_img = format!("<img src=\"data:image/png;base64,{png_body}\" alt=\"chart\">");
        let benign = [
            "commit 4f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39 fixed it",
            "see 4f2a9c1 for the fix",
            "request 123e4567-e89b-12d3-a456-426614174000 failed",
            "sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
            "md5 d41d8cd98f00b204e9800998ecf8427e",
            "your order #112-3456789-1234567 shipped, tracking 1Z999AA10123456784",
            "ULID 01ARZ3NDEKTSV4RRFFQ69G5FAV",
            "https://github.com/s0mth1n/stick/blob/main/backend/stick/redact.py",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            png_text.as_str(),
            png_img.as_str(),
            "class ThisIsAVeryLongJavaClassNameFactoryBean2 extends Base",
            "AbstractSingletonProxyFactoryBeanV2Impl and HttpServletRequestWrapper2Impl",
            "saved IMG_20241219_143022_HDR_Portrait_Mode2.jpg to the folder",
            "VID_20231105_WA0012_Final_Edit_Version3.mp4",
            "def skill_catalog_entries_for_import_v2(self):",
            "skeleton_animation_controller = load()",
            "from sklearn_preprocessing_pipeline import x",
            "glc_config_default_values_for_all and r8_register_allocation_table_x",
            "cache key-d41d8cd98f00b204e9800998ecf8427e was evicted",
            "pinned to QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG on ipfs",
            "android/app/src/main/java/com/stick/app/MainActivity2.kt",
            "\"integrity\": \"sha512-9tGbwB5h1Kp3mXq2Zr7sYv4nLd8cFe0aHj6iUo+PwQ/xRgTkMlNzVyCbE1sD2fA3gH4jK5lM6nO7pQ8rS9tU0vW==\"",
            "the meeting is at 4pm and the room code is on the door",
        ];
        for text in benign {
            assert_eq!(redact(text), text, "redact altered benign: {text}");
            assert_eq!(redact_credentials(text), text, "redact_credentials altered benign: {text}");
            assert_eq!(redact_egress(text), text, "redact_egress altered benign: {text}");
            assert_eq!(redact_literals(text), text, "redact_literals altered benign: {text}");
            assert_eq!(log_text(text), text, "log_text altered benign: {text}");
        }
    }

    #[test]
    fn entropy_gate_catches_random_tokens_and_spares_identifiers() {
        let a62 = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
        let mut u64_alpha = a62.to_vec();
        u64_alpha.extend_from_slice(b"-_");
        let mut b64_alpha = a62.to_vec();
        b64_alpha.extend_from_slice(b"+/");

        let mut state: u64 = 7;
        let mut next_usize = |bound: usize| -> usize {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            ((state >> 33) as usize) % bound
        };

        let mut caught = 0usize;
        let mut total = 0usize;
        for alpha in [a62.as_slice(), u64_alpha.as_slice(), b64_alpha.as_slice()] {
            for n in [24usize, 28, 32, 40, 43, 48, 64] {
                for _ in 0..150 {
                    let s = loop {
                        let cand: String = (0..n)
                            .map(|_| alpha[next_usize(alpha.len())] as char)
                            .collect();
                        let bytes = cand.as_bytes();
                        if bytes.first() != Some(&b'+')
                            && bytes.first() != Some(&b'/')
                            && bytes.last() != Some(&b'+')
                            && bytes.last() != Some(&b'/')
                            && cand.chars().any(|c| c.is_ascii_uppercase())
                            && cand.chars().any(|c| c.is_ascii_lowercase())
                            && cand.chars().any(|c| c.is_ascii_digit())
                        {
                            break cand;
                        }
                    };
                    total += 1;
                    if looks_random(&s) {
                        caught += 1;
                    }
                }
            }
        }
        assert!(caught as f64 / total as f64 >= 0.99, "{caught}/{total}");

        for word in [
            "ThisIsAVeryLongJavaClassNameFactoryBean2",
            "SimpleBeanFactoryAwareAspectInstanceFactory3",
            "ReactNativeAsyncStorageModuleImplementation2",
            "TestRedactBreadthEveryClassIsRedacted1",
            "XMLHttpRequestEventTargetPrototype2Base",
            "MyComponentPropsWithChildren1234Ext",
            "IMG_20241219_143022_HDR_Portrait_Mode2",
            "VID_20231105_WA0012_Final_Edit_Version3",
            "kotlinx_coroutines_core_jvm_1_7_3_sources",
            "test_a_secret_does_not_leave_by_any_path2",
            "src/main/java/com/example/MainActivity2",
            "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG",
            "4f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39",
            "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        ] {
            assert!(!looks_random(word), "false positive: {word}");
        }
    }
}
