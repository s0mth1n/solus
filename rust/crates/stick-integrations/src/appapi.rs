//! Loopback HTTP/1.1 + SSE App <-> Agent API mirroring `backend/stick/appapi.py`
//! and `docs/APP_INTERFACE.md`.
//!
//! Security properties:
//! - Loopback-only by default (and `/dashboard` refuses to construct on any
//!   non-loopback bind, refuses non-loopback peers and forwarded headers, and
//!   serves strict CSP read-only HTML).
//! - Constant-time bearer auth over `data/app_token` (0600, auto-generated).
//! - 5 bad non-empty token tries per peer IP trigger a 60s lockout (HTTP 429);
//!   the correct token always succeeds and clears the count; missing tokens are
//!   401 without counting as guesses.
//! - Browser `Origin` headers are refused (HTTP 403) except on `/c/`, `/s/`,
//!   `/f/`, `/r/` one-time consent links (which validate same-origin on POST).
//! - All outbound event fields are recursively redacted and scrubbed of
//!   internal task ids before hitting the SQLite outbox or SSE stream.
//! - Writes keep `PRAGMA user_version = 7` via `stick-store::appstore`.

use crate::base64;
use async_trait::async_trait;
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::fs;
use std::net::{IpAddr, SocketAddr};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_core::buildinfo;
use stick_core::clock::Clock;
use stick_core::tz;
use stick_core::{AppEventSink, AppHistoryRow, Store};
use stick_safety::crypto::{constant_time_eq, random_urlsafe};
use stick_safety::{consent, privatefs, redact, secondfactor, secrets, visible};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::Notify;
use tokio::task::JoinHandle;

pub const DEFAULT_HOST: &str = "127.0.0.1";
pub const DEFAULT_PORT: u16 = 8787;
pub const MAX_ATTACHMENT: usize = 50 * 1024 * 1024;
pub const MAX_BODY: usize = 20 * 1024 * 1024; // capped for 1c/2GB VPS default JSON/base64 safety
pub const MAX_TEXT: usize = 100_000;
pub const MAX_HEADER: usize = 16 * 1024;
pub const LOCK_TRIES: u32 = 5;
pub const LOCK_SECONDS: f64 = 60.0;
pub const KEEPALIVE_SECS: u64 = 15;
pub const HISTORY_DEFAULT: usize = 50;
pub const HISTORY_MAX: usize = 200;
pub const DASHBOARD_HISTORY: usize = 20;
pub const DASHBOARD_EVENTS: usize = 200;

const EVENT_TYPES: &[&str] = &[
    "reply",
    "react",
    "file",
    "approval",
    "progress",
    "proactive",
    "turn_start",
    "turn_end",
    "tool_call",
    "stop",
    "paused",
    "delta",
    "approval_resolved",
    "reasoning",
    "memory_file",
    "boundary",
    "queued",
    "import_progress",
];

const HISTORY_TYPES: &[&str] = &["reply", "file", "proactive", "boundary"];

const CONSENT_CSS: &str = ":root{color-scheme:light dark}\
body{font:16px/1.45 -apple-system,system-ui,sans-serif;padding:24px;max-width:34rem;margin:0 auto}\
h1{font-size:1.15rem;margin:0 0 .75rem}\
pre{background:#8881;padding:.75rem;border-radius:.5rem;white-space:pre-wrap;word-break:break-word;font-size:.9rem;margin:.75rem 0}\
button{font:inherit;padding:.7rem 1.1rem;border-radius:.6rem;border:1px solid #8886;background:#8881;margin:.35rem .5rem .35rem 0}\
button.go{background:#1a7f37;color:#fff;border-color:#1a7f37}\
button.no{background:#a40e26;color:#fff;border-color:#a40e26}\
input{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;border-radius:.5rem;border:1px solid #8886;background:transparent}\
label{display:block;margin:.75rem 0 .25rem;font-size:.9rem}\
.muted{opacity:.7;font-size:.9rem}\
form{display:inline-block}";

#[async_trait]
pub trait AppHooks: Send + Sync {
    async fn on_message(&self, text: String, msg_id: Option<i64>);
    async fn on_approval(
        &self,
        id: &str,
        yes: bool,
        choice: Option<&str>,
        reason: Option<&str>,
    ) -> Result<Value, String>;
    fn on_approval_pending(&self) -> Vec<Value>;
    async fn on_control(&self, action: &str) -> Result<Value, String>;
    fn on_goal(&self, action: &str, payload: Option<&Value>) -> Result<Value, String>;
    fn on_diag(&self, kind: &str) -> Result<Value, String>;
    fn on_provider(&self, action: &str, name: Option<&str>) -> Result<Value, String>;
    fn on_settings(&self) -> Vec<Value>;
    fn on_usage(&self, _days: i64) -> Value {
        json!({})
    }
    fn on_budget(&self, _set: Option<(Option<f64>, Option<u64>)>) -> Result<Value, String> {
        Ok(json!({ "budget": { "usd": 0.0, "tokens": 0 }, "paused": false }))
    }
    fn on_secret_saved(&self, _name: &str) {}
}

pub struct AppApiConfig {
    pub data_dir: PathBuf,
    pub host: String,
    pub port: u16,
    pub token: Option<String>,
    pub timezone: String,
    pub dashboard: bool,
}

impl AppApiConfig {
    pub fn new(data_dir: PathBuf) -> Self {
        Self {
            data_dir,
            host: DEFAULT_HOST.to_string(),
            port: DEFAULT_PORT,
            token: None,
            timezone: "UTC".to_string(),
            dashboard: false,
        }
    }
}

struct HttpErr {
    status: u16,
    msg: String,
}

impl HttpErr {
    fn new(status: u16, msg: impl Into<String>) -> Self {
        Self {
            status,
            msg: msg.into(),
        }
    }
}

pub struct AppApi {
    store: Arc<dyn Store>,
    hooks: Arc<dyn AppHooks>,
    clock: Arc<dyn Clock>,
    data_dir: PathBuf,
    out_dir: PathBuf,
    in_dir: PathBuf,
    host: String,
    port: AtomicU16,
    token: String,
    tz: String,
    dashboard: bool,
    wake: Arc<Notify>,
    stopping: AtomicBool,
    fails: Mutex<HashMap<String, (u32, f64)>>,
}

pub fn is_loopback_host(host: &str) -> bool {
    let h = host.trim().trim_start_matches('[').trim_end_matches(']');
    if h.eq_ignore_ascii_case("localhost") {
        return true;
    }
    h.parse::<IpAddr>().map(|ip| ip.is_loopback()).unwrap_or(false)
}

pub fn safe_name(name: &str) -> String {
    let normalized = name.replace('\\', "/");
    let base = normalized.rsplit('/').next().unwrap_or("");
    let cleaned: String = base
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ' ' | '-') {
                c
            } else {
                '_'
            }
        })
        .collect();
    let trimmed = cleaned.trim_matches(|c| c == ' ' || c == '.');
    let capped: String = trimmed.chars().take(120).collect();
    if capped.is_empty() {
        "file".to_string()
    } else {
        capped
    }
}

pub fn load_or_create_token(data_dir: &Path) -> Result<String, String> {
    let path = data_dir.join("app_token");
    if let Ok(existing) = fs::read_to_string(&path) {
        let t = existing.trim();
        if !t.is_empty() {
            return Ok(t.to_string());
        }
    }
    let tok = random_urlsafe(32).map_err(|e| format!("could not generate app token: {e}"))?;
    privatefs::private_write(&path, format!("{tok}\n").as_bytes())
        .map_err(|e| format!("could not write app_token: {e}"))?;
    Ok(tok)
}

fn redact_deep(v: Value) -> Value {
    match v {
        Value::String(s) => {
            if s.chars().count() >= 8 {
                Value::String(redact::redact(&s))
            } else {
                Value::String(s)
            }
        }
        Value::Array(arr) => Value::Array(arr.into_iter().map(redact_deep).collect()),
        Value::Object(map) => Value::Object(
            map.into_iter()
                .map(|(k, val)| (k, redact_deep(val)))
                .collect(),
        ),
        other => other,
    }
}

fn html_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}

fn consent_page(title: &str, body: &str) -> Vec<u8> {
    format!(
        "<!doctype html><html lang=\"en\"><head>\
<meta charset=\"utf-8\">\
<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\
<meta name=\"referrer\" content=\"no-referrer\">\
<meta name=\"robots\" content=\"noindex,nofollow\">\
<title>{}</title><style>{CONSENT_CSS}</style></head><body>\
<h1>{}</h1>\
<p class=\"muted\">stick {} ({})</p>{body}\
<p class=\"muted\">This page works once.</p>\
</body></html>",
        html_escape(title),
        html_escape(title),
        html_escape(buildinfo::version()),
        html_escape(buildinfo::sha())
    )
    .into_bytes()
}

fn is_consent_path(path: &str) -> bool {
    (path.starts_with("/c/")
        || path.starts_with("/s/")
        || path.starts_with("/f/")
        || path.starts_with("/r/"))
        && path.len() > 3
}

fn reason_phrase(status: u16) -> &'static str {
    match status {
        200 => "OK",
        202 => "Accepted",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        409 => "Conflict",
        413 => "Payload Too Large",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        _ => "Error",
    }
}

fn split_target(target: &str) -> (&str, &str) {
    match target.split_once('?') {
        Some((p, q)) => (p, q),
        None => (target, ""),
    }
}

fn percent_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        } else if bytes[i] == b'+' {
            out.push(b' ');
            i += 1;
            continue;
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn parse_query(q: &str) -> HashMap<String, String> {
    let mut map = HashMap::new();
    for pair in q.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (k, v) = pair.split_once('=').unwrap_or((pair, ""));
        map.insert(percent_decode(k), percent_decode(v));
    }
    map
}

