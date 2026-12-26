//! Pure safe Rust CDP browser client mirroring `backend/stick/browser.py`.
//! Connects over `ws://` (RFC 6455), enforces URL/SSRF gating through
//! `stick_web::egress::Egress` (including `Fetch.enable` request-stage checks),
//! isolates per-site profile directories, and caps context count by host RAM.

pub mod ax;
pub mod ops;

use crate::base64;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::ffi::OsStr;
use std::net::IpAddr;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use stick_safety::crypto::{constant_time_eq, random_bytes, sha1};
use stick_safety::egress as safety_egress;
use stick_web::egress::Egress;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::net::tcp::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::TcpStream;
use tokio::process::{Child, Command};
use tokio::sync::{oneshot, Mutex};
use tokio::task::JoinHandle;

pub const MAX_WS_FRAME_BYTES: usize = 16 * 1024 * 1024;
pub const DEFAULT_ENDPOINT: &str = "http://127.0.0.1:9222";
pub const MAX_TEXT: usize = 12_000;
pub const START_WAIT_S: u64 = 45;
pub const USER_AGENT: &str = "Mozilla/5.0 (Linux; Android 14; SM-A346E) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Mobile Safari/537.36";
const WS_GUID: &str = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
const CHROMIUM_NAMES: &[&str] = &["chromium", "chromium-browser", "google-chrome"];

/// Budget concurrent browser contexts on a small VPS (230 MB idle + 180 MB/ctx
/// + 700 MB reserve, max 6; returns 0 on 512 MB boxes).
pub fn contexts_budget(total_ram_mb: u64, configured_cap: usize) -> usize {
    if total_ram_mb < 900 {
        return 0;
    }
    let usable = total_ram_mb.saturating_sub(700).saturating_sub(230);
    let fit = (usable / 180) as usize;
    fit.min(6).min(configured_cap.max(1))
}

pub fn mem_total_mb() -> u64 {
    if let Ok(text) = std::fs::read_to_string("/proc/meminfo") {
        for line in text.lines() {
            if line.starts_with("MemTotal") {
                if let Some(kb) = line.split_whitespace().nth(1).and_then(|s| s.parse::<u64>().ok())
                {
                    return kb / 1024;
                }
            }
        }
    }
    2048
}

pub fn find_chromium_in_path(path_var: &OsStr) -> Option<PathBuf> {
    for dir in std::env::split_paths(path_var) {
        if dir.as_os_str().is_empty() {
            continue;
        }
        for name in CHROMIUM_NAMES {
            let cand = dir.join(name);
            let Ok(meta) = std::fs::metadata(&cand) else {
                continue;
            };
            if !meta.is_file() {
                continue;
            }
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                if (meta.permissions().mode() & 0o111) == 0 {
                    continue;
                }
            }
            return Some(cand);
        }
    }
    None
}

pub fn find_chromium() -> Option<PathBuf> {
    find_chromium_in_path(&std::env::var_os("PATH").unwrap_or_default())
}

/// The public suffix list (MPL 2.0, shipped unmodified): which endings are
/// shared by unrelated owners.
const SUFFIX_LIST: &str = include_str!("../../data/public_suffix_list.dat");

/// The length in labels of the longest public suffix of `labels`, or 0 when no
/// rule matches. An exception rule beats every rule; a wildcard covers one
/// label under it.
fn public_suffix_len(labels: &[&str]) -> usize {
    static RULES: std::sync::OnceLock<std::collections::HashSet<&'static str>> = std::sync::OnceLock::new();
    let rules = RULES.get_or_init(|| {
        SUFFIX_LIST.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with("//")).collect()
    });
    let mut best = 0;
    for i in 0..labels.len() {
        let tail = labels[i..].join(".");
        if rules.contains(format!("!{tail}").as_str()) {
            return labels.len() - i - 1;
        }
        if rules.contains(tail.as_str()) {
            best = best.max(labels.len() - i);
        }
        if i > 0 && rules.contains(format!("*.{tail}").as_str()) {
            best = best.max(labels.len() - i + 1);
        }
    }
    best
}

/// The site a URL belongs to, and so which cookie jar it gets: the registrable
/// domain. A host the list cannot place keys on itself (less `www.`), which
/// splits jars rather than sharing one.
pub fn site_key(url: &str) -> String {
    let host = stick_web::host_of(url).trim_end_matches('.').to_ascii_lowercase();
    if host.is_empty() {
        return "default".to_string();
    }
    let labels: Vec<&str> = host.split('.').filter(|l| !l.is_empty()).collect();
    let numeric = labels.last().is_some_and(|l| l.chars().all(|c| c.is_ascii_digit()));
    if !numeric && !host.contains(':') {
        let suffix = public_suffix_len(&labels);
        if suffix > 0 && labels.len() > suffix {
            return labels[labels.len() - suffix - 1..].join(".");
        }
    }
    host.strip_prefix("www.").filter(|rest| rest.contains('.')).unwrap_or(&host).to_string()
}

pub fn site_profile_dir(base_dir: &Path, url: &str) -> PathBuf {
    let safe: String = site_key(url)
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '.' || c == '-' { c } else { '_' })
        .collect();
    base_dir.join("browser_profiles").join(safe)
}

/// Canonical `scheme://host[:non-default-port]` origin for http(s) URLs, else `""`.
pub fn origin_of(raw: &str) -> String {
    let Ok(u) = url::Url::parse(raw.trim()) else {
        return String::new();
    };
    if !matches!(u.scheme(), "http" | "https") {
        return String::new();
    }
    let Some(host) = u.host_str() else {
        return String::new();
    };
    if host.is_empty() {
        return String::new();
    }
    let port = match u.port() {
        Some(p) => format!(":{p}"),
        None => String::new(),
    };
    format!("{}://{}{}", u.scheme(), host.to_ascii_lowercase(), port)
}

fn percent_decode_path(path: &str) -> String {
    let bytes = path.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).unwrap_or("");
            if let Ok(b) = u8::from_str_radix(hex, 16) {
                out.push(b);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    let decoded = String::from_utf8_lossy(&out).into_owned();
    let mut segs: Vec<&str> = Vec::new();
    for seg in decoded.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                segs.pop();
            }
            other => segs.push(other),
        }
    }
    if segs.is_empty() {
        "/".to_string()
    } else if decoded.ends_with('/') {
        format!("/{}/", segs.join("/"))
    } else {
        format!("/{}", segs.join("/"))
    }
}

