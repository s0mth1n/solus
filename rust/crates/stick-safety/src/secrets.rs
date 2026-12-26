//! Model-blind named secrets, ported from `backend/stick/secrets.py`.
//!
//! At rest the store is Python's Fernet envelope, with the key in
//! `secrets.key` beside it (0600), so either build reads what the other wrote.
//! A plaintext file from before is encrypted the first time it is read.

use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

use regex::Regex;
use serde_json::{Map, Value};

pub const SCRUB_MIN: usize = 4;
pub const REDACT_MIN: usize = 8;
const ENVELOPE_V: u64 = 2;

#[derive(Clone, Debug)]
struct Grant {
    origin: String,
    gate: String,
    at: Value,
    has_origin: bool,
    extra: Map<String, Value>,
}

impl Grant {
    fn new(origin: String, gate: String, at: Value) -> Self {
        Self {
            has_origin: !origin.is_empty(),
            origin,
            gate,
            at,
            extra: Map::new(),
        }
    }
}

#[derive(Clone, Debug)]
struct Entry {
    value: String,
    has_value: bool,
    hosts: Vec<String>,
    origins: Vec<String>,
    kind: Option<Value>,
    rev: Option<Value>,
    generated: Option<Value>,
    granted: Vec<Grant>,
    extra: Map<String, Value>,
}

impl Entry {
    fn empty() -> Self {
        Self {
            value: String::new(),
            has_value: false,
            hosts: Vec::new(),
            origins: Vec::new(),
            kind: None,
            rev: None,
            generated: None,
            granted: Vec::new(),
            extra: Map::new(),
        }
    }
}

#[derive(Default)]
struct State {
    path: Option<PathBuf>,
    entries: Vec<(String, Entry)>,
}

fn state() -> &'static Mutex<State> {
    static STATE: OnceLock<Mutex<State>> = OnceLock::new();
    STATE.get_or_init(|| Mutex::new(State::default()))
}

fn ph_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\{\{\s*secret:([A-Za-z0-9_.-]+)\s*\}\}").unwrap())
}

fn name_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Za-z0-9_.-]{1,40}$").unwrap())
}

#[derive(Debug, Clone)]
pub struct SecretError(pub String);

impl std::fmt::Display for SecretError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for SecretError {}

fn is_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|x| x != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Python `str(x)` for the JSON scalars this module deals with.
fn py_str_value(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => "None".to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Number(n) => n.to_string(),
        other => serde_json::to_string(other).unwrap_or_default(),
    }
}

/// Python `str(x or "")`.
fn py_str_or_empty(v: Option<&Value>) -> String {
    match v {
        Some(x) if is_truthy(x) => py_str_value(x),
        _ => String::new(),
    }
}

fn norm_origin(v: &str) -> String {
    v.trim().trim_end_matches('/').to_ascii_lowercase()
}

fn norm_origin_value(v: Option<&Value>) -> String {
    match v {
        Some(x) if is_truthy(x) => norm_origin(&py_str_value(x)),
        _ => String::new(),
    }
}

fn lstrip_star_dot(s: &str) -> String {
    s.trim_start_matches(|c| c == '*' || c == '.').to_string()
}

fn parse_rev(v: &Value) -> Option<i64> {
    // Python `int(v or 0)`.
    if !is_truthy(v) {
        return Some(0);
    }
    match v {
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Some(i)
            } else if let Some(u) = n.as_u64() {
                i64::try_from(u).ok()
            } else {
                n.as_f64().map(|f| f.trunc() as i64)
            }
        }
        Value::String(s) => s.trim().parse::<i64>().ok(),
        Value::Bool(true) => Some(1),
        Value::Bool(false) => Some(0),
        _ => None,
    }
}

fn entry_rev_or_zero(e: &Entry) -> i64 {
    match &e.rev {
        Some(v) => parse_rev(v).unwrap_or(0),
        None => 0,
    }
}

fn parse_string_list(v: Option<&Value>) -> Vec<String> {
    match v {
        Some(Value::Array(a)) => a.iter().map(py_str_value).collect(),
        _ => Vec::new(),
    }
}

fn parse_hosts(v: Option<&Value>) -> Vec<String> {
    parse_string_list(v)
}