fn mime_for(name: &str) -> &'static str {
    let ext = Path::new(name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "txt" | "md" | "log" => "text/plain; charset=utf-8",
        "json" => "application/json",
        "csv" => "text/csv; charset=utf-8",
        "pdf" => "application/pdf",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "html" | "htm" => "text/html; charset=utf-8",
        "zip" => "application/zip",
        _ => "application/octet-stream",
    }
}

fn history_row_to_json(r: &AppHistoryRow) -> Value {
    let mut obj = Map::new();
    if let Some(ref extra) = r.extra_json {
        if let Ok(Value::Object(m)) = serde_json::from_str::<Value>(extra) {
            for (k, v) in m {
                obj.insert(k, v);
            }
        }
    }
    obj.insert("id".to_string(), json!(r.id));
    obj.insert("role".to_string(), json!(r.role));
    obj.insert("type".to_string(), json!(r.msg_type));
    obj.insert("ts".to_string(), json!(r.ts));
    if let Some(ref text) = r.text {
        obj.insert("text".to_string(), json!(text));
    }
    Value::Object(obj)
}

fn json_to_history_row(v: &Value) -> Result<AppHistoryRow, HttpErr> {
    let obj = v
        .as_object()
        .ok_or_else(|| HttpErr::new(400, "bad message"))?;
    let id = obj
        .get("id")
        .and_then(|x| if x.is_boolean() { None } else { x.as_i64() })
        .ok_or_else(|| HttpErr::new(400, "bad message"))?;
    let ts = obj
        .get("ts")
        .and_then(|x| if x.is_boolean() { None } else { x.as_f64() })
        .filter(|t| t.is_finite())
        .ok_or_else(|| HttpErr::new(400, "bad message"))?;
    let role = obj
        .get("role")
        .and_then(Value::as_str)
        .filter(|r| matches!(*r, "user" | "agent"))
        .ok_or_else(|| HttpErr::new(400, "bad message"))?
        .to_string();
    let msg_type = obj
        .get("type")
        .and_then(Value::as_str)
        .filter(|t| matches!(*t, "message" | "reply" | "file" | "proactive" | "boundary"))
        .ok_or_else(|| HttpErr::new(400, "bad message"))?
        .to_string();
    let text = obj.get("text").and_then(Value::as_str).map(ToString::to_string);
    let mut extra = Map::new();
    for (k, val) in obj {
        if !matches!(k.as_str(), "id" | "role" | "type" | "ts" | "text") {
            extra.insert(k.clone(), val.clone());
        }
    }
    let extra_json = if extra.is_empty() {
        None
    } else {
        Some(Value::Object(extra).to_string())
    };
    Ok(AppHistoryRow {
        id,
        role,
        msg_type,
        text,
        extra_json,
        ts,
    })
}