/// True for a one-time consent page (`/c/`, `/s/`, `/f/`, `/r/`) on the owner's
/// public origin, mirroring `backend/stick/browser.py::_is_consent_page`.
pub fn is_consent_page(raw_url: &str, base_url: &str) -> bool {
    let base = base_url.trim();
    if base.is_empty() {
        return false;
    }
    let (Ok(u), Ok(w)) = (url::Url::parse(raw_url.trim()), url::Url::parse(base)) else {
        return false;
    };
    let (Some(uh), Some(wh)) = (u.host_str(), w.host_str()) else {
        return false;
    };
    let u_host = uh.trim_end_matches('.').to_ascii_lowercase();
    let w_host = wh.trim_end_matches('.').to_ascii_lowercase();
    let u_port = u.port_or_known_default();
    let w_port = w.port_or_known_default();
    if u_host != w_host || u_port != w_port {
        return false;
    }
    let mut path = percent_decode_path(u.path());
    let root = percent_decode_path(w.path());
    let root_trim = root.trim_end_matches('/');
    if !root_trim.is_empty() {
        let prefix = format!("{root_trim}/");
        if !path.starts_with(&prefix) {
            return false;
        }
        path = path[root_trim.len()..].to_string();
    }
    while path.contains("//") {
        path = path.replace("//", "/");
    }
    path.starts_with("/c/")
        || path.starts_with("/s/")
        || path.starts_with("/f/")
        || path.starts_with("/r/")
}

/// Shared URL/SSRF guard used by navigation, back, tabs, and `Fetch.enable`.
pub async fn check_url_with(
    egress: &Egress,
    raw_url: &str,
    allowed_hosts: &[String],
) -> Result<(), String> {
    let trimmed = raw_url.trim();
    let parsed = url::Url::parse(trimmed)
        .map_err(|_| "only http(s) URLs are allowed".to_string())?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return Err("only http(s) URLs are allowed".to_string());
    }
    let raw_host = parsed
        .host_str()
        .ok_or_else(|| "only http(s) URLs are allowed".to_string())?;
    let host = raw_host
        .trim_matches(|c| c == '[' || c == ']')
        .trim_end_matches('.')
        .to_ascii_lowercase();
    if host.is_empty() {
        return Err("only http(s) URLs are allowed".to_string());
    }
    if host == "localhost"
        || host.ends_with(".localhost")
        || host.ends_with(".local")
        || host.ends_with(".internal")
    {
        return Err("local addresses are blocked".to_string());
    }
    if host.parse::<IpAddr>().is_ok() {
        let why = safety_egress::addr_verdict(&host, false);
        if !why.is_empty() {
            return Err(format!("local addresses are blocked: {why}"));
        }
    }
    let chk = egress.check_with(trimmed, allowed_hosts).await;
    if !chk.why.is_empty() {
        return Err(format!("blocked by domain policy: {}", chk.why));
    }
    for ip in &chk.answers {
        let why = safety_egress::addr_verdict(&ip.to_string(), chk.declared);
        if !why.is_empty() {
            return Err(format!("local addresses are blocked: {why}"));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------- CDP HTTP control

pub fn parse_loopback_endpoint(endpoint: &str) -> Result<(String, u16), String> {
    let cleaned = endpoint.trim().trim_end_matches('/');
    let parsed = url::Url::parse(cleaned).map_err(|e| format!("bad CDP endpoint: {e}"))?;
    if parsed.scheme() != "http" {
        return Err("CDP endpoint must use http:// on loopback".to_string());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "CDP endpoint missing host".to_string())?
        .trim_matches(|c| c == '[' || c == ']')
        .to_ascii_lowercase();
    if !matches!(host.as_str(), "127.0.0.1" | "localhost" | "::1") {
        return Err("CDP endpoint must be on loopback".to_string());
    }
    let port = parsed.port().unwrap_or(9222);
    Ok((cleaned.to_string(), port))
}

fn cdp_http_client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(5))
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|e| format!("cdp http client failed: {e}"))
}

pub async fn cdp_version(endpoint: &str) -> Result<Value, String> {
    let (base, _) = parse_loopback_endpoint(endpoint)?;
    let client = cdp_http_client()?;
    let resp = client
        .get(format!("{base}/json/version"))
        .send()
        .await
        .map_err(|e| format!("cannot reach Chromium on {base}: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("Chromium version returned HTTP {}", resp.status()));
    }
    resp.json::<Value>()
        .await
        .map_err(|e| format!("bad CDP version response: {e}"))
}

pub async fn cdp_list_pages(endpoint: &str) -> Result<Vec<Value>, String> {
    let (base, _) = parse_loopback_endpoint(endpoint)?;
    let client = cdp_http_client()?;
    let resp = client
        .get(format!("{base}/json/list"))
        .send()
        .await
        .map_err(|e| format!("cannot list tabs on {base}: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("CDP tab list returned HTTP {}", resp.status()));
    }
    let val = resp
        .json::<Value>()
        .await
        .map_err(|e| format!("bad CDP tab list: {e}"))?;
    let pages = val
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter(|t| t.get("type").and_then(Value::as_str) == Some("page"))
                .cloned()
                .collect()
        })
        .unwrap_or_default();
    Ok(pages)
}

pub async fn cdp_new_page(endpoint: &str) -> Result<Value, String> {
    let (base, _) = parse_loopback_endpoint(endpoint)?;
    let client = cdp_http_client()?;
    let url = format!("{base}/json/new?about:blank");
    let mut resp = client
        .put(&url)
        .send()
        .await
        .map_err(|e| format!("cannot open tab on {base}: {e}"))?;
    if resp.status().as_u16() >= 400 {
        resp = client
            .get(&url)
            .send()
            .await
            .map_err(|e| format!("cannot open tab on {base}: {e}"))?;
    }
    if !resp.status().is_success() {
        return Err(format!("CDP new tab returned HTTP {}", resp.status()));
    }
    resp.json::<Value>()
        .await
        .map_err(|e| format!("bad CDP new tab response: {e}"))
}