fn parse_entry(v: &Value) -> Option<Entry> {
    let o = v.as_object()?;
    let mut e = Entry::empty();
    e.has_value = o.contains_key("value");
    if let Some(value) = o.get("value") {
        e.value = py_str_value(value);
    }
    e.hosts = parse_hosts(o.get("hosts"));
    e.origins = parse_string_list(o.get("origins"));
    e.kind = o.get("kind").cloned();
    e.rev = o.get("rev").cloned();
    e.generated = o.get("generated").cloned();
    if let Some(arr) = o.get("granted").and_then(Value::as_array) {
        for item in arr {
            let go = match item.as_object() {
                Some(go) => go,
                None => continue,
            };
            let origin = norm_origin_value(go.get("origin"));
            let gate = py_str_or_empty(go.get("gate"));
            let at = go.get("at").cloned().unwrap_or(Value::Null);
            let mut extra = Map::new();
            for (k, val) in go {
                if !matches!(k.as_str(), "origin" | "gate" | "at") {
                    extra.insert(k.clone(), val.clone());
                }
            }
            e.granted.push(Grant {
                has_origin: go.get("origin").map(is_truthy).unwrap_or(false),
                origin,
                gate,
                at,
                extra,
            });
        }
    }
    for (k, val) in o {
        if !matches!(
            k.as_str(),
            "value" | "hosts" | "origins" | "kind" | "rev" | "generated" | "granted"
        ) {
            e.extra.insert(k.clone(), val.clone());
        }
    }
    Some(e)
}

fn entry_to_value(e: &Entry) -> Value {
    let mut o = Map::new();
    if e.has_value {
        o.insert("value".into(), Value::String(e.value.clone()));
    }
    o.insert(
        "hosts".into(),
        Value::Array(e.hosts.iter().cloned().map(Value::String).collect()),
    );
    if !e.origins.is_empty() {
        o.insert(
            "origins".into(),
            Value::Array(e.origins.iter().cloned().map(Value::String).collect()),
        );
    }
    if let Some(kind) = &e.kind {
        o.insert("kind".into(), kind.clone());
    }
    if let Some(rev) = &e.rev {
        o.insert("rev".into(), rev.clone());
    }
    if let Some(gen) = &e.generated {
        o.insert("generated".into(), gen.clone());
    }
    if !e.granted.is_empty() {
        let arr: Vec<Value> = e
            .granted
            .iter()
            .map(|g| {
                let mut go = Map::new();
                go.insert("origin".into(), Value::String(g.origin.clone()));
                go.insert("gate".into(), Value::String(g.gate.clone()));
                go.insert("at".into(), g.at.clone());
                for (k, v) in &g.extra {
                    go.insert(k.clone(), v.clone());
                }
                Value::Object(go)
            })
            .collect();
        o.insert("granted".into(), Value::Array(arr));
    }
    for (k, v) in &e.extra {
        o.insert(k.clone(), v.clone());
    }
    Value::Object(o)
}

fn key_path(store: &Path) -> PathBuf {
    store.with_file_name("secrets.key")
}

/// The key, 0600, made on first use when `create` is set.
fn key(store: &Path, create: bool) -> Option<Vec<u8>> {
    let path = key_path(store);
    if let Ok(raw) = fs::read(&path) {
        let trimmed = raw.trim_ascii().to_vec();
        if trimmed.len() >= 32 {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
            }
            return Some(trimmed);
        }
    }
    if !create {
        return None;
    }
    let made = crate::fernet::new_key()?.into_bytes();
    write_private(&path, &made).ok()?;
    Some(made)
}

fn envelope_token(value: &Value) -> Option<&str> {
    let map = value.as_object()?;
    if map.get("v").and_then(Value::as_u64) != Some(ENVELOPE_V) {
        return None;
    }
    map.get("data").and_then(Value::as_str)
}

fn open_envelope(store: &Path, token: &str) -> Option<Value> {
    let plain = crate::fernet::decrypt(&key(store, false)?, token)?;
    serde_json::from_slice(&plain).ok()
}

/// Read the store. One that cannot be opened reads as empty; `write_store`
/// keeps a copy of it before writing over it.
fn read_store(path: &Path) -> Vec<(String, Entry)> {
    let raw = match fs::read(path) {
        Ok(b) => b,
        Err(_) => return Vec::new(),
    };
    let text = match String::from_utf8(raw) {
        Ok(s) => s,
        Err(_) => return Vec::new(),
    };
    let mut obj: Value = match serde_json::from_str(&text) {
        Ok(v) => v,
        Err(_) => return Vec::new(),
    };
    let mut plaintext = true;
    if let Some(token) = envelope_token(&obj) {
        plaintext = false;
        match open_envelope(path, token) {
            Some(opened) => obj = opened,
            None => return Vec::new(),
        }
    }
    let map = match obj.as_object() {
        Some(m) => m,
        None => return Vec::new(),
    };
    if map.get("v").and_then(Value::as_u64) == Some(ENVELOPE_V)
        && map.get("data").and_then(Value::as_str).is_some()
    {
        return Vec::new();
    }
    let mut out = Vec::new();
    for (name, v) in map {
        if let Some(ent) = parse_entry(v) {
            out.push((name.clone(), ent));
        }
    }
    if plaintext && !out.is_empty() {
        // Leave no plain copy behind. If it cannot be rewritten the values
        // still work for this run.
        let _ = write_store(path, &out);
    }
    out
}