fn find_bytes(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

async fn write_response(
    sock: &mut TcpStream,
    status: u16,
    ctype: &str,
    data: &[u8],
    extra: &str,
) -> std::io::Result<()> {
    let head = format!(
        "HTTP/1.1 {status} {}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n{extra}\r\n",
        reason_phrase(status),
        data.len()
    );
    sock.write_all(head.as_bytes()).await?;
    sock.write_all(data).await?;
    sock.flush().await
}

async fn write_json(sock: &mut TcpStream, status: u16, val: &Value) -> std::io::Result<()> {
    let body = serde_json::to_vec(val).unwrap_or_else(|_| b"{}".to_vec());
    write_response(sock, status, "application/json", &body, "").await
}

async fn write_html(sock: &mut TcpStream, status: u16, data: &[u8]) -> std::io::Result<()> {
    write_response(
        sock,
        status,
        "text/html; charset=utf-8",
        data,
        "Referrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'\r\n",
    )
    .await
}

impl AppApi {
    pub fn new(
        cfg: AppApiConfig,
        store: Arc<dyn Store>,
        hooks: Arc<dyn AppHooks>,
        clock: Arc<dyn Clock>,
    ) -> Result<Self, String> {
        if cfg.dashboard && !is_loopback_host(&cfg.host) {
            return Err(format!(
                "the dashboard is loopback only; refusing to serve it on {:?}. Bind the app API to 127.0.0.1 or turn services.app_dashboard off.",
                cfg.host
            ));
        }
        let out_dir = cfg.data_dir.join("out");
        let in_dir = cfg.data_dir.join("in");
        let _ = fs::create_dir_all(&out_dir);
        let _ = fs::create_dir_all(&in_dir);
        let token = match cfg.token {
            Some(t) if !t.trim().is_empty() => t.trim().to_string(),
            _ => load_or_create_token(&cfg.data_dir)?,
        };
        Ok(Self {
            store,
            hooks,
            clock,
            data_dir: cfg.data_dir,
            out_dir,
            in_dir,
            host: cfg.host,
            port: AtomicU16::new(cfg.port),
            token,
            tz: cfg.timezone,
            dashboard: cfg.dashboard,
            wake: Arc::new(Notify::new()),
            stopping: AtomicBool::new(false),
            fails: Mutex::new(HashMap::new()),
        })
    }

    pub fn token(&self) -> &str {
        &self.token
    }

    pub fn port(&self) -> u16 {
        self.port.load(Ordering::SeqCst)
    }

    pub fn stop(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        self.wake.notify_waiters();
    }

    pub async fn bind(&self) -> Result<TcpListener, String> {
        let addr = format!("{}:{}", self.host, self.port());
        let listener = TcpListener::bind(&addr)
            .await
            .map_err(|e| format!("app api bind {addr} failed: {e}"))?;
        if let Ok(local) = listener.local_addr() {
            self.port.store(local.port(), Ordering::SeqCst);
        }
        Ok(listener)
    }

    pub async fn serve(self: Arc<Self>, listener: TcpListener) {
        while !self.stopping.load(Ordering::SeqCst) {
            tokio::select! {
                accepted = listener.accept() => {
                    if let Ok((sock, peer)) = accepted {
                        let me = Arc::clone(&self);
                        tokio::spawn(async move {
                            me.handle_conn(sock, peer).await;
                        });
                    }
                }
                _ = self.wake.notified() => {
                    if self.stopping.load(Ordering::SeqCst) {
                        break;
                    }
                }
            }
        }
    }

    pub async fn start_spawned(self: Arc<Self>) -> Result<(SocketAddr, JoinHandle<()>), String> {
        let listener = self.bind().await?;
        let addr = listener
            .local_addr()
            .map_err(|e| format!("local_addr failed: {e}"))?;
        let handle = tokio::spawn(async move {
            self.serve(listener).await;
        });
        Ok((addr, handle))
    }

    pub fn events_since(&self, since: i64, limit: usize) -> Vec<Value> {
        self.store
            .app_events_since(since, limit)
            .unwrap_or_default()
            .into_iter()
            .map(|r| {
                let mut obj = match serde_json::from_str::<Value>(&r.payload_json) {
                    Ok(Value::Object(m)) => m,
                    _ => Map::new(),
                };
                obj.insert("seq".to_string(), json!(r.seq));
                obj.insert("type".to_string(), json!(r.event_type));
                obj.insert("ts".to_string(), json!(r.ts));
                Value::Object(obj)
            })
            .collect()
    }

    fn auth_check(&self, peer: &str, header: &str) -> Result<(), HttpErr> {
        let got = header
            .strip_prefix("Bearer ")
            .or_else(|| header.strip_prefix("bearer "))
            .map(str::trim)
            .unwrap_or("");
        if constant_time_eq(got.as_bytes(), self.token.as_bytes()) {
            self.fails
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .remove(peer);
            return Ok(());
        }
        let now = self.clock.now_unix();
        let mut map = self.fails.lock().unwrap_or_else(|e| e.into_inner());
        if let Some((_, until)) = map.get(peer) {
            if *until > now {
                return Err(HttpErr::new(429, "locked out, try later"));
            }
        }
        if got.is_empty() {
            return Err(HttpErr::new(401, "bad token"));
        }
        let (mut n, until_prev) = map.get(peer).copied().unwrap_or((0, 0.0));
        if until_prev > 0.0 && until_prev <= now {
            n = 0;
        }
        n += 1;
        let until = if n >= LOCK_TRIES {
            now + LOCK_SECONDS
        } else {
            0.0
        };
        map.insert(peer.to_string(), (n, until));
        Err(HttpErr::new(401, "bad token"))
    }

    fn origin_ok(&self, headers: &HashMap<String, String>) -> bool {
        let origin = headers
            .get("origin")
            .map(|s| s.trim_end_matches('/'))
            .unwrap_or("");
        if origin.is_empty() {
            return true;
        }
        let base = consent::base_url();
        if !base.is_empty() && origin == base {
            return true;
        }
        let p = self.port();
        origin == format!("http://{}:{p}", self.host) || origin == format!("http://localhost:{p}")
    }

    async fn read_request(
        &self,
        sock: &mut TcpStream,
    ) -> Result<(String, String, HashMap<String, String>, Vec<u8>), HttpErr> {
        let mut buf = Vec::with_capacity(4096);
        let mut tmp = [0u8; 4096];
        let header_end = loop {
            let n = tokio::time::timeout(Duration::from_secs(30), sock.read(&mut tmp))
                .await
                .map_err(|_| HttpErr::new(408, "timeout"))?
                .map_err(|_| HttpErr::new(400, "closed"))?;
            if n == 0 {
                return Err(HttpErr::new(400, "closed"));
            }
            buf.extend_from_slice(&tmp[..n]);
            if let Some(pos) = find_bytes(&buf, b"\r\n\r\n") {
                break pos + 4;
            }
            if buf.len() > MAX_HEADER {
                return Err(HttpErr::new(400, "headers too large"));
            }
        };
        let head = String::from_utf8_lossy(&buf[..header_end - 4]);
        let mut lines = head.split("\r\n");
        let req_line = lines.next().unwrap_or("");
        let mut parts = req_line.split(' ');
        let method = parts
            .next()
            .filter(|s| !s.is_empty())
            .ok_or_else(|| HttpErr::new(400, "bad request line"))?
            .to_ascii_uppercase();
        let target = parts
            .next()
            .filter(|s| !s.is_empty())
            .ok_or_else(|| HttpErr::new(400, "bad request line"))?
            .to_string();
        if parts.next().is_none() || parts.next().is_some() {
            return Err(HttpErr::new(400, "bad request line"));
        }
        let mut headers = HashMap::new();
        for ln in lines {
            if let Some((k, v)) = ln.split_once(':') {
                headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
            }
        }
        let cl: usize = match headers.get("content-length") {
            Some(s) if !s.is_empty() => s
                .parse::<usize>()
                .map_err(|_| HttpErr::new(400, "bad content-length"))?,
            _ => 0,
        };
        if cl > MAX_BODY {
            return Err(HttpErr::new(413, "too large"));
        }
        while buf.len() < header_end + cl {
            let n = tokio::time::timeout(Duration::from_secs(30), sock.read(&mut tmp))
                .await
                .map_err(|_| HttpErr::new(408, "timeout"))?
                .map_err(|_| HttpErr::new(400, "closed"))?;
            if n == 0 {
                return Err(HttpErr::new(400, "closed"));
            }
            buf.extend_from_slice(&tmp[..n]);
        }
        let body = buf[header_end..header_end + cl].to_vec();
        Ok((method, target, headers, body))
    }

    async fn handle_conn(self: Arc<Self>, mut sock: TcpStream, peer_addr: SocketAddr) {
        let peer_ip = peer_addr.ip().to_string();
        let res = self.dispatch(&mut sock, &peer_ip).await;
        if let Err(e) = res {
            let _ = write_json(&mut sock, e.status, &json!({ "ok": false, "error": e.msg })).await;
        }
    }

    async fn dispatch(
        self: &Arc<Self>,
        sock: &mut TcpStream,
        peer_ip: &str,
    ) -> Result<(), HttpErr> {
        let (method, target, headers, body) = self.read_request(sock).await?;
        let (path, query_raw) = split_target(&target);

        if is_consent_path(path) {
            return self.handle_consent(sock, &method, path, &headers, &body).await;
        }
        // The link carries its own credential: a tap from a chat cannot send a header.
        if let Some(token) = path.strip_prefix(crate::filelinks::PREFIX) {
            return self.handle_download(sock, &method, token.trim_end_matches('/')).await;
        }
        if headers.contains_key("origin") {
            return Err(HttpErr::new(403, "browser origin refused"));
        }
        if self.dashboard && path == "/dashboard" {
            return self
                .handle_dashboard(sock, &method, &headers, peer_ip)
                .await;
        }
        let auth = headers.get("authorization").map(String::as_str).unwrap_or("");
        self.auth_check(peer_ip, auth)?;
        let query = parse_query(query_raw);
        self.route(sock, &method, path, &query, &headers, &body)
            .await
    }

    async fn handle_dashboard(
        &self,
        sock: &mut TcpStream,
        method: &str,
        headers: &HashMap<String, String>,
        peer_ip: &str,
    ) -> Result<(), HttpErr> {
        if !is_loopback_host(peer_ip)
            || headers.contains_key("x-forwarded-for")
            || headers.contains_key("forwarded")
            || headers.contains_key("x-real-ip")
        {
            return Err(HttpErr::new(403, "the dashboard is loopback only"));
        }
        let mut auth = headers
            .get("authorization")
            .map(String::as_str)
            .unwrap_or("")
            .to_string();
        if auth.len() >= 6 && auth[..6].eq_ignore_ascii_case("basic ") {
            if let Ok(raw) = base64::decode(auth[6..].trim()) {
                let s = String::from_utf8_lossy(&raw);
                let pw = s.split_once(':').map(|(_, p)| p).unwrap_or("");
                auth = format!("Bearer {pw}");
            } else {
                auth = "Bearer ".to_string();
            }
        }
        if let Err(e) = self.auth_check(peer_ip, &auth) {
            if e.status == 401 {
                let _ = write_response(
                    sock,
                    401,
                    "text/plain; charset=utf-8",
                    b"bad token\n",
                    "WWW-Authenticate: Basic realm=\"stick\", charset=\"UTF-8\"\r\n",
                )
                .await;
                return Ok(());
            }
            return Err(e);
        }
        if method != "GET" {
            let _ = write_response(
                sock,
                405,
                "text/plain; charset=utf-8",
                b"the dashboard is read-only\n",
                "Allow: GET\r\n",
            )
            .await;
            return Ok(());
        }
        let health = self.build_health().await;
        let usage = self.hooks.on_usage(7);
        let (msgs, _) = self
            .store
            .app_history_page(None, DASHBOARD_HISTORY)
            .unwrap_or_default();
        let last_seq = self.store.app_last_seq().unwrap_or(0);
        let since = (last_seq - DASHBOARD_EVENTS as i64).max(0);
        let tool_runs: Vec<Value> = self
            .events_since(since, DASHBOARD_EVENTS)
            .into_iter()
            .filter(|ev| ev.get("type").and_then(Value::as_str) == Some("tool_call"))
            .collect();
        let html = format!(
            "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">\
<title>stick</title><style>{CONSENT_CSS}body{{max-width:60rem}}\
table{{border-collapse:collapse;margin:.5rem 0}}\
td,th{{border:1px solid #8884;padding:.25rem .5rem;text-align:left;font-size:.9rem}}</style></head>\
<body><h1>stick</h1><p class=\"muted\">Read-only. Every figure comes from the API route named beside it.</p>\
<h2>Health</h2><p class=\"muted\">from /v1/health</p><pre data-src=\"/v1/health\" data-path=\"\">{}</pre>\
<h2>Spend, last 7 days</h2><p class=\"muted\">from /v1/usage?days=7</p><pre data-src=\"/v1/usage?days=7\" data-path=\"\">{}</pre>\
<h2>Recent conversation</h2><p class=\"muted\">from /v1/history?limit={DASHBOARD_HISTORY} ({} rows, last seq {last_seq})</p>\
<h2>Recent tool runs</h2><p class=\"muted\">from /v1/events?since={since} ({} calls)</p>\
</body></html>",
            html_escape(&serde_json::to_string_pretty(&health).unwrap_or_default()),
            html_escape(&serde_json::to_string_pretty(&usage).unwrap_or_default()),
            msgs.len(),
            tool_runs.len()
        );
        let _ = write_response(
            sock,
            200,
            "text/html; charset=utf-8",
            html.as_bytes(),
            "Referrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'\r\n",
        )
        .await;
        Ok(())
    }

    async fn handle_download(&self, sock: &mut TcpStream, method: &str, token: &str) -> Result<(), HttpErr> {
        if method != "GET" && method != "HEAD" {
            return Err(HttpErr::new(405, "method not allowed"));
        }
        let missing = || HttpErr::new(404, "not found");
        let (path, name) =
            crate::filelinks::resolve(self.store.as_ref(), token, self.clock.now_unix()).ok_or_else(missing)?;
        let mut file = tokio::fs::File::open(&path).await.map_err(|_| missing())?;
        let size = file.metadata().await.map_err(|_| missing())?.len();
        let name: String = name.chars().map(|c| if c.is_control() || c == '"' || c == '\\' { '_' } else { c }).collect();
        let head = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: {size}\r\n\
             Content-Disposition: attachment; filename=\"{name}\"\r\nReferrer-Policy: no-referrer\r\n\
             X-Content-Type-Options: nosniff\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
        );
        // The headers are out after this, so a broken copy just ends the connection.
        if sock.write_all(head.as_bytes()).await.is_ok() && method == "GET" {
            let _ = tokio::io::copy(&mut file, sock).await;
        }
        Ok(())
    }

    async fn handle_consent(
        &self,
        sock: &mut TcpStream,
        method: &str,
        path: &str,
        headers: &HashMap<String, String>,
        body: &[u8],
    ) -> Result<(), HttpErr> {
        let kind = if path.starts_with("/c/") {
            "approve"
        } else if path.starts_with("/f/") {
            "factor_enrol"
        } else if path.starts_with("/r/") {
            "reveal"
        } else {
            "secret"
        };
        let token = percent_decode(&path[3..]);
        let gate = if token.is_empty() {
            None
        } else {
            consent::by_token(&token).filter(|g| g.kind == kind)
        };
        if method == "GET" {
            let Some(g) = gate else {
                let _ = write_html(
                    sock,
                    404,
                    &consent_page(
                        "This link is not valid",
                        "<p>The link is wrong, or it has already been used.</p>",
                    ),
                )
                .await;
                return Ok(());
            };
            if g.state != "open" {
                let _ = write_html(
                    sock,
                    200,
                    &consent_page(
                        "Already answered",
                        &format!(
                            "<p>This request was <b>{}</b>. Nothing more to do here.</p>",
                            html_escape(&g.state)
                        ),
                    ),
                )
                .await;
                return Ok(());
            }
            let page = self.render_consent_form(&g);
            let _ = write_html(sock, 200, &page).await;
            return Ok(());
        }
        if method != "POST" {
            return Err(HttpErr::new(405, "method not allowed"));
        }
        if !self.origin_ok(headers) {
            return Err(HttpErr::new(403, "cross-site request refused"));
        }
        let form = parse_query(&String::from_utf8_lossy(body));
        match kind {
            "reveal" => {
                // Never revealed on GET (link previews cannot burn it).
                let res = consent::reveal(&token, Some(&consent::Principal::link()))
                    .map_err(|e| HttpErr::new(500, e.0))?;
                let name = html_escape(&res.name);
                let (status, page) = match res.outcome.as_str() {
                    "shown" => (
                        200,
                        consent_page(
                            "Your new password",
                            &format!(
                                "<p>The new password for <b>{name}</b>:</p><pre>{}</pre><p class=\"muted\">This is the only time it is shown.</p>",
                                html_escape(res.value.as_deref().unwrap_or(""))
                            ),
                        ),
                    ),
                    "unknown" => (
                        404,
                        consent_page(
                            "This link is not valid",
                            "<p>The link is wrong, or it has already been used.</p>",
                        ),
                    ),
                    "stale" => (
                        200,
                        consent_page(
                            "This password changed again",
                            &format!("<p>The password for <b>{name}</b> changed after this link was made.</p>"),
                        ),
                    ),
                    _ => (
                        200,
                        consent_page(
                            "Nothing to show",
                            "<p>This link was already used, or it ran out of time.</p>",
                        ),
                    ),
                };
                let _ = write_html(sock, status, &page).await;
                Ok(())
            }
            "factor_enrol" => {
                let _ = consent::resolve(&token, true, &consent::Principal::link(), "", "once", "");
                let _ = write_html(
                    sock,
                    200,
                    &consent_page(
                        "Authenticator saved",
                        "<p>Saved. The next destructive action will ask for a code.</p>",
                    ),
                )
                .await;
                Ok(())
            }
            "approve" => {
                let dec = form.get("decision").map(String::as_str).unwrap_or("");
                let yes = dec == "approve";
                let choice = form.get("choice").map(String::as_str).unwrap_or("once");
                let reason = form.get("reason").map(String::as_str).unwrap_or("");
                let code = form.get("code").map(String::as_str).unwrap_or("");
                let res = consent::resolve(
                    &token,
                    yes,
                    &consent::Principal::link(),
                    reason,
                    choice,
                    code,
                )
                .map_err(|e| HttpErr::new(500, e.0))?;
                if matches!(res.outcome.as_str(), "code_refused" | "needs_factor") {
                    let _ = write_html(
                        sock,
                        200,
                        &consent_page(
                            "That code did not work",
                            &format!("<p>{}. Nothing was approved.</p>", html_escape(&res.why)),
                        ),
                    )
                    .await;
                    return Ok(());
                }
                if let Some(ref g) = res.gate {
                    if matches!(res.outcome.as_str(), "approved" | "denied") && !g.card.is_empty() {
                        let _ = self
                            .hooks
                            .on_approval(
                                &g.card,
                                res.outcome == "approved",
                                Some(if res.outcome == "approved" { choice } else { "deny" }),
                                (!reason.is_empty()).then_some(reason),
                            )
                            .await;
                    }
                }
                let (status, title, msg) = match res.outcome.as_str() {
                    "approved" => (200, "Approved", "Done. Stick will run that action now."),
                    "denied" => (200, "Denied", "Nothing will run."),
                    "unknown" => (404, "This link is not valid", "The link is wrong, or it has already been used."),
                    _ => (200, "Nothing left to answer", "This request was already answered or expired."),
                };
                let _ = write_html(sock, status, &consent_page(title, &format!("<p>{msg}</p>"))).await;
                Ok(())
            }
            _ => {
                let value = form.get("value").map(String::as_str).unwrap_or("");
                if value.is_empty() {
                    let _ = write_html(
                        sock,
                        400,
                        &consent_page("Nothing entered", "<p>Go back and type the secret.</p>"),
                    )
                    .await;
                    return Ok(());
                }
                if value.len() > 8000 {
                    let _ = write_html(
                        sock,
                        413,
                        &consent_page("Too long", "<p>That value is too long to store.</p>"),
                    )
                    .await;
                    return Ok(());
                }
                let hosts: Vec<String> = form
                    .get("hosts")
                    .map(|h| {
                        h.split(|c: char| c == ',' || c.is_whitespace())
                            .filter(|s| !s.is_empty())
                            .map(ToString::to_string)
                            .collect()
                    })
                    .unwrap_or_default();
                let hosts_arg = (!hosts.is_empty()).then_some(hosts.as_slice());
                let res = consent::submit_secret(
                    &token,
                    value,
                    hosts_arg,
                    Some(&consent::Principal::link()),
                )
                .map_err(|e| HttpErr::new(500, e.0))?;
                let (status, page) = match res.outcome.as_str() {
                    "saved" => {
                        self.hooks.on_secret_saved(&res.name);
                        (
                            200,
                            consent_page(
                                "Saved",
                                &format!(
                                    "<p>Stick has <b>{}</b>. The value never went through the chat.</p>",
                                    html_escape(&res.name)
                                ),
                            ),
                        )
                    }
                    "refused" => (
                        400,
                        consent_page(
                            "Not saved",
                            &format!("<p>{}. Ask Stick for a new link.</p>", html_escape(&res.why)),
                        ),
                    ),
                    "unknown" => (
                        404,
                        consent_page(
                            "This link is not valid",
                            "<p>The link is wrong, or it has already been used.</p>",
                        ),
                    ),
                    _ => (
                        200,
                        consent_page(
                            "Nothing left to answer",
                            "<p>This link was already used, or it ran out of time.</p>",
                        ),
                    ),
                };
                let _ = write_html(sock, status, &page).await;
                Ok(())
            }
        }
    }

    fn render_consent_form(&self, g: &consent::Gate) -> Vec<u8> {
        let mins = ((g.expires_at - self.clock.now_unix()) / 60.0).max(0.0) as i64;
        if g.kind == "factor_enrol" {
            return match secondfactor::enrol(&self.data_dir) {
                Ok(uri) => consent_page(
                    "Set up the authenticator",
                    &format!(
                        "<p>Add this to your authenticator app:</p><pre>{}</pre>\
<form method=\"post\"><input type=\"hidden\" name=\"done\" value=\"1\">\
<button class=\"go\" type=\"submit\">I have added it</button></form>",
                        html_escape(&uri)
                    ),
                ),
                Err(e) => consent_page(
                    "The authenticator could not be set up",
                    &format!("<p>{}</p>", html_escape(&e.0)),
                ),
            };
        }
        if g.kind == "reveal" {
            return consent_page(
                "Your new password",
                &format!(
                    "<p>Stick made a new password for <b>{}</b>.</p>\
<p class=\"muted\">Press the button to see it once (expires in {mins} min).</p>\
<form method=\"post\"><input type=\"hidden\" name=\"show\" value=\"1\">\
<button class=\"go\" type=\"submit\">Show the password</button></form>",
                    html_escape(&g.secret_name)
                ),
            );
        }
        if g.kind == "secret" {
            let hosts = g.hosts.join(", ");
            return consent_page(
                "Save a secret",
                &format!(
                    "<p>Save the secret <b>{}</b> for {}.</p>\
<form method=\"post\" autocomplete=\"off\">\
<label for=\"value\">The secret</label>\
<input id=\"value\" name=\"value\" type=\"password\" autocomplete=\"new-password\" required>\
<label for=\"hosts\">Hosts (comma separated)</label>\
<input id=\"hosts\" name=\"hosts\" value=\"{}\">\
<p><button class=\"go\" type=\"submit\">Save</button></p></form>",
                    html_escape(&g.secret_name),
                    html_escape(if hosts.is_empty() { "the hosts you list" } else { &hosts }),
                    html_escape(&hosts)
                ),
            );
        }
        if consent::is_vault_use(g) && !g.needs_factor {
            let where_s = html_escape(&consent::vault_origin(g));
            let name = html_escape(&g.secret_name);
            return consent_page(
                "Use a saved item on another site?",
                &format!(
                    "<pre>{}</pre><p>Let Stick fill <b>{name}</b> on <b>{where_s}</b>?</p>\
<form method=\"post\"><input type=\"hidden\" name=\"decision\" value=\"approve\">\
<input type=\"hidden\" name=\"choice\" value=\"once\"><button class=\"go\" type=\"submit\">Allow once</button></form>\
<form method=\"post\"><input type=\"hidden\" name=\"decision\" value=\"approve\">\
<input type=\"hidden\" name=\"choice\" value=\"always\"><button type=\"submit\">Always allow</button></form>\
<form method=\"post\"><input type=\"hidden\" name=\"decision\" value=\"deny\">\
<button class=\"no\" type=\"submit\">Deny</button></form>",
                    html_escape(&g.summary)
                ),
            );
        }
        let code_field = if g.needs_factor {
            "<label for=\"code\">Code from your authenticator</label>\
<input id=\"code\" name=\"code\" inputmode=\"numeric\" maxlength=\"6\" required>"
        } else {
            ""
        };
        consent_page(
            "Approve this?",
            &format!(
                "<pre>{}</pre><p class=\"muted\">risk: {} &middot; expires in {mins} min &middot; one use</p>\
<form method=\"post\"><input type=\"hidden\" name=\"decision\" value=\"approve\">{code_field}\
<button class=\"go\" type=\"submit\">Approve</button></form>\
<form method=\"post\"><input type=\"hidden\" name=\"decision\" value=\"deny\">\
<button class=\"no\" type=\"submit\">Deny</button></form>",
                html_escape(&g.summary),
                html_escape(&g.risk)
            ),
        )
    }

    async fn build_health(&self) -> Value {
        let mut out = Map::new();
        out.insert("version".to_string(), json!(buildinfo::version()));
        out.insert("build".to_string(), json!(buildinfo::sha()));
        match self.hooks.on_control("status").await {
            Ok(Value::Object(extra)) => {
                out.insert("ok".to_string(), json!(true));
                for (k, v) in extra {
                    out.insert(k, v);
                }
            }
            Ok(_) => {
                out.insert("ok".to_string(), json!(true));
            }
            Err(e) => {
                out.insert("ok".to_string(), json!(false));
                out.insert("partial".to_string(), json!(true));
                out.insert("status_error".to_string(), json!(e));
                out.insert(
                    "why".to_string(),
                    json!("the control plane did not answer, so this is the app process only and not a working box"),
                );
            }
        }
        Value::Object(out)
    }

    fn parse_json(body: &[u8]) -> Result<Map<String, Value>, HttpErr> {
        let raw = if body.is_empty() { "{}" } else { std::str::from_utf8(body).map_err(|_| HttpErr::new(400, "bad json"))? };
        let val: Value = serde_json::from_str(raw).map_err(|_| HttpErr::new(400, "bad json"))?;
        val.as_object()
            .cloned()
            .ok_or_else(|| HttpErr::new(400, "json object expected"))
    }

    async fn route(
        self: &Arc<Self>,
        sock: &mut TcpStream,
        method: &str,
        path: &str,
        query: &HashMap<String, String>,
        headers: &HashMap<String, String>,
        body: &[u8],
    ) -> Result<(), HttpErr> {
        if path == "/v1/health" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let h = self.build_health().await;
            let _ = write_json(sock, 200, &h).await;
            return Ok(());
        }
        if path == "/v1/message" {
            if method != "POST" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            return self.handle_message(sock, &Self::parse_json(body)?).await;
        }
        if path == "/v1/events" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let raw = query
                .get("since")
                .or_else(|| headers.get("last-event-id"))
                .map(String::as_str)
                .unwrap_or("0");
            let since: i64 = raw
                .parse::<i64>()
                .map_err(|_| HttpErr::new(400, "bad since"))?
                .max(0);
            self.stream_events(sock, since).await;
            return Ok(());
        }
        if path == "/v1/settings" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let _ = write_json(
                sock,
                200,
                &json!({ "ok": true, "settings": self.hooks.on_settings() }),
            )
            .await;
            return Ok(());
        }
        if path == "/v1/usage" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let days: i64 = query
                .get("days")
                .map(String::as_str)
                .unwrap_or("7")
                .parse()
                .map_err(|_| HttpErr::new(400, "bad days"))?;
            let _ = write_json(sock, 200, &self.hooks.on_usage(days.clamp(1, 90))).await;
            return Ok(());
        }
        if path == "/v1/usage/budget" {
            let set = if method == "POST" {
                let d = Self::parse_json(body)?;
                let usd = d.get("usd").and_then(Value::as_f64);
                let tokens = d.get("tokens").and_then(Value::as_u64);
                Some((usd, tokens))
            } else if method == "GET" {
                None
            } else {
                return Err(HttpErr::new(405, "method not allowed"));
            };
            let res = self.hooks.on_budget(set).map_err(|e| HttpErr::new(400, e))?;
            let _ = write_json(sock, 200, &res).await;
            return Ok(());
        }
        if matches!(path, "/v1/status" | "/v1/doctor" | "/v1/diagnostics") {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let kind = &path["/v1/".len()..];
            let res = self.hooks.on_diag(kind).map_err(|e| HttpErr::new(404, e))?;
            let _ = write_json(sock, 200, &res).await;
            return Ok(());
        }
        if path == "/v1/approval/pending" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let _ = write_json(
                sock,
                200,
                &json!({ "ok": true, "approvals": self.hooks.on_approval_pending() }),
            )
            .await;
            return Ok(());
        }
        if path == "/v1/approval" {
            if method != "POST" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let obj = Self::parse_json(body)?;
            let aid = obj
                .get("id")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .ok_or_else(|| HttpErr::new(400, "want id and decision yes|no|once|session|always|deny"))?;
            let mut dec = obj
                .get("decision")
                .and_then(Value::as_str)
                .unwrap_or("");
            let mut choice = obj.get("choice").and_then(Value::as_str);
            if matches!(dec, "once" | "session" | "always" | "deny") {
                if choice.is_none() {
                    choice = Some(dec);
                }
                dec = if dec == "deny" { "no" } else { "yes" };
            }
            if !matches!(dec, "yes" | "no") {
                return Err(HttpErr::new(
                    400,
                    "want id and decision yes|no|once|session|always|deny",
                ));
            }
            let reason = obj.get("reason").and_then(Value::as_str);
            let res = self
                .hooks
                .on_approval(aid, dec == "yes", choice, reason)
                .await
                .map_err(|e| HttpErr::new(404, e))?;
            let _ = write_json(sock, 200, &res).await;
            return Ok(());
        }
        if path == "/v1/files" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let _ = write_json(sock, 200, &self.files_listing()).await;
            return Ok(());
        }
        if let Some(raw_name) = path.strip_prefix("/v1/file/") {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            return self.serve_file(sock, &percent_decode(raw_name)).await;
        }
        if path == "/v1/history" {
            if method == "GET" {
                let before = query
                    .get("before")
                    .filter(|s| !s.is_empty())
                    .map(|s| s.parse::<i64>().map_err(|_| HttpErr::new(400, "bad before")))
                    .transpose()?;
                let limit: usize = query
                    .get("limit")
                    .map(String::as_str)
                    .unwrap_or("50")
                    .parse()
                    .map_err(|_| HttpErr::new(400, "bad limit"))?;
                let (rows, has_more) = self
                    .store
                    .app_history_page(before, limit.clamp(1, HISTORY_MAX))
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                let oldest_id = rows.first().map(|r| r.id);
                let msgs: Vec<Value> = rows.iter().map(history_row_to_json).collect();
                let last_seq = self.store.app_last_seq().unwrap_or(0);
                let _ = write_json(
                    sock,
                    200,
                    &json!({
                        "ok": true,
                        "messages": msgs,
                        "has_more": has_more,
                        "oldest_id": oldest_id,
                        "last_seq": last_seq,
                    }),
                )
                .await;
                return Ok(());
            }
            if method == "DELETE" {
                let day = query
                    .get("day")
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| HttpErr::new(400, "missing day"))?;
                let (lo, hi) = day_bounds_unix(day, &self.tz)?;
                let removed = self
                    .store
                    .app_history_delete_range(lo, hi)
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                let list: Vec<Value> = removed.iter().map(history_row_to_json).collect();
                let _ = write_json(sock, 200, &json!({ "ok": true, "removed": list })).await;
                return Ok(());
            }
            return Err(HttpErr::new(405, "method not allowed"));
        }
        if let Some(raw_id) = path.strip_prefix("/v1/history/") {
            if raw_id == "restore" {
                if method != "POST" {
                    return Err(HttpErr::new(405, "method not allowed"));
                }
                let obj = Self::parse_json(body)?;
                let arr = obj
                    .get("messages")
                    .and_then(Value::as_array)
                    .ok_or_else(|| HttpErr::new(400, "messages must be a list"))?;
                let mut rows = Vec::with_capacity(arr.len());
                for item in arr {
                    rows.push(json_to_history_row(item)?);
                }
                let restored = self
                    .store
                    .app_history_restore(&rows)
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                let _ = write_json(sock, 200, &json!({ "ok": true, "restored": restored })).await;
                return Ok(());
            }
            if raw_id == "search" {
                if method != "GET" {
                    return Err(HttpErr::new(405, "method not allowed"));
                }
                let q = query
                    .get("q")
                    .map(|s| s.trim())
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| HttpErr::new(400, "missing q"))?;
                let before = query
                    .get("before")
                    .filter(|s| !s.is_empty())
                    .map(|s| s.parse::<i64>().map_err(|_| HttpErr::new(400, "bad before")))
                    .transpose()?;
                let limit: usize = query
                    .get("limit")
                    .map(String::as_str)
                    .unwrap_or("50")
                    .parse()
                    .map_err(|_| HttpErr::new(400, "bad limit"))?;
                let (rows, has_more) = self
                    .store
                    .app_history_search(q, before, limit.clamp(1, HISTORY_MAX))
                    .map_err(|e| HttpErr::new(400, e.to_string()))?;
                let oldest_id = rows.last().map(|r| r.id);
                let msgs: Vec<Value> = rows.iter().map(history_row_to_json).collect();
                let _ = write_json(
                    sock,
                    200,
                    &json!({
                        "ok": true,
                        "q": q,
                        "messages": msgs,
                        "has_more": has_more,
                        "oldest_id": oldest_id,
                    }),
                )
                .await;
                return Ok(());
            }
            if method == "DELETE" {
                let id: i64 = raw_id
                    .parse()
                    .map_err(|_| HttpErr::new(400, "bad id"))?;
                let removed = self
                    .store
                    .app_history_delete(id)
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                if removed.is_empty() {
                    return Err(HttpErr::new(404, "no such message"));
                }
                let list: Vec<Value> = removed.iter().map(history_row_to_json).collect();
                let _ = write_json(sock, 200, &json!({ "ok": true, "removed": list })).await;
                return Ok(());
            }
            return Err(HttpErr::new(405, "method not allowed"));
        }
        if path == "/v1/secret" {
            return self.handle_secret(sock, method, query, body).await;
        }
        if path == "/v1/goal" {
            return self.handle_goal(sock, method, query, body).await;
        }
        if path == "/v1/memory" || path.starts_with("/v1/memory/") {
            return self.handle_memory(sock, method, path, query, body).await;
        }
        if path == "/v1/board" {
            if method != "GET" {
                return Err(HttpErr::new(405, "method not allowed"));
            }
            let lim: usize = query
                .get("limit")
                .map(String::as_str)
                .unwrap_or("100")
                .parse()
                .map_err(|_| HttpErr::new(400, "limit must be a number"))?;
            let _ = write_json(sock, 200, &self.build_board(lim)).await;
            return Ok(());
        }
        if path == "/v1/commitments" && method == "GET" {
            let st = query.get("status").map(String::as_str).unwrap_or("open");
            let rows = self
                .store
                .commitments_list(st)
                .map_err(|e| HttpErr::new(400, e.to_string()))?;
            let _ = write_json(sock, 200, &json!({ "ok": true, "commitments": rows })).await;
            return Ok(());
        }
        if path == "/v1/commitments/status" && method == "POST" {
            let obj = Self::parse_json(body)?;
            let id = obj
                .get("id")
                .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
                .ok_or_else(|| HttpErr::new(400, "missing id"))?;
            let st = obj
                .get("status")
                .and_then(Value::as_str)
                .ok_or_else(|| HttpErr::new(400, "status is open, done or cancelled"))?;
            let updated = self
                .store
                .commitment_set_status(id, st)
                .map_err(|e| HttpErr::new(400, e.to_string()))?
                .ok_or_else(|| HttpErr::new(404, "no such commitment"))?;
            let _ = write_json(sock, 200, &json!({ "ok": true, "commitment": updated })).await;
            return Ok(());
        }
        if path == "/v1/constraints" && method == "GET" {
            let rows = self.store.constraints_list().unwrap_or_default();
            let _ = write_json(sock, 200, &json!({ "ok": true, "constraints": rows })).await;
            return Ok(());
        }
        if path == "/v1/constraints" && method == "POST" {
            let obj = Self::parse_json(body)?;
            let text = obj
                .get("text")
                .and_then(Value::as_str)
                .ok_or_else(|| HttpErr::new(400, "missing text"))?;
            let row = self
                .store
                .constraint_add(text, "owner", self.clock.now_unix())
                .map_err(|e| HttpErr::new(400, e.to_string()))?;
            let _ = write_json(sock, 200, &json!({ "ok": true, "constraint": row })).await;
            return Ok(());
        }
        if path == "/v1/constraints/remove" && method == "POST" {
            let obj = Self::parse_json(body)?;
            let id = obj
                .get("id")
                .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
                .ok_or_else(|| HttpErr::new(400, "missing id"))?;
            if !self
                .store
                .constraint_remove(id, true)
                .map_err(|e| HttpErr::new(500, e.to_string()))?
            {
                return Err(HttpErr::new(404, "no such constraint"));
            }
            let _ = write_json(sock, 200, &json!({ "ok": true })).await;
            return Ok(());
        }
        if path == "/v1/summary/versions" && method == "GET" {
            let rows = self
                .store
                .summary_versions_list("chat", 50)
                .unwrap_or_default();
            let _ = write_json(sock, 200, &json!({ "ok": true, "versions": rows })).await;
            return Ok(());
        }
        if path == "/v1/summary/restore" && method == "POST" {
            let obj = Self::parse_json(body)?;
            let id = obj
                .get("id")
                .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
                .ok_or_else(|| HttpErr::new(400, "missing id"))?;
            if !self
                .store
                .summary_version_restore(id, self.clock.now_unix())
                .map_err(|e| HttpErr::new(500, e.to_string()))?
            {
                return Err(HttpErr::new(404, "no such summary version"));
            }
            let _ = write_json(sock, 200, &json!({ "ok": true })).await;
            return Ok(());
        }
        if path == "/v1/provider" {
            let (act, name) = if method == "GET" {
                ("list", None)
            } else if method == "POST" {
                let obj = Self::parse_json(body)?;
                ("set", obj.get("name").and_then(Value::as_str).map(ToString::to_string))
            } else {
                return Err(HttpErr::new(405, "method not allowed"));
            };
            let res = self
                .hooks
                .on_provider(act, name.as_deref())
                .map_err(|e| HttpErr::new(404, e))?;
            let _ = write_json(sock, 200, &res).await;
            return Ok(());
        }
        if path == "/v1/session/new" && method == "POST" {
            let res = self
                .hooks
                .on_control("new")
                .await
                .map_err(|e| HttpErr::new(500, e))?;
            let _ = write_json(sock, 200, &merge_ok(res)).await;
            return Ok(());
        }
        if path == "/v1/clear" && matches!(method, "POST" | "DELETE")
            || path == "/v1/chat/clear" && method == "POST"
        {
            let _ = self.store.app_history_clear();
            let res = self
                .hooks
                .on_control("clear")
                .await
                .unwrap_or_else(|_| json!({}));
            let _ = write_json(sock, 200, &merge_ok(res)).await;
            return Ok(());
        }
        if matches!(path, "/v1/stop" | "/v1/pause" | "/v1/resume") && method == "POST" {
            let mut action = &path["/v1/".len()..];
            if action == "pause" && !body.is_empty() {
                if let Ok(Value::Object(m)) = serde_json::from_slice::<Value>(body) {
                    if m.get("paused").and_then(Value::as_bool) == Some(false) {
                        action = "resume";
                    }
                }
            }
            let res = self
                .hooks
                .on_control(action)
                .await
                .map_err(|e| HttpErr::new(500, e))?;
            let _ = write_json(sock, 200, &merge_ok(res)).await;
            return Ok(());
        }
        if path == "/v1/cron" {
            if method == "GET" {
                let res = self
                    .hooks
                    .on_control("cron")
                    .await
                    .map_err(|e| HttpErr::new(500, e))?;
                let _ = write_json(sock, 200, &merge_ok(res)).await;
                return Ok(());
            }
            if method == "POST" {
                let obj = Self::parse_json(body)?;
                let when = obj.get("when").and_then(Value::as_str).unwrap_or("");
                let text = obj.get("text").and_then(Value::as_str).unwrap_or("");
                if when.is_empty() || text.is_empty() {
                    return Err(HttpErr::new(400, "missing when or text"));
                }
                let payload = json!({ "when": when, "text": text }).to_string();
                let res = self
                    .hooks
                    .on_control(&format!("cron_create:{payload}"))
                    .await
                    .map_err(|e| HttpErr::new(400, e))?;
                let _ = write_json(sock, 200, &merge_ok(res)).await;
                return Ok(());
            }
            return Err(HttpErr::new(405, "method not allowed"));
        }
        if matches!(path, "/v1/cron/pause" | "/v1/cron/resume" | "/v1/cron/delete") && method == "POST"
        {
            let obj = Self::parse_json(body)?;
            let id = obj
                .get("id")
                .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
                .ok_or_else(|| HttpErr::new(400, "missing id"))?;
            let verb = path.rsplit('/').next().unwrap_or("");
            let res = self
                .hooks
                .on_control(&format!("cron_{verb}:{id}"))
                .await
                .map_err(|e| HttpErr::new(400, e))?;
            let _ = write_json(sock, 200, &merge_ok(res)).await;
            return Ok(());
        }
        if path == "/v1/subagents" && method == "GET" {
            let status = query.get("status").map(String::as_str).unwrap_or("all");
            if !matches!(status, "all" | "running" | "finished") {
                return Err(HttpErr::new(400, "status is all, running or finished"));
            }
            let res = self
                .hooks
                .on_control(&format!("subagents:{status}"))
                .await
                .map_err(|e| HttpErr::new(500, e))?;
            let _ = write_json(sock, 200, &merge_ok(res)).await;
            return Ok(());
        }
        if let Some(rest) = path.strip_prefix("/v1/subagents/") {
            let parts: Vec<&str> = rest.split('/').collect();
            let id: i64 = parts[0]
                .parse()
                .map_err(|_| HttpErr::new(400, "bad id"))?;
            let action = if parts.len() == 1 && method == "GET" {
                format!("subagent:{id}")
            } else if parts.len() == 2 && method == "POST" && matches!(parts[1], "cancel" | "retry") {
                format!("subagent_{}:{id}", parts[1])
            } else {
                return Err(HttpErr::new(404, "not found"));
            };
            let res = self
                .hooks
                .on_control(&action)
                .await
                .map_err(|e| HttpErr::new(404, e))?;
            if res.get("ok").and_then(Value::as_bool) == Some(false) {
                let code = if res
                    .get("error")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .contains("no such")
                {
                    404
                } else {
                    409
                };
                let _ = write_json(sock, code, &res).await;
                return Ok(());
            }
            let _ = write_json(sock, 200, &merge_ok(res)).await;
            return Ok(());
        }
        Err(HttpErr::new(404, "not found"))
    }

    async fn handle_message(
        self: &Arc<Self>,
        sock: &mut TcpStream,
        obj: &Map<String, Value>,
    ) -> Result<(), HttpErr> {
        let text = obj
            .get("text")
            .and_then(Value::as_str)
            .unwrap_or("");
        if text.chars().count() > MAX_TEXT {
            return Err(HttpErr::new(400, "text must be a string under 100k chars"));
        }
        let trimmed = text.trim();
        let mut saved_atts = Vec::new();
        if let Some(atts) = obj.get("attachments") {
            let arr = atts
                .as_array()
                .ok_or_else(|| HttpErr::new(400, "attachments must be a list"))?;
            let stamp = (self.clock.now_unix() * 1000.0) as i64;
            for (i, a) in arr.iter().enumerate() {
                let aobj = a
                    .as_object()
                    .ok_or_else(|| HttpErr::new(400, "bad attachment"))?;
                let b64 = aobj.get("b64").and_then(Value::as_str).unwrap_or("");
                let raw = base64::decode(b64).map_err(|_| HttpErr::new(400, "bad base64"))?;
                if raw.len() > MAX_ATTACHMENT {
                    return Err(HttpErr::new(413, "attachment over 50MB"));
                }
                let name = safe_name(aobj.get("name").and_then(Value::as_str).unwrap_or("file"));
                let mime = aobj.get("mime").and_then(Value::as_str).unwrap_or("");
                let dest = self.in_dir.join(format!("{stamp}-{i}-{name}"));
                let _ = fs::create_dir_all(&self.in_dir);
                let _ = fs::write(&dest, &raw);
                saved_atts.push(json!({ "name": name, "mime": mime }));
            }
        }
        if trimmed.is_empty() && saved_atts.is_empty() {
            return Err(HttpErr::new(400, "empty message"));
        }
        let cid = obj
            .get("client_id")
            .and_then(Value::as_str)
            .map(|s| s.chars().take(80).collect::<String>());
        if let Some(ref c) = cid {
            if let Some(prior) = self.dedupe_get(c) {
                let _ = write_json(
                    sock,
                    202,
                    &json!({ "ok": true, "msg_id": prior, "deduped": true }),
                )
                .await;
                return Ok(());
            }
        }
        // Installer readiness probe: answered locally without reaching the model.
        if obj.get("check").and_then(Value::as_bool).unwrap_or(false) {
            self.emit_event(
                "reply",
                json!({ "text": "Install check answered by the app API. The model was not asked and nothing was added to the conversation." }),
            );
            let (rows, _) = self.store.app_history_page(None, 1).unwrap_or_default();
            let hid = rows.last().map(|r| r.id);
            if let (Some(ref c), Some(id)) = (&cid, hid) {
                self.dedupe_put(c, id);
            }
            let _ = write_json(
                sock,
                202,
                &json!({ "ok": true, "msg_id": hid, "answer_id": hid, "check": true }),
            )
            .await;
            return Ok(());
        }
        let extra = if saved_atts.is_empty() {
            None
        } else {
            Some(json!({ "attachments": saved_atts }).to_string())
        };
        let hid = self
            .store
            .app_history_add_user(trimmed, extra.as_deref(), self.clock.now_unix())
            .ok();
        if let (Some(ref c), Some(id)) = (&cid, hid) {
            self.dedupe_put(c, id);
        }
        let preview: String = trimmed.chars().take(200).collect();
        self.emit_event("queued", json!({ "msg_id": hid, "text": preview }));
        let _ = write_json(sock, 202, &json!({ "ok": true, "msg_id": hid })).await;
        let hooks = Arc::clone(&self.hooks);
        let msg_text = trimmed.to_string();
        tokio::spawn(async move {
            hooks.on_message(msg_text, hid).await;
        });
        Ok(())
    }

    async fn handle_secret(
        &self,
        sock: &mut TcpStream,
        method: &str,
        query: &HashMap<String, String>,
        body: &[u8],
    ) -> Result<(), HttpErr> {
        match method {
            "GET" => {
                // Metadata only — never returns secret values.
                let _ = write_json(sock, 200, &json!({ "secrets": secrets::listing() })).await;
                Ok(())
            }
            "POST" => {
                let obj = Self::parse_json(body)?;
                let name = obj.get("name").and_then(Value::as_str).unwrap_or("");
                let value = obj.get("value").and_then(Value::as_str).unwrap_or("");
                let hosts: Vec<String> = obj
                    .get("hosts")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
                    .unwrap_or_default();
                secrets::save(name, value, &hosts, None).map_err(|e| HttpErr::new(400, e.0))?;
                redact::register_secret(value);
                stick_core::redact::register_secret(value);
                self.hooks.on_secret_saved(name);
                let _ = write_json(sock, 200, &json!({ "ok": true })).await;
                Ok(())
            }
            "DELETE" => {
                let name = query.get("name").map(String::as_str).unwrap_or("");
                let ok = secrets::delete(name).map_err(|e| HttpErr::new(400, e.0))?;
                let _ = write_json(sock, 200, &json!({ "ok": ok })).await;
                Ok(())
            }
            _ => Err(HttpErr::new(405, "method not allowed")),
        }
    }

    async fn handle_goal(
        &self,
        sock: &mut TcpStream,
        method: &str,
        query: &HashMap<String, String>,
        body: &[u8],
    ) -> Result<(), HttpErr> {
        let res = match method {
            "GET" => self.hooks.on_goal("list", None),
            "POST" => {
                let obj = Value::Object(Self::parse_json(body)?);
                self.hooks.on_goal("add", Some(&obj))
            }
            "DELETE" => {
                let raw = query.get("id").cloned().or_else(|| {
                    Self::parse_json(body)
                        .ok()
                        .and_then(|m| m.get("id").and_then(|v| {
                            if v.is_boolean() {
                                None
                            } else {
                                v.as_i64().map(|n| n.to_string())
                            }
                        }))
                });
                let Some(s) = raw.filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())) else {
                    return Err(HttpErr::new(400, "bad id"));
                };
                let id: i64 = s.parse().map_err(|_| HttpErr::new(400, "bad id"))?;
                self.hooks.on_goal("stop", Some(&json!({ "id": id })))
            }
            _ => return Err(HttpErr::new(405, "method not allowed")),
        }
        .map_err(|e| HttpErr::new(400, e))?;
        if res.is_null() {
            return Err(HttpErr::new(404, "not found"));
        }
        let _ = write_json(sock, 200, &res).await;
        Ok(())
    }

    async fn handle_memory(
        &self,
        sock: &mut TcpStream,
        method: &str,
        path: &str,
        query: &HashMap<String, String>,
        body: &[u8],
    ) -> Result<(), HttpErr> {
        match (path, method) {
            ("/v1/memory", "GET") => {
                let limit: usize = query
                    .get("limit")
                    .map(String::as_str)
                    .unwrap_or("50")
                    .parse()
                    .map_err(|_| HttpErr::new(400, "bad limit"))?;
                let before = query
                    .get("before")
                    .filter(|s| !s.is_empty())
                    .map(|s| s.parse::<i64>().map_err(|_| HttpErr::new(400, "bad before")))
                    .transpose()?;
                let kind = query.get("kind").map(String::as_str).filter(|s| !s.is_empty());
                let q = query.get("q").map(String::as_str).filter(|s| !s.is_empty());
                let rows = self
                    .store
                    .memory_list_paged(kind, q, before, limit)
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                let list: Vec<Value> = rows
                    .into_iter()
                    .map(|m| {
                        json!({
                            "id": m.id,
                            "kind": m.kind,
                            "status": m.status,
                            "text": m.text,
                            "source": m.source,
                            "created": m.ts,
                            "last_used": m.last_used,
                            "pinned": m.pinned,
                            "standing": m.standing,
                        })
                    })
                    .collect();
                let _ = write_json(sock, 200, &json!({ "ok": true, "memories": list })).await;
                Ok(())
            }
            ("/v1/memory/edit", "POST") => {
                let obj = Self::parse_json(body)?;
                let id = obj
                    .get("id")
                    .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
                    .ok_or_else(|| HttpErr::new(400, "missing id"))?;
                let text = obj.get("text").and_then(Value::as_str);
                let kind = obj.get("kind").and_then(Value::as_str);
                let status = obj.get("status").and_then(Value::as_str);
                let updated = self
                    .store
                    .memory_edit_row(id, text, kind, status)
                    .map_err(|e| HttpErr::new(400, e.to_string()))?
                    .ok_or_else(|| HttpErr::new(404, "no such memory"))?;
                let _ = write_json(
                    sock,
                    200,
                    &json!({
                        "ok": true,
                        "id": updated.id,
                        "kind": updated.kind,
                        "status": updated.status,
                        "text": updated.text,
                        "pinned": updated.pinned,
                    }),
                )
                .await;
                Ok(())
            }
            ("/v1/memory/pin", "POST") => {
                let obj = Self::parse_json(body)?;
                let id = obj
                    .get("id")
                    .and_then(|v| if v.is_boolean() { None } else { v.as_i64() })
                    .ok_or_else(|| HttpErr::new(400, "missing id"))?;
                let pinned = obj
                    .get("pinned")
                    .and_then(Value::as_bool)
                    .unwrap_or(true);
                if !self
                    .store
                    .memory_pin(id, pinned)
                    .map_err(|e| HttpErr::new(500, e.to_string()))?
                {
                    return Err(HttpErr::new(404, "no such memory"));
                }
                let _ = write_json(sock, 200, &json!({ "ok": true, "id": id, "pinned": pinned })).await;
                Ok(())
            }
            ("/v1/memory", "DELETE") => {
                let raw = query
                    .get("id")
                    .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
                    .ok_or_else(|| HttpErr::new(400, "missing id"))?;
                let id: i64 = raw.parse().map_err(|_| HttpErr::new(400, "missing id"))?;
                if !self
                    .store
                    .memory_delete_row(id)
                    .map_err(|e| HttpErr::new(500, e.to_string()))?
                {
                    return Err(HttpErr::new(404, "no such memory"));
                }
                let _ = write_json(sock, 200, &json!({ "ok": true, "id": id })).await;
                Ok(())
            }
            ("/v1/memory/export", "GET") => {
                let md = self
                    .store
                    .memory_export_markdown()
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                let _ = write_json(sock, 200, &json!({ "ok": true, "markdown": md })).await;
                Ok(())
            }
            ("/v1/memory/import", "POST") => {
                let obj = Self::parse_json(body)?;
                let text = if let Some(b64) = obj.get("data_b64").and_then(Value::as_str) {
                    let bytes = base64::decode(b64)
                        .map_err(|_| HttpErr::new(400, "data_b64 is not base64"))?;
                    String::from_utf8_lossy(&bytes).into_owned()
                } else {
                    obj.get("text")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string()
                };
                if text.trim().is_empty() {
                    return Err(HttpErr::new(400, "send text or data_b64 (memory export markdown)"));
                }
                let staged = self
                    .store
                    .memory_import_markdown(&text, self.clock.now_unix())
                    .map_err(|e| HttpErr::new(500, e.to_string()))?;
                let _ = write_json(sock, 200, &json!({ "ok": true, "staged": staged })).await;
                Ok(())
            }
            _ => Err(HttpErr::new(404, "not found")),
        }
    }

    async fn stream_events(&self, sock: &mut TcpStream, since: i64) {
        let header = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n";
        if sock.write_all(header).await.is_err() {
            return;
        }
        let mut cursor = since;
        while !self.stopping.load(Ordering::SeqCst) {
            let rows = self.events_since(cursor, 500);
            if !rows.is_empty() {
                for ev in rows {
                    if let Some(seq) = ev.get("seq").and_then(Value::as_i64) {
                        cursor = seq;
                        let frame = format!("id: {seq}\ndata: {ev}\n\n");
                        if sock.write_all(frame.as_bytes()).await.is_err() {
                            return;
                        }
                    }
                }
                if sock.flush().await.is_err() {
                    return;
                }
                continue;
            }
            tokio::select! {
                _ = self.wake.notified() => {}
                _ = tokio::time::sleep(Duration::from_secs(KEEPALIVE_SECS)) => {
                    if sock.write_all(b": keepalive\n\n").await.is_err() || sock.flush().await.is_err() {
                        return;
                    }
                }
            }
        }
    }

    fn dedupe_get(&self, cid: &str) -> Option<i64> {
        let raw = self.store.kv_get("app_client_ids").ok().flatten()?;
        let val: Value = serde_json::from_str(&raw).ok()?;
        val.get(cid)?.get("msg_id")?.as_i64()
    }

    fn dedupe_put(&self, cid: &str, msg_id: i64) {
        let mut map = self
            .store
            .kv_get("app_client_ids")
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();
        map.insert(
            cid.to_string(),
            json!({ "msg_id": msg_id, "ts": self.clock.now_unix() }),
        );
        while map.len() > 500 {
            if let Some(k) = map.keys().next().cloned() {
                map.remove(&k);
            } else {
                break;
            }
        }
        let _ = self
            .store
            .kv_set("app_client_ids", &Value::Object(map).to_string());
    }

    fn files_listing(&self) -> Value {
        let mut files = Vec::new();
        let mut unreadable = Vec::new();
        match fs::read_dir(&self.out_dir) {
            Ok(rd) => {
                for entry in rd.flatten() {
                    let name = entry.file_name().to_string_lossy().into_owned();
                    if name.starts_with('.') {
                        continue;
                    }
                    let path = entry.path();
                    if let Ok(meta) = fs::metadata(&path) {
                        if meta.is_file() {
                            files.push(json!({
                                "name": name,
                                "size": meta.len(),
                                "kind": "delivered",
                                "url": format!("/v1/file/{name}"),
                            }));
                        }
                    } else {
                        unreadable.push(json!({ "where": "delivered", "path": name }));
                    }
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => {
                unreadable.push(json!({ "where": "delivered", "path": "out", "error": e.to_string() }));
            }
        }
        json!({
            "count": files.len(),
            "files": files,
            "split_sets": [],
            "complete": unreadable.is_empty(),
            "unreadable": unreadable,
        })
    }

    async fn serve_file(&self, sock: &mut TcpStream, name: &str) -> Result<(), HttpErr> {
        if name.is_empty()
            || name.starts_with('.')
            || name != safe_name(name)
            || Path::new(name)
                .components()
                .any(|c| !matches!(c, Component::Normal(_)))
        {
            return Err(HttpErr::new(404, "not found"));
        }
        let base = fs::canonicalize(&self.out_dir).unwrap_or_else(|_| self.out_dir.clone());
        let candidate = base.join(name);
        let real = match fs::canonicalize(&candidate) {
            Ok(p) if p.starts_with(&base) && p.is_file() => p,
            _ => {
                let Some(delivered) = self.find_delivered_file(name) else {
                    return Err(HttpErr::new(404, "not found"));
                };
                delivered
            }
        };
        let data = fs::read(&real).map_err(|_| HttpErr::new(404, "not found"))?;
        let extra = format!("Content-Disposition: attachment; filename=\"{name}\"\r\n");
        let _ = write_response(sock, 200, mime_for(name), &data, &extra).await;
        Ok(())
    }

    fn find_delivered_file(&self, name: &str) -> Option<PathBuf> {
        let base = fs::canonicalize(&self.out_dir).ok()?;
        for t in self.store.recent_tasks(300).unwrap_or_default() {
            if let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(&t.files) {
                for item in arr {
                    if let Some(p_str) = item.as_str() {
                        let p = Path::new(p_str);
                        let candidate = if p.is_absolute() {
                            p.to_path_buf()
                        } else {
                            base.join(format!("w{}", t.id)).join(p)
                        };
                        if let Ok(real) = fs::canonicalize(&candidate) {
                            if real.starts_with(&base)
                                && real.is_file()
                                && real.file_name().and_then(|n| n.to_str()) == Some(name)
                            {
                                return Some(real);
                            }
                        }
                    }
                }
            }
        }
        None
    }

    fn build_board(&self, limit: usize) -> Value {
        let now = self.clock.now_unix();
        let since = now - 24.0 * 3600.0;
        let mut running = Vec::new();
        let mut queued = Vec::new();
        let mut done = Vec::new();
        let mut stopped = Vec::new();
        for t in self.store.board_tasks(limit).unwrap_or_default() {
            let col = match t.status.as_str() {
                "running" => "running",
                "queued" | "waiting" | "stuck" | "parked" => "queued",
                "done" => "done",
                _ => "stopped",
            };
            if matches!(col, "done" | "stopped") {
                if let Some(fin) = t.finished {
                    if fin > 0.0 && fin < since {
                        continue;
                    }
                }
            }
            let item = json!({
                "id": t.id,
                "title": t.title,
                "status": t.status,
                "created": t.created,
                "finished": t.finished,
            });
            match col {
                "running" => running.push(item),
                "queued" => queued.push(item),
                "done" => done.push(item),
                _ => stopped.push(item),
            }
        }
        let todos = self.store.todos_open().unwrap_or_default();
        let projects = self.store.projects_summary().unwrap_or_default();
        let counts = json!({
            "running": running.len(),
            "queued": queued.len(),
            "done": done.len(),
            "stopped": stopped.len(),
        });
        let total = running.len() + queued.len() + done.len() + stopped.len();
        json!({
            "ok": true,
            "now": now,
            "hours": 24,
            "columns": {
                "running": running,
                "queued": queued,
                "done": done,
                "stopped": stopped,
            },
            "counts": counts,
            "total": total,
            "todos": todos,
            "projects": projects,
        })
    }
}

impl AppEventSink for AppApi {
    fn emit_event(&self, event_type: &str, payload: Value) -> i64 {
        if !EVENT_TYPES.contains(&event_type) {
            return 0;
        }
        let mut obj = match redact_deep(payload) {
            Value::Object(m) => m,
            _ => Map::new(),
        };
        if event_type == "reply" {
            let text_empty = obj
                .get("text")
                .and_then(Value::as_str)
                .map(|s| s.trim().is_empty())
                .unwrap_or(true);
            let has_file = ["files", "attachments", "file", "path", "name"]
                .iter()
                .any(|k| obj.get(*k).map(|v| !v.is_null()).unwrap_or(false));
            if text_empty && !has_file {
                return 0;
            }
        }
        let dd = self.data_dir.to_string_lossy().into_owned();
        let store_ref = Arc::clone(&self.store);
        if let Some(Value::String(txt)) = obj.get("text").cloned() {
            let scrubbed = visible::scrub_ids(
                &txt,
                Some(&dd),
                Some(move |n: u64| store_ref.task_get(n as i64).ok().flatten().is_some()),
            );
            obj.insert("text".to_string(), Value::String(scrubbed));
        }
        let history_text = obj.get("text").and_then(Value::as_str).map(ToString::to_string);
        let mut extra = Map::new();
        for (k, v) in &obj {
            if k != "text" {
                extra.insert(k.clone(), v.clone());
            }
        }
        let extra_json = (!extra.is_empty()).then(|| Value::Object(extra).to_string());
        let payload_json = Value::Object(obj).to_string();
        let seq = self
            .store
            .app_outbox_append(
                event_type,
                &payload_json,
                self.clock.now_unix(),
                HISTORY_TYPES.contains(&event_type),
                history_text.as_deref(),
                extra_json.as_deref(),
            )
            .unwrap_or(0);
        if seq > 0 {
            self.wake.notify_waiters();
        }
        seq
    }

    fn record_user_msg(&self, text: &str, ts: f64) -> Option<i64> {
        self.store.app_history_add_user(text, None, ts).ok()
    }
}

fn merge_ok(mut v: Value) -> Value {
    if let Value::Object(ref mut m) = v {
        m.entry("ok".to_string()).or_insert_with(|| json!(true));
        return v;
    }
    json!({ "ok": true })
}

fn day_bounds_unix(day: &str, tz_name: &str) -> Result<(f64, f64), HttpErr> {
    let parts: Vec<&str> = day.split('-').collect();
    if parts.len() != 3 {
        return Err(HttpErr::new(400, "bad day, use YYYY-MM-DD"));
    }
    let y: i64 = parts[0]
        .parse()
        .map_err(|_| HttpErr::new(400, "bad day, use YYYY-MM-DD"))?;
    let m: u32 = parts[1]
        .parse()
        .map_err(|_| HttpErr::new(400, "bad day, use YYYY-MM-DD"))?;
    let d: u32 = parts[2]
        .parse()
        .map_err(|_| HttpErr::new(400, "bad day, use YYYY-MM-DD"))?;
    if !(1..=12).contains(&m) || !(1..=stick_core::dates::days_in_month(y, m)).contains(&d) {
        return Err(HttpErr::new(400, "bad day, use YYYY-MM-DD"));
    }
    let zone = tz::resolve_zone(tz_name).unwrap_or_else(|_| tz::Zone::utc());
    let lo = zone.to_unix(y, m, d, 0, 0, 0);
    let next_days = stick_core::dates::days_from_civil(y, m, d) + 1;
    let (ny, nm, nd) = stick_core::dates::civil_from_days(next_days);
    let hi = zone.to_unix(ny, nm, nd, 0, 0, 0);
    Ok((lo, hi))
}