pub async fn cdp_close_page(endpoint: &str, target_id: &str) -> Result<(), String> {
    let (base, _) = parse_loopback_endpoint(endpoint)?;
    if target_id.is_empty()
        || target_id.contains('/')
        || target_id.contains('?')
        || target_id.contains('#')
        || target_id.contains("..")
    {
        return Err("bad tab target id".to_string());
    }
    let client = cdp_http_client()?;
    let resp = client
        .get(format!("{base}/json/close/{target_id}"))
        .send()
        .await
        .map_err(|e| format!("cannot close tab: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("CDP close tab returned HTTP {}", resp.status()));
    }
    Ok(())
}

pub struct LaunchedChromium {
    child: Child,
}

impl LaunchedChromium {
    pub fn try_exit_code(&mut self) -> Option<Option<i32>> {
        match self.child.try_wait() {
            Ok(Some(status)) => Some(status.code()),
            Ok(None) => None,
            Err(_) => Some(None),
        }
    }

    pub async fn stop(&mut self) {
        let _ = self.child.kill().await;
        let _ = tokio::time::timeout(Duration::from_secs(3), self.child.wait()).await;
    }
}

pub fn launch_chromium(exe: &Path, port: u16, profile_dir: Option<&Path>) -> Result<Child, String> {
    let mut cmd = Command::new(exe);
    // A browser visits strangers' pages: it gets none of the keys in this
    // process's environment.
    cmd.env_clear();
    for keep in ["PATH", "HOME", "LANG", "TMPDIR", "XDG_RUNTIME_DIR", "FONTCONFIG_PATH", "FONTCONFIG_FILE"] {
        if let Some(value) = std::env::var_os(keep) {
            cmd.env(keep, value);
        }
    }
    cmd.args([
        "--headless=new",
        "--no-sandbox",
        &format!("--remote-debugging-port={port}"),
        "--remote-debugging-address=127.0.0.1",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--no-first-run",
    ]);
    if let Some(dir) = profile_dir {
        let _ = std::fs::create_dir_all(dir);
        cmd.arg(format!("--user-data-dir={}", dir.display()));
    }
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    cmd.spawn()
        .map_err(|e| format!("could not start Chromium: {e}"))
}

pub fn launch_chromium_proc(
    exe: &Path,
    port: u16,
    profile_dir: Option<&Path>,
) -> Result<LaunchedChromium, String> {
    launch_chromium(exe, port, profile_dir).map(|child| LaunchedChromium { child })
}

// ---------------------------------------------------------------- RFC 6455 WebSocket

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WsFrame {
    Text(String),
    Binary(Vec<u8>),
    Ping(Vec<u8>),
    Pong(Vec<u8>),
    Close(u16, String),
}

pub fn compute_accept_key(client_key: &str) -> String {
    let mut input = Vec::with_capacity(client_key.len() + WS_GUID.len());
    input.extend_from_slice(client_key.as_bytes());
    input.extend_from_slice(WS_GUID.as_bytes());
    base64::encode(&sha1(&input))
}

/// Encode an RFC 6455 frame. Client frames MUST set `mask = true`.
pub fn encode_frame(opcode: u8, payload: &[u8], mask: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(payload.len() + 14);
    out.push(0x80 | (opcode & 0x0f));
    let mask_bit = if mask { 0x80 } else { 0 };
    if payload.len() < 126 {
        out.push(mask_bit | payload.len() as u8);
    } else if payload.len() <= u16::MAX as usize {
        out.push(mask_bit | 126);
        out.extend_from_slice(&(payload.len() as u16).to_be_bytes());
    } else {
        out.push(mask_bit | 127);
        out.extend_from_slice(&(payload.len() as u64).to_be_bytes());
    }
    if mask {
        let key_vec = random_bytes(4).unwrap_or_else(|_| vec![0x12, 0x34, 0x56, 0x78]);
        let key = [key_vec[0], key_vec[1], key_vec[2], key_vec[3]];
        out.extend_from_slice(&key);
        for (i, &b) in payload.iter().enumerate() {
            out.push(b ^ key[i % 4]);
        }
    } else {
        out.extend_from_slice(payload);
    }
    out
}

pub async fn read_frame<R: AsyncRead + Unpin>(reader: &mut R) -> Result<WsFrame, String> {
    let mut hdr = [0u8; 2];
    reader
        .read_exact(&mut hdr)
        .await
        .map_err(|e| format!("ws read header failed: {e}"))?;
    let opcode = hdr[0] & 0x0f;
    let masked = (hdr[1] & 0x80) != 0;
    let mut len = (hdr[1] & 0x7f) as usize;
    if len == 126 {
        let mut ext = [0u8; 2];
        reader
            .read_exact(&mut ext)
            .await
            .map_err(|e| format!("ws read len16 failed: {e}"))?;
        len = u16::from_be_bytes(ext) as usize;
    } else if len == 127 {
        let mut ext = [0u8; 8];
        reader
            .read_exact(&mut ext)
            .await
            .map_err(|e| format!("ws read len64 failed: {e}"))?;
        let raw = u64::from_be_bytes(ext);
        if raw > MAX_WS_FRAME_BYTES as u64 {
            return Err("ws frame exceeds maximum size".to_string());
        }
        len = raw as usize;
    }
    if len > MAX_WS_FRAME_BYTES {
        return Err("ws frame exceeds maximum size".to_string());
    }
    let mask_key = if masked {
        let mut mk = [0u8; 4];
        reader
            .read_exact(&mut mk)
            .await
            .map_err(|e| format!("ws read mask failed: {e}"))?;
        Some(mk)
    } else {
        None
    };
    let mut data = vec![0u8; len];
    if len > 0 {
        reader
            .read_exact(&mut data)
            .await
            .map_err(|e| format!("ws read payload failed: {e}"))?;
    }
    if let Some(mk) = mask_key {
        for (i, b) in data.iter_mut().enumerate() {
            *b ^= mk[i % 4];
        }
    }
    match opcode {
        1 => Ok(WsFrame::Text(String::from_utf8_lossy(&data).into_owned())),
        2 => Ok(WsFrame::Binary(data)),
        8 => {
            let code = if data.len() >= 2 {
                u16::from_be_bytes([data[0], data[1]])
            } else {
                1000
            };
            let reason = if data.len() > 2 {
                String::from_utf8_lossy(&data[2..]).into_owned()
            } else {
                String::new()
            };
            Ok(WsFrame::Close(code, reason))
        }
        9 => Ok(WsFrame::Ping(data)),
        10 => Ok(WsFrame::Pong(data)),
        other => Err(format!("unsupported ws opcode {other}")),
    }
}

pub struct WebSocket {
    reader: OwnedReadHalf,
    writer: OwnedWriteHalf,
}

impl WebSocket {
    /// Connect to a `ws://` endpoint only (refuses non-`ws://` schemes).
    pub async fn connect(ws_url: &str) -> Result<Self, String> {
        let parsed = url::Url::parse(ws_url).map_err(|e| format!("bad ws url: {e}"))?;
        if parsed.scheme() != "ws" {
            return Err(format!(
                "only ws:// CDP endpoints are supported (got {}://)",
                parsed.scheme()
            ));
        }
        let host = parsed
            .host_str()
            .ok_or_else(|| "ws url missing host".to_string())?
            .trim_matches(|c| c == '[' || c == ']')
            .to_string();
        let port = parsed.port().unwrap_or(80);
        let mut path = parsed.path().to_string();
        if path.is_empty() {
            path.push('/');
        }
        if let Some(q) = parsed.query() {
            path.push('?');
            path.push_str(q);
        }
        let connect_fut = async move {
            let mut stream = TcpStream::connect((host.as_str(), port))
                .await
                .map_err(|e| format!("ws connect failed: {e}"))?;
            let nonce = random_bytes(16).map_err(|e| format!("rng failed: {e}"))?;
            let key = base64::encode(&nonce);
            let expected_accept = compute_accept_key(&key);
            let req = format!(
                "GET {path} HTTP/1.1\r\n\
                 Host: {host}:{port}\r\n\
                 Upgrade: websocket\r\n\
                 Connection: Upgrade\r\n\
                 Sec-WebSocket-Key: {key}\r\n\
                 Sec-WebSocket-Version: 13\r\n\r\n"
            );
            stream
                .write_all(req.as_bytes())
                .await
                .map_err(|e| format!("ws handshake send failed: {e}"))?;

            let mut resp = Vec::new();
            let mut byte = [0u8; 1];
            while resp.len() < 16 * 1024 {
                let n = stream
                    .read(&mut byte)
                    .await
                    .map_err(|e| format!("ws handshake read failed: {e}"))?;
                if n == 0 {
                    return Err("ws server closed during handshake".to_string());
                }
                resp.push(byte[0]);
                if resp.ends_with(b"\r\n\r\n") {
                    break;
                }
            }
            let hdr_text = String::from_utf8_lossy(&resp);
            if !hdr_text.starts_with("HTTP/1.1 101") && !hdr_text.starts_with("HTTP/1.0 101") {
                return Err(format!(
                    "ws handshake rejected: {}",
                    hdr_text.lines().next().unwrap_or("")
                ));
            }
            let accept = hdr_text
                .lines()
                .filter_map(|ln| ln.split_once(':'))
                .find(|(k, _)| k.trim().eq_ignore_ascii_case("sec-websocket-accept"))
                .map(|(_, v)| v.trim().to_string())
                .unwrap_or_default();
            if !constant_time_eq(accept.as_bytes(), expected_accept.as_bytes()) {
                return Err("ws handshake Sec-WebSocket-Accept mismatch".to_string());
            }
            let (reader, writer) = stream.into_split();
            Ok(Self { reader, writer })
        };
        tokio::time::timeout(Duration::from_secs(10), connect_fut)
            .await
            .map_err(|_| "ws connect timed out".to_string())?
    }

    pub async fn send_text(&mut self, text: &str) -> Result<(), String> {
        let frame = encode_frame(1, text.as_bytes(), true);
        write_all_flush(&mut self.writer, &frame).await
    }

    pub async fn send_pong(&mut self, payload: &[u8]) -> Result<(), String> {
        let frame = encode_frame(10, payload, true);
        write_all_flush(&mut self.writer, &frame).await
    }

    pub async fn recv(&mut self) -> Result<WsFrame, String> {
        read_frame(&mut self.reader).await
    }

    pub fn split(self) -> (OwnedReadHalf, OwnedWriteHalf) {
        (self.reader, self.writer)
    }
}

async fn write_all_flush<W: AsyncWrite + Unpin>(w: &mut W, data: &[u8]) -> Result<(), String> {
    w.write_all(data)
        .await
        .map_err(|e| format!("ws write failed: {e}"))?;
    w.flush()
        .await
        .map_err(|e| format!("ws flush failed: {e}"))
}

// ---------------------------------------------------------------- CDP Session

type EventHandler = Arc<dyn Fn(Value) + Send + Sync>;

#[derive(Clone)]
pub struct CdpClient {
    next_id: Arc<AtomicU64>,
    closed: Arc<AtomicBool>,
    writer: Arc<Mutex<OwnedWriteHalf>>,
    pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>>,
    handlers: Arc<Mutex<HashMap<String, Vec<EventHandler>>>>,
    event_waiters: Arc<Mutex<Vec<(String, oneshot::Sender<Value>)>>>,
    pump_task: Arc<Mutex<Option<JoinHandle<()>>>>,
}

impl CdpClient {
    pub async fn connect(ws_url: &str) -> Result<Self, String> {
        let ws = WebSocket::connect(ws_url).await?;
        let (mut reader, writer) = ws.split();
        let writer = Arc::new(Mutex::new(writer));
        let closed = Arc::new(AtomicBool::new(false));
        let pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let handlers: Arc<Mutex<HashMap<String, Vec<EventHandler>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let event_waiters: Arc<Mutex<Vec<(String, oneshot::Sender<Value>)>>> =
            Arc::new(Mutex::new(Vec::new()));

        let w_clone = Arc::clone(&writer);
        let c_clone = Arc::clone(&closed);
        let p_clone = Arc::clone(&pending);
        let h_clone = Arc::clone(&handlers);
        let ew_clone = Arc::clone(&event_waiters);
        let handle = tokio::spawn(async move {
            loop {
                match read_frame(&mut reader).await {
                    Ok(WsFrame::Text(txt)) => {
                        let Ok(val) = serde_json::from_str::<Value>(&txt) else {
                            continue;
                        };
                        if let Some(id) = val.get("id").and_then(Value::as_u64) {
                            let tx = p_clone.lock().await.remove(&id);
                            if let Some(tx) = tx {
                                if let Some(err) = val.get("error") {
                                    let msg = err
                                        .get("message")
                                        .and_then(Value::as_str)
                                        .map(ToString::to_string)
                                        .unwrap_or_else(|| err.to_string());
                                    let _ = tx.send(Err(msg));
                                } else {
                                    let _ = tx.send(Ok(val
                                        .get("result")
                                        .cloned()
                                        .unwrap_or(Value::Null)));
                                }
                            }
                        } else if let Some(method) = val.get("method").and_then(Value::as_str) {
                            let params = val.get("params").cloned().unwrap_or(Value::Null);
                            let list = h_clone
                                .lock()
                                .await
                                .get(method)
                                .cloned()
                                .unwrap_or_default();
                            for cb in list {
                                cb(params.clone());
                            }
                            let matched: Vec<oneshot::Sender<Value>> = {
                                let mut waiters = ew_clone.lock().await;
                                let mut keep = Vec::new();
                                let mut hit = Vec::new();
                                for (m, tx) in waiters.drain(..) {
                                    if m == method {
                                        hit.push(tx);
                                    } else {
                                        keep.push((m, tx));
                                    }
                                }
                                *waiters = keep;
                                hit
                            };
                            for tx in matched {
                                let _ = tx.send(params.clone());
                            }
                        }
                    }
                    Ok(WsFrame::Ping(data)) => {
                        let pong = encode_frame(10, &data, true);
                        let mut g = w_clone.lock().await;
                        let _ = write_all_flush(&mut *g, &pong).await;
                    }
                    Ok(WsFrame::Close(_, _)) | Err(_) => {
                        c_clone.store(true, Ordering::SeqCst);
                        let mut map = p_clone.lock().await;
                        for (_, tx) in map.drain() {
                            let _ = tx.send(Err("cdp connection closed".to_string()));
                        }
                        ew_clone.lock().await.clear();
                        break;
                    }
                    _ => {}
                }
            }
        });

        Ok(Self {
            next_id: Arc::new(AtomicU64::new(1)),
            closed,
            writer,
            pending,
            handlers,
            event_waiters,
            pump_task: Arc::new(Mutex::new(Some(handle))),
        })
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    pub async fn on_event(&self, method: &str, cb: EventHandler) {
        self.handlers
            .lock()
            .await
            .entry(method.to_string())
            .or_default()
            .push(cb);
    }

    pub async fn expect_event(&self, method: &str) -> oneshot::Receiver<Value> {
        let (tx, rx) = oneshot::channel();
        self.event_waiters
            .lock()
            .await
            .push((method.to_string(), tx));
        rx
    }

    pub async fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        self.call_with_timeout(method, params, Duration::from_secs(20))
            .await
    }

    pub async fn call_with_timeout(
        &self,
        method: &str,
        params: Value,
        timeout: Duration,
    ) -> Result<Value, String> {
        if self.is_closed() {
            return Err("cdp connection closed".to_string());
        }
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        self.pending.lock().await.insert(id, tx);
        let msg = json!({
            "id": id,
            "method": method,
            "params": params,
        })
        .to_string();
        let frame = encode_frame(1, msg.as_bytes(), true);
        {
            let mut g = self.writer.lock().await;
            if let Err(e) = write_all_flush(&mut *g, &frame).await {
                self.pending.lock().await.remove(&id);
                return Err(e);
            }
        }
        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(res)) => res,
            Ok(Err(_)) => Err("cdp reply channel dropped".to_string()),
            Err(_) => {
                self.pending.lock().await.remove(&id);
                Err(format!("{method} timed out"))
            }
        }
    }

    pub async fn close(&self) {
        if !self.closed.swap(true, Ordering::SeqCst) {
            let frame = encode_frame(8, &[], true);
            let mut g = self.writer.lock().await;
            let _ = write_all_flush(&mut *g, &frame).await;
            let _ = g.shutdown().await;
        }
        if let Some(handle) = self.pump_task.lock().await.take() {
            handle.abort();
        }
        let mut map = self.pending.lock().await;
        for (_, tx) in map.drain() {
            let _ = tx.send(Err("cdp connection closed".to_string()));
        }
        self.event_waiters.lock().await.clear();
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ClickOutcome {
    Clicked,
    NotFound,
    Ambiguous(usize),
}

/// Guarded CDP browser session routing every navigation and sub-resource
/// request (`Fetch.enable`) through `stick_web::egress::Egress`.
pub struct Browser {
    cdp: CdpClient,
    egress: Egress,
    allowed_hosts: Vec<String>,
    dialogs: Arc<Mutex<Vec<String>>>,
}

impl Browser {
    pub async fn attach(
        ws_url: &str,
        egress: Egress,
        allowed_hosts: Vec<String>,
    ) -> Result<Self, String> {
        let cdp = CdpClient::connect(ws_url).await?;
        let browser = Self {
            cdp,
            egress,
            allowed_hosts,
            dialogs: Arc::new(Mutex::new(Vec::new())),
        };
        browser.install_fetch_gate().await?;
        browser.install_dialog_handler().await;
        let _ = browser.cdp.call("Page.enable", json!({})).await;
        let _ = browser.cdp.call("Runtime.enable", json!({})).await;
        Ok(browser)
    }

    pub fn cdp(&self) -> &CdpClient {
        &self.cdp
    }

    pub fn is_closed(&self) -> bool {
        self.cdp.is_closed()
    }

    pub async fn close(&self) {
        let _ = self
            .cdp
            .call_with_timeout("Page.close", json!({}), Duration::from_secs(2))
            .await;
        self.cdp.close().await;
    }

    pub async fn set_download_dir(&self, dir: &Path) -> Result<(), String> {
        std::fs::create_dir_all(dir).map_err(|e| format!("cannot create download dir: {e}"))?;
        self.cdp
            .call(
                "Page.setDownloadBehavior",
                json!({
                    "behavior": "allow",
                    "downloadPath": dir.to_string_lossy(),
                }),
            )
            .await
            .map(|_| ())
    }

    pub async fn drain_dialogs(&self) -> Vec<String> {
        let mut g = self.dialogs.lock().await;
        std::mem::take(&mut *g)
    }

    async fn install_dialog_handler(&self) {
        let cdp = self.cdp.clone();
        let dialogs = Arc::clone(&self.dialogs);
        self.cdp
            .on_event(
                "Page.javascriptDialogOpening",
                Arc::new(move |params| {
                    let cdp_c = cdp.clone();
                    let dlg_c = Arc::clone(&dialogs);
                    tokio::spawn(async move {
                        let msg: String = params
                            .get("message")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .chars()
                            .take(200)
                            .collect();
                        dlg_c.lock().await.push(msg);
                        let _ = cdp_c
                            .call("Page.handleJavaScriptDialog", json!({"accept": true}))
                            .await;
                    });
                }),
            )
            .await;
    }

    async fn install_fetch_gate(&self) -> Result<(), String> {
        let cdp = self.cdp.clone();
        let egress = self.egress.clone();
        let allowed = self.allowed_hosts.clone();
        let dialogs = Arc::clone(&self.dialogs);
        self.cdp
            .on_event(
                "Fetch.requestPaused",
                Arc::new(move |params| {
                    let cdp_c = cdp.clone();
                    let eg_c = egress.clone();
                    let allow_c = allowed.clone();
                    let dlg_c = Arc::clone(&dialogs);
                    tokio::spawn(async move {
                        let req_id = params
                            .get("requestId")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_string();
                        if req_id.is_empty() {
                            return;
                        }
                        let req_url = params
                            .get("request")
                            .and_then(|r| r.get("url"))
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        let lower = req_url.to_ascii_lowercase();
                        let verdict = if lower.starts_with("http://") || lower.starts_with("https://")
                        {
                            check_url_with(&eg_c, req_url, &allow_c).await
                        } else if lower.starts_with("about:") || lower.starts_with("data:image/") {
                            Ok(())
                        } else {
                            Err("only http(s) URLs are allowed".to_string())
                        };
                        match verdict {
                            Ok(()) => {
                                let _ = cdp_c
                                    .call("Fetch.continueRequest", json!({"requestId": req_id}))
                                    .await;
                            }
                            Err(why) => {
                                let short: String = req_url.chars().take(160).collect();
                                dlg_c
                                    .lock()
                                    .await
                                    .push(format!("download blocked: {short} ({why})"));
                                let _ = cdp_c
                                    .call(
                                        "Fetch.failRequest",
                                        json!({"requestId": req_id, "errorReason": "AccessDenied"}),
                                    )
                                    .await;
                            }
                        }
                    });
                }),
            )
            .await;
        self.cdp
            .call(
                "Fetch.enable",
                json!({"patterns": [{"urlPattern": "*", "requestStage": "Request"}]}),
            )
            .await?;
        Ok(())
    }

    pub async fn check_url(&self, url: &str) -> Result<(), String> {
        check_url_with(&self.egress, url, &self.allowed_hosts).await
    }

    pub async fn eval_js(&self, expr: &str) -> Result<Value, String> {
        self.eval_js_timeout(expr, Duration::from_secs(15)).await
    }

    pub async fn eval_js_timeout(&self, expr: &str, timeout: Duration) -> Result<Value, String> {
        let res = self
            .cdp
            .call_with_timeout(
                "Runtime.evaluate",
                json!({"expression": expr, "returnByValue": true, "awaitPromise": true}),
                timeout,
            )
            .await?;
        if res.get("exceptionDetails").is_some() {
            return Err("page script failed".to_string());
        }
        Ok(res
            .get("result")
            .and_then(|r| r.get("value"))
            .cloned()
            .unwrap_or(Value::Null))
    }

    pub async fn current_url(&self) -> Result<String, String> {
        let v = self.eval_js("location.href").await?;
        Ok(v.as_str().unwrap_or("").to_string())
    }

    pub async fn info(&self) -> Result<(String, String), String> {
        let url = self.current_url().await?;
        let title = self
            .eval_js("document.title")
            .await?
            .as_str()
            .unwrap_or("")
            .to_string();
        Ok((url, title))
    }

    pub async fn goto(&self, url: &str) -> Result<String, String> {
        let (final_url, _) = self.goto_inner(url, None).await?;
        Ok(final_url)
    }

    pub async fn goto_with_wait(&self, url: &str, wait: Duration) -> Result<(String, String), String> {
        self.goto_inner(url, Some(wait)).await
    }

    async fn goto_inner(
        &self,
        url: &str,
        wait: Option<Duration>,
    ) -> Result<(String, String), String> {
        self.check_url(url).await?;
        let _ = self
            .cdp
            .call("Network.setUserAgentOverride", json!({"userAgent": USER_AGENT}))
            .await;
        let load_rx = if wait.is_some() {
            Some(self.cdp.expect_event("Page.loadEventFired").await)
        } else {
            None
        };
        let res = self.cdp.call("Page.navigate", json!({"url": url})).await?;
        if let Some(err_text) = res.get("errorText").and_then(Value::as_str) {
            if !err_text.is_empty() {
                return Err(format!("navigation failed: {err_text}"));
            }
        }
        if let (Some(dur), Some(rx)) = (wait, load_rx) {
            let _ = tokio::time::timeout(dur, rx).await;
        }
        let final_url = self.current_url().await?;
        if !final_url.is_empty() && final_url != "about:blank" {
            if self.check_url(&final_url).await.is_err() {
                let _ = self
                    .cdp
                    .call("Page.navigate", json!({"url": "about:blank"}))
                    .await;
                return Err("redirected to a blocked address".to_string());
            }
        }
        let title = if wait.is_some() {
            self.eval_js("document.title")
                .await
                .ok()
                .and_then(|v| v.as_str().map(ToString::to_string))
                .unwrap_or_default()
        } else {
            String::new()
        };
        Ok((final_url, title))
    }

    pub async fn back(&self) -> Result<String, String> {
        Ok(self
            .back_entry(Duration::from_secs(0))
            .await?
            .map(|(u, _)| u)
            .unwrap_or_default())
    }

    pub async fn back_entry(&self, wait: Duration) -> Result<Option<(String, String)>, String> {
        let hist = self
            .cdp
            .call("Page.getNavigationHistory", json!({}))
            .await?;
        let idx = hist
            .get("currentIndex")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        let entries = hist
            .get("entries")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if idx <= 0 || (idx as usize) >= entries.len() {
            return Ok(None);
        }
        let prev = &entries[(idx - 1) as usize];
        let prev_url = prev.get("url").and_then(Value::as_str).unwrap_or("");
        self.check_url(prev_url).await?;
        let entry_id = prev.get("id").cloned().unwrap_or(Value::Null);
        let load_rx = if !wait.is_zero() {
            Some(self.cdp.expect_event("Page.loadEventFired").await)
        } else {
            None
        };
        self.cdp
            .call("Page.navigateToHistoryEntry", json!({"entryId": entry_id}))
            .await?;
        if let Some(rx) = load_rx {
            let _ = tokio::time::timeout(wait, rx).await;
        }
        let final_url = self.current_url().await?;
        if !final_url.is_empty() && final_url != "about:blank" {
            if self.check_url(&final_url).await.is_err() {
                let _ = self
                    .cdp
                    .call("Page.navigate", json!({"url": "about:blank"}))
                    .await;
                return Err("redirected to a blocked address".to_string());
            }
        }
        let title = self
            .eval_js("document.title")
            .await
            .ok()
            .and_then(|v| v.as_str().map(ToString::to_string))
            .unwrap_or_default();
        Ok(Some((final_url, title)))
    }

    pub async fn text(&self) -> Result<String, String> {
        let v = self.eval_js(ops::text_js()).await?;
        Ok(v.as_str().unwrap_or("").to_string())
    }

    pub async fn text_limited(&self, limit: usize) -> Result<String, String> {
        let raw = self.text().await?;
        let joined = raw
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty())
            .collect::<Vec<_>>()
            .join("\n");
        Ok(joined.chars().take(limit).collect())
    }

    pub async fn links(&self) -> Result<Vec<(String, String)>, String> {
        let v = self.eval_js(ops::links_js()).await?;
        let parsed: Value = if let Some(s) = v.as_str() {
            serde_json::from_str(s).unwrap_or(Value::Null)
        } else {
            v
        };
        let mut out = Vec::new();
        if let Some(arr) = parsed.as_array() {
            for item in arr {
                if let Some(pair) = item.as_array() {
                    if pair.len() >= 2 {
                        let t = pair[0].as_str().unwrap_or("").to_string();
                        let h = pair[1].as_str().unwrap_or("").to_string();
                        if !h.is_empty() {
                            out.push((t, h));
                        }
                    }
                }
            }
        }
        Ok(out)
    }

    pub async fn has_form(&self) -> bool {
        self.eval_js(ops::has_form_js())
            .await
            .ok()
            .and_then(|v| v.as_bool())
            .unwrap_or(false)
    }

    pub async fn click_label(&self, label: &str) -> Result<bool, String> {
        let js = ops::click_label_full_js(label);
        let v = self.eval_js(&js).await?;
        Ok(v.as_bool().unwrap_or(false))
    }

    pub async fn click(&self, selector: &str, text: &str) -> Result<ClickOutcome, String> {
        let find = if !selector.is_empty() {
            format!("document.querySelector({})", json!(selector))
        } else if !text.is_empty() {
            format!(
                "Array.from(document.querySelectorAll('a,button,input[type=submit],input[type=button],[role=button]')).find(x=>((x.innerText||x.value||'').toLowerCase()).includes({}))",
                json!(text.to_lowercase())
            )
        } else {
            return Err("give a selector or text to click".to_string());
        };
        let probe = format!(
            "(()=>{{let e=null;try{{e={find}}}catch(x){{}}if(!e)return null;e.scrollIntoView({{block:'center'}});const r=e.getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2,r.width>0&&r.height>0]}})()"
        );
        let box_val = self.eval_js(&probe).await?;
        if box_val.is_null() {
            if !text.is_empty() && selector.is_empty() {
                if self.click_label(text).await? {
                    return Ok(ClickOutcome::Clicked);
                }
                let any_val = self.eval_js(&ops::click_any_text_js(text)).await?;
                if let Some(s) = any_val.as_str() {
                    if s.starts_with("clicked:") {
                        return Ok(ClickOutcome::Clicked);
                    }
                    if let Some(rest) = s.strip_prefix("ambiguous:") {
                        let n = rest.parse::<usize>().unwrap_or(2);
                        return Ok(ClickOutcome::Ambiguous(n));
                    }
                }
            }
            return Ok(ClickOutcome::NotFound);
        }
        let Some(arr) = box_val.as_array() else {
            return Ok(ClickOutcome::Clicked);
        };
        let has_box = arr.get(2).and_then(Value::as_bool).unwrap_or(false);
        if has_box {
            let x = arr.first().and_then(Value::as_f64).unwrap_or(0.0);
            let y = arr.get(1).and_then(Value::as_f64).unwrap_or(0.0);
            self.cdp
                .call(
                    "Input.dispatchMouseEvent",
                    json!({"type": "mouseMoved", "x": x, "y": y}),
                )
                .await?;
            for typ in ["mousePressed", "mouseReleased"] {
                self.cdp
                    .call(
                        "Input.dispatchMouseEvent",
                        json!({"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1}),
                    )
                    .await?;
            }
            return Ok(ClickOutcome::Clicked);
        }
        let fallback = format!("(()=>{{const e={find};e.click();return true}})()");
        if self.eval_js(&fallback).await.is_err() {
            tokio::time::sleep(Duration::from_millis(300)).await;
        }
        Ok(ClickOutcome::Clicked)
    }

    pub async fn fill(
        &self,
        fields: &Value,
        submit: bool,
        expected_origin: Option<&str>,
    ) -> Result<Vec<Value>, String> {
        let js = ops::fill_fields_js(fields, submit, expected_origin);
        let raw = self.eval_js(&js).await?;
        let parsed: Value = if let Some(s) = raw.as_str() {
            serde_json::from_str(s).unwrap_or_else(|_| json!([]))
        } else {
            raw
        };
        tokio::time::sleep(Duration::from_millis(500)).await;
        Ok(parsed.as_array().cloned().unwrap_or_default())
    }

    pub async fn type_field(
        &self,
        selector: &str,
        value: &str,
        submit: bool,
        expected_origin: Option<&str>,
    ) -> Result<bool, String> {
        let res = self
            .fill(&json!([{"selector": selector, "value": value}]), submit, expected_origin)
            .await?;
        Ok(res
            .first()
            .and_then(|r| r.get("ok"))
            .and_then(Value::as_bool)
            .unwrap_or(false))
    }

    pub async fn vault_fill(
        &self,
        origin: &str,
        selector: &str,
        value: &str,
    ) -> Result<String, String> {
        let js = ops::vault_fill_js(origin, selector, value);
        let val = self.eval_js_timeout(&js, Duration::from_secs(10)).await?;
        Ok(val.as_str().unwrap_or("").to_string())
    }

    pub async fn wait_for(
        &self,
        selector: &str,
        text: &str,
        gone: bool,
        timeout_s: f64,
    ) -> Result<bool, String> {
        if selector.is_empty() && text.is_empty() {
            let secs = timeout_s.clamp(0.0, 10.0);
            tokio::time::sleep(Duration::from_secs_f64(secs)).await;
            return Ok(true);
        }
        let secs = timeout_s.clamp(0.5, 30.0);
        let deadline = Instant::now() + Duration::from_secs_f64(secs);
        let js = ops::wait_full_js(selector, text, gone);
        loop {
            if let Ok(v) = self.eval_js(&js).await {
                if v.as_bool().unwrap_or(false) {
                    tokio::time::sleep(Duration::from_millis(500)).await;
                    return Ok(true);
                }
            }
            if Instant::now() >= deadline {
                tokio::time::sleep(Duration::from_millis(500)).await;
                return Ok(false);
            }
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
    }

    pub async fn press(&self, key: &str) -> Result<(), String> {
        let spec: Option<(i64, &str)> = match key {
            "Enter" => Some((13, "\r")),
            "Tab" => Some((9, "")),
            "Escape" => Some((27, "")),
            "ArrowDown" => Some((40, "")),
            "ArrowUp" => Some((38, "")),
            "Backspace" => Some((8, "")),
            "ArrowLeft" => Some((37, "")),
            "ArrowRight" => Some((39, "")),
            " " => Some((32, " ")),
            _ => None,
        };
        if let Some((code, text)) = spec {
            self.cdp
                .call(
                    "Input.dispatchKeyEvent",
                    json!({
                        "type": "keyDown",
                        "key": key,
                        "code": key,
                        "windowsVirtualKeyCode": code,
                        "nativeVirtualKeyCode": code,
                        "text": text,
                    }),
                )
                .await?;
            self.cdp
                .call(
                    "Input.dispatchKeyEvent",
                    json!({
                        "type": "keyUp",
                        "key": key,
                        "code": key,
                        "windowsVirtualKeyCode": code,
                        "nativeVirtualKeyCode": code,
                    }),
                )
                .await?;
        } else {
            let _ = self.eval_js(&ops::press_js(key)).await?;
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
        Ok(())
    }

    pub async fn dismiss(&self) -> Result<Vec<String>, String> {
        let mut done = Vec::new();
        for attempt in 0..3 {
            let raw = self.eval_js(&ops::dismiss_full_js()).await?;
            let parsed: Value = if let Some(s) = raw.as_str() {
                serde_json::from_str(s).unwrap_or_else(|_| json!([]))
            } else {
                raw
            };
            if let Some(arr) = parsed.as_array() {
                done = arr
                    .iter()
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect();
            }
            if !done.is_empty() {
                break;
            }
            if attempt < 2 {
                tokio::time::sleep(Duration::from_millis(300)).await;
            }
        }
        if !done.is_empty() {
            tokio::time::sleep(Duration::from_millis(500)).await;
        }
        Ok(done)
    }

    pub async fn scroll(&self, direction: &str) -> Result<i64, String> {
        let v = self.eval_js(&ops::scroll_dir_js(direction)).await?;
        tokio::time::sleep(Duration::from_millis(500)).await;
        Ok(v.as_i64()
            .or_else(|| v.as_f64().map(|f| f as i64))
            .unwrap_or(0))
    }

    pub async fn state_rows(&self, limit: usize) -> Result<Vec<String>, String> {
        let raw = self.eval_js(&ops::state_list_js(limit)).await?;
        let parsed: Value = if let Some(s) = raw.as_str() {
            serde_json::from_str(s).unwrap_or_else(|_| json!([]))
        } else {
            raw
        };
        Ok(parsed
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(ToString::to_string))
                    .collect()
            })
            .unwrap_or_default())
    }

    pub async fn upload(
        &self,
        selector: &str,
        path: &str,
        upload_roots: &[PathBuf],
    ) -> Result<bool, String> {
        let real = allowed_upload_path(path, upload_roots)?;
        let doc = self
            .cdp
            .call("DOM.getDocument", json!({"depth": 0}))
            .await?;
        let root_id = doc
            .get("root")
            .and_then(|r| r.get("nodeId"))
            .and_then(Value::as_i64)
            .ok_or_else(|| "could not inspect page document".to_string())?;
        let sel = if selector.trim().is_empty() {
            "input[type=file]"
        } else {
            selector
        };
        let node = self
            .cdp
            .call(
                "DOM.querySelector",
                json!({"nodeId": root_id, "selector": sel}),
            )
            .await?;
        let node_id = node.get("nodeId").and_then(Value::as_i64).unwrap_or(0);
        if node_id == 0 {
            return Ok(false);
        }
        self.cdp
            .call(
                "DOM.setFileInputFiles",
                json!({"files": [real.to_string_lossy()], "nodeId": node_id}),
            )
            .await?;
        Ok(true)
    }

    pub async fn screenshot_png(&self, full: bool) -> Result<Vec<u8>, String> {
        let mut params = json!({"format": "png"});
        if full {
            params["captureBeyondViewport"] = json!(true);
        }
        let res = self
            .cdp
            .call_with_timeout("Page.captureScreenshot", params, Duration::from_secs(30))
            .await?;
        let b64 = res.get("data").and_then(Value::as_str).unwrap_or("");
        let data = base64::decode(b64).map_err(|e| format!("bad screenshot data: {e}"))?;
        if data.is_empty() {
            return Err("empty screenshot".to_string());
        }
        Ok(data)
    }
}

pub fn allowed_upload_path(path: &str, upload_roots: &[PathBuf]) -> Result<PathBuf, String> {
    let raw = Path::new(path.trim());
    if path.trim().is_empty() {
        return Err("that file is outside the folders Stick may upload from".to_string());
    }
    let real = std::fs::canonicalize(raw)
        .map_err(|_| "that file is outside the folders Stick may upload from".to_string())?;
    for root in upload_roots {
        let Ok(real_root) = std::fs::canonicalize(root) else {
            continue;
        };
        if real == real_root || real.starts_with(&real_root) {
            if real.is_file() {
                return Ok(real);
            }
            return Err("no such file to upload".to_string());
        }
    }
    Err("that file is outside the folders Stick may upload from".to_string())
}

#[cfg(test)]
mod site_key_tests {
    use super::site_key;

    #[test]
    fn unrelated_owners_never_share_a_jar() {
        for (url, key) in [
            ("https://accounts.google.com/x", "google.com"),
            ("https://www.bbc.co.uk/", "bbc.co.uk"),
            ("https://a.github.io/", "a.github.io"),
            ("https://b.github.io/", "b.github.io"),
            ("https://shop.example.co.ke/", "example.co.ke"),
            ("http://192.168.1.5/", "192.168.1.5"),
            ("http://10.0.1.5/", "10.0.1.5"),
            ("http://localhost:8080/", "localhost"),
        ] {
            assert_eq!(site_key(url), key, "{url}");
        }
    }
}