fn write_store(path: &Path, entries: &[(String, Entry)]) -> Result<(), SecretError> {
    let mut root = Map::new();
    for (name, ent) in entries {
        root.insert(name.clone(), entry_to_value(ent));
    }
    let plain = serde_json::to_string(&Value::Object(root))
        .map_err(|e| SecretError(e.to_string()))?;
    // Never write over a store that could not be opened: keep it aside.
    if let Ok(old) = fs::read(path) {
        let unreadable = serde_json::from_slice::<Value>(&old)
            .ok()
            .and_then(|v| envelope_token(&v).map(|t| open_envelope(path, t).is_none()))
            .unwrap_or(false);
        if unreadable {
            let aside = path.with_file_name(format!("secrets.json.unreadable-{}", unix_now()));
            fs::rename(path, aside).map_err(|e| SecretError(e.to_string()))?;
        }
    }
    let cannot = || SecretError("the secret store could not be encrypted".to_string());
    let key = key(path, true).ok_or_else(cannot)?;
    let token = crate::fernet::encrypt(&key, plain.as_bytes(), unix_now()).ok_or_else(cannot)?;
    let body = serde_json::json!({"v": ENVELOPE_V, "alg": "fernet", "data": token}).to_string();
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| SecretError(e.to_string()))?;
        }
    }
    write_private(path, body.as_bytes())
}

/// Atomically, readable by the service user only.
fn write_private(path: &Path, body: &[u8]) -> Result<(), SecretError> {
    let mut tmp_os = path.as_os_str().to_os_string();
    tmp_os.push(".tmp");
    let tmp = PathBuf::from(tmp_os);
    {
        let mut opts = OpenOptions::new();
        opts.write(true).create(true).truncate(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.mode(0o600);
        }
        let mut file = opts.open(&tmp).map_err(|e| SecretError(e.to_string()))?;
        file.write_all(body)
            .map_err(|e| SecretError(e.to_string()))?;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, path).map_err(|e| SecretError(e.to_string()))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
    }
    Ok(())
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// Encryption is built in.
pub fn available() -> bool {
    true
}

/// True when values are stored encrypted at rest.
pub fn encrypted() -> bool {
    available()
}

pub fn configure(data_dir: &str) -> Result<(), SecretError> {
    let path = Path::new(data_dir).join("secrets.json");
    let entries = read_store(&path);
    for (_, ent) in &entries {
        if ent.has_value && !ent.value.is_empty() {
            crate::redact::register_secret(&ent.value);
        }
    }
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    st.path = Some(path);
    st.entries = entries;
    Ok(())
}

pub fn names() -> Vec<String> {
    let mut out: Vec<String> = {
        let st = state().lock().unwrap_or_else(|e| e.into_inner());
        st.entries.iter().map(|(n, _)| n.clone()).collect()
    };
    out.sort();
    out
}

pub fn has_placeholder(text: &str) -> bool {
    ph_re().is_match(text)
}

pub fn placeholder_names(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for c in ph_re().captures_iter(text) {
        if let Some(name) = c.get(1) {
            let name = name.as_str().to_string();
            if !out.contains(&name) {
                out.push(name);
            }
        }
    }
    out
}

pub fn substitute(text: &str, values: &[(String, String)]) -> String {
    ph_re()
        .replace_all(text, |caps: &regex::Captures<'_>| {
            let name = &caps[1];
            values
                .iter()
                .find(|(k, _)| k == name)
                .map(|(_, v)| v.clone())
                .unwrap_or_default()
        })
        .into_owned()
}

/// A minimal urllib.parse.urlsplit(...).hostname implementation: lower-cased
/// host without userinfo or port, bracketed IPv6 without brackets, trailing
/// dots removed; a relative URL has no host.
fn host_of(url: &str) -> String {
    let t = url.trim();
    let authority = if let Some(idx) = t.find("://") {
        let after = &t[idx + 3..];
        after.split(['/', '\\', '?', '#']).next().unwrap_or("")
    } else if let Some(after) = t.strip_prefix("//") {
        after.split(['/', '\\', '?', '#']).next().unwrap_or("")
    } else {
        ""
    };
    let hostport = authority.rsplit_once('@').map(|(_, h)| h).unwrap_or(authority);
    let host = if let Some(rest) = hostport.strip_prefix('[') {
        rest.split_once(']').map(|(h, _)| h).unwrap_or(rest)
    } else {
        hostport.split(':').next().unwrap_or("")
    };
    host.trim_end_matches('.').to_ascii_lowercase()
}

pub fn resolve(text: &str, url: &str) -> Result<String, SecretError> {
    if !has_placeholder(text) {
        return Ok(text.to_string());
    }
    let host = host_of(url);
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let mut err: Option<SecretError> = None;
    let out = ph_re()
        .replace_all(text, |caps: &regex::Captures<'_>| {
            if err.is_some() {
                return caps[0].to_string();
            }
            let name = &caps[1];
            let ent = match st.entries.iter().find(|(n, _)| n == name).map(|(_, e)| e) {
                Some(e) if e.has_value => e,
                _ => {
                    err = Some(SecretError(format!("no secret named {name}")));
                    return caps[0].to_string();
                }
            };
            let allowed = !ent.hosts.is_empty()
                && ent.hosts.iter().any(|raw| {
                    let h = lstrip_star_dot(&raw.trim().to_ascii_lowercase());
                    !h.is_empty() && (host == h || host.ends_with(&format!(".{h}")))
                });
            if !allowed {
                err = Some(SecretError(format!(
                    "secret {name} is not allowed on this site"
                )));
                return caps[0].to_string();
            }
            ent.value.clone()
        })
        .into_owned();
    if let Some(e) = err {
        return Err(e);
    }
    Ok(out)
}

fn origins_of_entry(ent: &Entry) -> Vec<String> {
    let want: Vec<String> = ent
        .origins
        .iter()
        .map(|o| o.trim_end_matches('/').to_ascii_lowercase())
        .collect();
    if !want.is_empty() {
        return want;
    }
    ent.hosts
        .iter()
        .filter(|h| !h.trim().is_empty())
        .map(|h| {
            format!(
                "https://{}",
                lstrip_star_dot(&h.trim().to_ascii_lowercase())
            )
        })
        .collect()
}

pub fn origins_of(name: &str) -> Vec<String> {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    match st.entries.iter().find(|(n, _)| n == name) {
        Some((_, e)) => origins_of_entry(e),
        None => Vec::new(),
    }
}

pub fn granted_of(name: &str) -> Vec<Value> {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let ent = match st.entries.iter().find(|(n, _)| n == name) {
        Some((_, e)) => e,
        None => return Vec::new(),
    };
    let mut out = Vec::new();
    for g in &ent.granted {
        if g.has_origin {
            let mut o = Map::new();
            o.insert("origin".into(), Value::String(g.origin.clone()));
            o.insert("gate".into(), Value::String(g.gate.clone()));
            o.insert("at".into(), g.at.clone());
            out.push(Value::Object(o));
        }
    }
    out
}

pub fn granted_origins(name: &str) -> Vec<String> {
    granted_of(name)
        .into_iter()
        .filter_map(|g| {
            g.get("origin")
                .and_then(Value::as_str)
                .map(ToOwned::to_owned)
        })
        .collect()
}

pub fn resolve_origin(name: &str, origin: &str) -> Result<String, SecretError> {
    let (ent, want, granted) = {
        let st = state().lock().unwrap_or_else(|e| e.into_inner());
        let ent = match st.entries.iter().find(|(n, _)| n == name).map(|(_, e)| e) {
            Some(e) if e.has_value => e.clone(),
            _ => return Err(SecretError(format!("no secret named {name}"))),
        };
        let want = origins_of_entry(&ent);
        let mut granted = Vec::new();
        for g in &ent.granted {
            if g.has_origin {
                granted.push(g.origin.clone());
            }
        }
        (ent, want, granted)
    };
    let have = norm_origin(origin);
    if !have.is_empty() && (want.contains(&have) || granted.contains(&have)) {
        return Ok(ent.value);
    }
    let saved = if want.is_empty() {
        "no origin".to_string()
    } else {
        want.join(", ")
    };
    let here = if have.is_empty() {
        "not an http(s) page".to_string()
    } else {
        have
    };
    Err(SecretError(format!(
        "{name} was saved for {saved}, and this page is {here}. It only fills on the site it was saved for, so save it again for {here} to use it here."
    )))
}

pub fn resolve_for_origin(text: &str, origin: &str) -> Result<String, SecretError> {
    if !has_placeholder(text) {
        return Ok(text.to_string());
    }
    let have = norm_origin(origin);
    if have.is_empty() {
        return Err(SecretError(
            "this page has no http(s) origin, so a saved credential cannot be bound to it"
                .to_string(),
        ));
    }
    let mut err: Option<SecretError> = None;
    let out = ph_re()
        .replace_all(text, |caps: &regex::Captures<'_>| {
            if err.is_some() {
                return caps[0].to_string();
            }
            match resolve_origin(&caps[1], &have) {
                Ok(v) => v,
                Err(e) => {
                    err = Some(e);
                    caps[0].to_string()
                }
            }
        })
        .into_owned();
    if let Some(e) = err {
        return Err(e);
    }
    Ok(out)
}

pub fn kind_of(name: &str) -> String {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let ent = match st.entries.iter().find(|(n, _)| n == name) {
        Some((_, e)) => e,
        None => return "login".to_string(),
    };
    let k = py_str_or_empty(ent.kind.as_ref());
    if k.is_empty() {
        "login".to_string()
    } else {
        k
    }
}

pub fn scrub(text: &str) -> String {
    let mut out = text.to_string();
    let mut vals: Vec<String> = {
        let st = state().lock().unwrap_or_else(|e| e.into_inner());
        st.entries
            .iter()
            .filter(|(_, ent)| ent.has_value && ent.value.chars().count() >= SCRUB_MIN)
            .map(|(_, ent)| ent.value.clone())
            .collect()
    };
    vals.sort_by(|a, b| b.chars().count().cmp(&a.chars().count()));
    for v in vals {
        if out.contains(&v) {
            out = out.replace(&v, "[redacted]");
        }
    }
    out
}

fn require_path(st: &State) -> Result<PathBuf, SecretError> {
    st.path
        .clone()
        .ok_or_else(|| SecretError("no data directory".to_string()))
}

pub fn save(
    name: &str,
    value: &str,
    hosts: &[String],
    origins: Option<&[String]>,
) -> Result<(), SecretError> {
    if !name_re().is_match(name) {
        return Err(SecretError("bad name".into()));
    }
    let hosts: Vec<String> = hosts
        .iter()
        .map(|h| lstrip_star_dot(&h.trim().to_ascii_lowercase()))
        .filter(|h| !h.is_empty())
        .collect();
    if hosts.is_empty() {
        return Err(SecretError("list at least one host".into()));
    }
    if value.is_empty() {
        return Err(SecretError("empty value".into()));
    }
    if value.chars().count() < REDACT_MIN {
        return Err(SecretError(format!(
            "a secret value must be at least {REDACT_MIN} characters: below that it is not registered for masking, so it is not covered where it appears in Telegram or WhatsApp output"
        )));
    }
    let want: Vec<String> = origins
        .unwrap_or(&[])
        .iter()
        .filter(|o| !o.trim().is_empty())
        .map(|o| norm_origin(o))
        .collect();
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    let path = require_path(&st)?;
    let mut next = st.entries.clone();
    let mut ent = Entry::empty();
    ent.value = value.to_string();
    ent.has_value = true;
    ent.hosts = hosts;
    ent.origins = want;
    if let Some((_, old)) = next.iter().find(|(n, _)| n == name) {
        if let Some(prev_rev) = &old.rev {
            if let Some(parsed) = parse_rev(prev_rev) {
                ent.rev = Some(Value::Number((parsed + 1).into()));
            }
        }
    }
    crate::redact::register_secret(value);
    if let Some((_, old)) = next.iter_mut().find(|(n, _)| n == name) {
        *old = ent;
    } else {
        next.push((name.to_string(), ent));
    }
    write_store(&path, &next)?;
    st.entries = next;
    Ok(())
}

pub fn delete(name: &str) -> Result<bool, SecretError> {
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    let path = require_path(&st)?;
    if !st.entries.iter().any(|(n, _)| n == name) {
        return Ok(false);
    }
    let mut next: Vec<(String, Entry)> = st
        .entries
        .iter()
        .filter(|(n, _)| n != name)
        .cloned()
        .collect();
    write_store(&path, &next)?;
    st.entries = std::mem::take(&mut next);
    Ok(true)
}

pub fn short_values(limit: usize) -> usize {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let mut n = 0usize;
    for (_, e) in &st.entries {
        if e.has_value && !e.value.is_empty() && e.value.chars().count() < limit {
            n += 1;
        }
    }
    n
}

pub fn listing() -> Vec<Value> {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let mut rows: Vec<&(String, Entry)> = st.entries.iter().collect();
    rows.sort_by(|a, b| a.0.cmp(&b.0));
    let mut out = Vec::new();
    for (name, ent) in rows {
        let mut row = Map::new();
        row.insert("name".into(), Value::String(name.clone()));
        row.insert(
            "hosts".into(),
            Value::Array(ent.hosts.iter().cloned().map(Value::String).collect()),
        );
        let tap: Vec<Value> = ent
            .granted
            .iter()
            .filter(|g| g.has_origin)
            .map(|g| Value::String(g.origin.clone()))
            .collect();
        if !tap.is_empty() {
            row.insert("allowed_by_tap".into(), Value::Array(tap));
        }
        out.push(Value::Object(row));
    }
    out
}

pub fn rev_of(name: &str) -> i64 {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    match st.entries.iter().find(|(n, _)| n == name) {
        Some((_, e)) => entry_rev_or_zero(e),
        None => 0,
    }
}

pub fn reveal_value(name: &str, rev: i64) -> Option<String> {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let ent = st.entries.iter().find(|(n, _)| n == name).map(|(_, e)| e)?;
    if !ent.has_value {
        return None;
    }
    if entry_rev_or_zero(ent) != rev {
        return None;
    }
    Some(ent.value.clone())
}

pub fn approve_origin(
    name: &str,
    origin: &str,
    gate_id: &str,
) -> Result<bool, SecretError> {
    let have = norm_origin(origin);
    if !(have.starts_with("http://") || have.starts_with("https://")) {
        return Ok(false);
    }
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    let path = require_path(&st)?;
    let idx = match st.entries.iter().position(|(n, _)| n == name) {
        Some(i) if st.entries[i].1.has_value => i,
        _ => return Ok(false),
    };
    let mut next = st.entries.clone();
    let ent = &mut next[idx].1;
    ent.granted.retain(|g| g.origin != have);
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as f64 + d.subsec_nanos() as f64 / 1_000_000_000.0)
        .unwrap_or(0.0);
    let at = (millis * 1000.0).round() / 1000.0;
    let at_val = serde_json::Number::from_f64(at)
        .map(Value::Number)
        .unwrap_or(Value::Null);
    ent.granted.push(Grant::new(have, gate_id.to_string(), at_val));
    write_store(&path, &next)?;
    st.entries = next;
    Ok(true)
}

pub fn grant_origin(name: &str, origin: &str, gate_id: &str) -> Result<bool, SecretError> {
    approve_origin(name, origin, gate_id)
}

pub fn revoke_origin(name: &str, origin: &str) -> Result<bool, SecretError> {
    let have = norm_origin(origin);
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    let path = require_path(&st)?;
    let idx = match st.entries.iter().position(|(n, _)| n == name) {
        Some(i) => i,
        None => return Ok(false),
    };
    let old_len = st.entries[idx].1.granted.len();
    let kept: Vec<Grant> = st.entries[idx]
        .1
        .granted
        .iter()
        .filter(|g| g.origin != have)
        .cloned()
        .collect();
    if kept.len() == old_len {
        return Ok(false);
    }
    let mut next = st.entries.clone();
    next[idx].1.granted = kept;
    write_store(&path, &next)?;
    st.entries = next;
    Ok(true)
}

pub fn approved_value(name: &str) -> Result<String, SecretError> {
    let st = state().lock().unwrap_or_else(|e| e.into_inner());
    let ent = st.entries.iter().find(|(n, _)| n == name).map(|(_, e)| e);
    match ent {
        Some(e) if e.has_value => Ok(e.value.clone()),
        _ => Err(SecretError(format!("no secret named {name}"))),
    }
}

// ---- generated passwords ------------------------------------------------

const GEN_LOWER: &str = "abcdefghijkmnopqrstuvwxyz";
const GEN_UPPER: &str = "ABCDEFGHJKLMNPQRSTUVWXYZ";
const GEN_DIGIT: &str = "23456789";
const GEN_SYMBOL: &str = "-_.!@#%+=";
const GEN_MIN: usize = 12;
const GEN_MAX: usize = 128;

fn rand_below(n: usize) -> Result<usize, SecretError> {
    if n <= 1 {
        return Ok(0);
    }
    let n64 = n as u64;
    let zone = u64::MAX - (u64::MAX % n64);
    for _ in 0..64 {
        let mut f = fs::File::open("/dev/urandom")
            .map_err(|e| SecretError(format!("no random source: {e}")))?;
        let mut buf = [0u8; 8];
        f.read_exact(&mut buf)
            .map_err(|e| SecretError(format!("no random source: {e}")))?;
        let x = u64::from_le_bytes(buf);
        if x < zone {
            return Ok((x % n64) as usize);
        }
    }
    Err(SecretError("no random source".to_string()))
}

fn new_password(length: usize) -> Result<String, SecretError> {
    let classes = [GEN_LOWER, GEN_UPPER, GEN_DIGIT, GEN_SYMBOL];
    let mut chars: Vec<char> = Vec::with_capacity(length);
    for class in classes {
        let cs: Vec<char> = class.chars().collect();
        let idx = rand_below(cs.len())?;
        chars.push(cs[idx]);
    }
    let alphabet: Vec<char> = classes.iter().flat_map(|s| s.chars()).collect();
    while chars.len() < length {
        let idx = rand_below(alphabet.len())?;
        chars.push(alphabet[idx]);
    }
    for i in (1..chars.len()).rev() {
        let j = rand_below(i + 1)?;
        chars.swap(i, j);
    }
    Ok(chars.into_iter().collect())
}

/// Make and store a new password.  Returns metadata only:
/// `{"name", "hosts", "rev", "changed"}`.
pub fn generate(
    name: &str,
    hosts: Option<&[String]>,
    origins: Option<&[String]>,
    length: usize,
) -> Result<Value, SecretError> {
    if !name_re().is_match(name) {
        return Err(SecretError("bad name".into()));
    }
    let length = if length == 0 { 24 } else { length };
    let min_len = GEN_MIN.max(REDACT_MIN);
    if length < min_len || length > GEN_MAX {
        return Err(SecretError(format!(
            "length must be between {min_len} and {GEN_MAX}"
        )));
    }
    let new_hosts: Vec<String> = hosts
        .unwrap_or(&[])
        .iter()
        .map(|h| lstrip_star_dot(&h.trim().to_ascii_lowercase()))
        .filter(|h| !h.is_empty())
        .collect();
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    let path = require_path(&st)?;
    let old = st
        .entries
        .iter()
        .find(|(n, _)| n == name)
        .map(|(_, e)| e.clone());
    let changed = old.as_ref().map(|o| o.has_value).unwrap_or(false);
    let mut ent = if changed {
        old.clone().unwrap()
    } else {
        Entry::empty()
    };
    if changed {
        if !new_hosts.is_empty() {
            ent.hosts = new_hosts;
            let want: Vec<String> = origins
                .unwrap_or(&[])
                .iter()
                .filter(|o| !o.trim().is_empty())
                .map(|o| norm_origin(o))
                .collect();
            ent.origins = want;
        }
    } else {
        if new_hosts.is_empty() {
            return Err(SecretError("list at least one host".into()));
        }
        ent = Entry::empty();
        ent.hosts = new_hosts;
        let want: Vec<String> = origins
            .unwrap_or(&[])
            .iter()
            .filter(|o| !o.trim().is_empty())
            .map(|o| norm_origin(o))
            .collect();
        ent.origins = want;
    }
    let mut value = new_password(length)?;
    while changed && value == old.as_ref().map(|o| o.value.clone()).unwrap_or_default() {
        value = new_password(length)?;
    }
    let rev = if changed {
        old.as_ref()
            .and_then(|o| o.rev.as_ref())
            .and_then(parse_rev)
            .map(|r| r + 1)
            .unwrap_or(1)
    } else {
        1
    };
    ent.value = value.clone();
    ent.has_value = true;
    ent.rev = Some(Value::Number(rev.into()));
    ent.generated = Some(Value::Bool(true));
    let response = {
        let mut out = Map::new();
        out.insert("name".into(), Value::String(name.to_string()));
        out.insert(
            "hosts".into(),
            Value::Array(ent.hosts.iter().cloned().map(Value::String).collect()),
        );
        out.insert("rev".into(), Value::Number(rev.into()));
        out.insert("changed".into(), Value::Bool(changed));
        Value::Object(out)
    };
    let mut next = st.entries.clone();
    if let Some((_, old_ent)) = next.iter_mut().find(|(n, _)| n == name) {
        *old_ent = ent;
    } else {
        next.push((name.to_string(), ent));
    }
    crate::redact::register_secret(&value);
    write_store(&path, &next)?;
    st.entries = next;
    Ok(response)
}

/// Forget all in-memory values (used by tests).
pub fn reset() {
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    st.path = None;
    st.entries.clear();
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn test_lock() -> &'static Mutex<()> {
        static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
        LOCK.get_or_init(|| Mutex::new(()))
    }

    fn tmp_dir(tag: &str) -> PathBuf {
        let mut p = std::env::temp_dir();
        p.push(format!(
            "stick-safety-secrets-{tag}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));
        let _ = fs::create_dir_all(&p);
        p
    }

    #[test]
    fn save_resolve_scrub_origin_generate_and_delete() {
        let _guard = test_lock().lock().unwrap_or_else(|e| e.into_inner());
        let dir = tmp_dir("main");
        configure(dir.to_str().unwrap()).unwrap();
        let hosts = vec!["Example.COM".to_string(), "*.app.example.com".to_string()];
        assert!(save("SHOP_PW", "s3cr3t-value-123", &hosts, None).is_ok());
        assert!(save("SHOP_PW", "s3cr3t-value-123", &[], None).is_err());
        save("SHOP_PW", "s3cr3t-value-123", &hosts, None).unwrap();
        assert_eq!(names(), vec!["SHOP_PW".to_string()]);
        assert_eq!(secret_literal_masked("x s3cr3t-value-123 y"), "x [redacted] y");
        assert_eq!(scrub("x s3cr3t-value-123 y"), "x [redacted] y");
        save("SHORT_PART", "s3cr3t-v", &hosts, None).unwrap();
        assert_eq!(scrub("x s3cr3t-value-123 y"), "x [redacted] y");
        assert!(delete("SHORT_PART").unwrap());

        let ph = "use {{secret:SHOP_PW}} now";
        assert!(has_placeholder(ph));
        assert_eq!(placeholder_names(ph), vec!["SHOP_PW".to_string()]);
        assert_eq!(
            resolve(ph, "https://shop.example.com/cart").unwrap(),
            "use s3cr3t-value-123 now"
        );
        assert!(resolve(ph, "https://evil.example.org/").is_err());
        assert_eq!(
            resolve_for_origin(ph, "https://example.com/").unwrap(),
            "use s3cr3t-value-123 now"
        );
        assert!(resolve_for_origin(ph, "").is_err());
        assert!(resolve_origin("SHOP_PW", "https://other.example.com/x").is_err());
        assert_eq!(origins_of("SHOP_PW")[0], "https://example.com");
        assert_eq!(kind_of("SHOP_PW"), "login");

        // A save over an existing name drops origins/granted and bumps rev.
        assert!(grant_origin("SHOP_PW", "https://always.example.net", "g1").unwrap());
        assert_eq!(
            granted_origins("SHOP_PW"),
            vec!["https://always.example.net".to_string()]
        );
        assert_eq!(
            resolve_origin("SHOP_PW", "https://always.example.net/").unwrap(),
            "s3cr3t-value-123"
        );
        assert!(revoke_origin("SHOP_PW", "https://always.example.net").unwrap());
        assert!(!revoke_origin("SHOP_PW", "https://always.example.net").unwrap());
        assert!(resolve_origin("SHOP_PW", "https://always.example.net/").is_err());

        let meta = generate(
            "GENERATED",
            Some(&[ "gen.example.com".to_string() ]),
            Some(&[ "https://gen.example.com".to_string() ]),
            24,
        )
        .unwrap();
        assert_eq!(meta["rev"], json!(1));
        assert_eq!(meta["changed"], json!(false));
        let value = approved_value("GENERATED").unwrap();
        assert!(value.len() == 24);
        assert!(value.chars().any(|c| c.is_ascii_lowercase()));
        assert!(value.chars().any(|c| c.is_ascii_uppercase()));
        assert!(value.chars().any(|c| c.is_ascii_digit()));
        assert!(value.chars().any(|c| GEN_SYMBOL.contains(c)));
        assert_eq!(reveal_value("GENERATED", 1).as_deref(), Some(value.as_str()));
        assert_eq!(reveal_value("GENERATED", 2), None);
        let meta2 = generate(
            "GENERATED",
            None,
            None,
            16,
        )
        .unwrap();
        assert_eq!(meta2["rev"], json!(2));
        assert_eq!(meta2["changed"], json!(true));
        assert_eq!(meta2["hosts"], json!(["gen.example.com"]));
        assert_eq!(listing().len(), 2);
        assert_eq!(short_values(8), 0);
        assert_eq!(short_values(100), 2);
        assert!(delete("GENERATED").unwrap());
        assert!(!delete("GENERATED").unwrap());

        let _ = fs::remove_dir_all(&dir);
        reset();
    }

    fn secret_literal_masked(text: &str) -> String {
        crate::redact::redact_literals(text)
    }

    #[test]
    fn rejects_wildcard_empty_hosts_short_values_and_backslash_host_bypass() {
        let _guard = test_lock().lock().unwrap_or_else(|e| e.into_inner());
        let dir = tmp_dir("sec");
        configure(dir.to_str().unwrap()).unwrap();
        assert!(save("BAD1", "s3cr3t-value-123", &["*".to_string()], None).is_err());
        assert!(save("BAD2", "s3cr3t-value-123", &[".".to_string()], None).is_err());
        assert!(save("SHORT", "1234567", &["example.com".to_string()], None).is_err());
        assert!(save("../EVIL", "s3cr3t-value-123", &["example.com".to_string()], None).is_err());

        save("SITE", "s3cr3t-value-999", &["example.com".to_string()], None).unwrap();
        let ph = "{{secret:SITE}}";
        assert!(resolve(ph, "https://evil.com\\@example.com/").is_err());
        assert!(resolve(ph, "https://notexample.com/").is_err());
        assert!(resolve(ph, "https://example.com@evil.com/").is_err());
        assert!(resolve_for_origin(ph, "http://example.com").is_err());
        assert!(resolve_for_origin(ph, "https://example.com:8443").is_err());
        assert!(resolve_for_origin(ph, "https://sub.example.com").is_err());
        assert_eq!(resolve_for_origin(ph, "https://example.com/").unwrap(), "s3cr3t-value-999");

        // Encrypted v2 envelope must fail closed as empty (never emit ciphertext).
        let env_path = dir.join("secrets.json");
        fs::write(&env_path, r#"{"v":2,"alg":"fernet","data":"gAAAAAB..."}"#).unwrap();
        configure(dir.to_str().unwrap()).unwrap();
        assert!(names().is_empty());

        let _ = fs::remove_dir_all(&dir);
        reset();
    }

    #[test]
    fn the_store_is_encrypted_and_an_unreadable_one_is_never_lost() {
        let dir = std::env::temp_dir().join(format!("stick-secrets-rest-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let store = dir.join("secrets.json");
        fs::write(&store, r#"{"wifi":{"value":"made-up-value","hosts":["example.com"]}}"#).unwrap();
        let read = read_store(&store);
        assert_eq!(read.len(), 1, "a plain file is still read");
        let on_disk = fs::read_to_string(&store).unwrap();
        assert!(!on_disk.contains("made-up-value"), "and then encrypted: {on_disk}");
        assert_eq!(read_store(&store)[0].1.value, "made-up-value");
        fs::remove_file(dir.join("secrets.key")).unwrap();
        assert!(read_store(&store).is_empty());
        write_store(&store, &read).unwrap();
        let kept = fs::read_dir(&dir)
            .unwrap()
            .filter_map(Result::ok)
            .any(|e| e.file_name().to_string_lossy().starts_with("secrets.json.unreadable-"));
        assert!(kept, "the old envelope was not thrown away");
        let _ = fs::remove_dir_all(&dir);
    }
}
