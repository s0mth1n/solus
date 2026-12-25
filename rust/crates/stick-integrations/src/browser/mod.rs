//! Pure safe Rust CDP browser client mirroring `backend/stick/browser.py`.
//! Connects over `ws://` (RFC 6455), enforces URL/SSRF gating through
//! `stick_web::egress::Egress` (including `Fetch.enable` request-stage checks),
//! isolates per-site profile directories, and caps context count by host RAM.

pub mod ax;
pub mod ops;

use crate::base64;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use stick_safety::crypto::{constant_time_eq, random_bytes, sha1};
use stick_web::egress::Egress;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::net::tcp::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::TcpStream;
use tokio::sync::{oneshot, Mutex};

pub const MAX_WS_FRAME_BYTES: usize = 16 * 1024 * 1024;
const WS_GUID: &str = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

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

/// Derive a cookie/profile isolation key for a URL host (minus leading `www.`).
pub fn site_key(url: &str) -> String {
    let host = stick_web::host_of(url);
    let trimmed = host.strip_prefix("www.").unwrap_or(&host).to_ascii_lowercase();
    if trimmed.is_empty() {
        return "default".to_string();
    }
    let parts: Vec<&str> = trimmed.split('.').collect();
    if parts.len() >= 3 {
        let last2 = format!("{}.{}", parts[parts.len() - 2], parts[parts.len() - 1]);
        if matches!(
            last2.as_str(),
            "co.uk" | "org.uk" | "ac.uk" | "co.in" | "org.in" | "com.au" | "co.jp" | "com.br"
        ) {
            return format!("{}.{last2}", parts[parts.len() - 3]);
        }
    }
    if parts.len() >= 2 {
        format!("{}.{}", parts[parts.len() - 2], parts[parts.len() - 1])
    } else {
        trimmed
    }
}

pub fn site_profile_dir(base_dir: &Path, url: &str) -> PathBuf {
    let safe: String = site_key(url)
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '.' || c == '-' { c } else { '_' })
        .collect();
    base_dir.join("browser_profiles").join(safe)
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
            .ok_or_else(|| "ws url missing host".to_string())?;
        let port = parsed.port().unwrap_or(80);
        let mut path = parsed.path().to_string();
        if path.is_empty() {
            path.push('/');
        }
        if let Some(q) = parsed.query() {
            path.push('?');
            path.push_str(q);
        }
        let mut stream = TcpStream::connect((host, port))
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
    writer: Arc<Mutex<OwnedWriteHalf>>,
    pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>>,
    handlers: Arc<Mutex<HashMap<String, Vec<EventHandler>>>>,
}

impl CdpClient {
    pub async fn connect(ws_url: &str) -> Result<Self, String> {
        let ws = WebSocket::connect(ws_url).await?;
        let (mut reader, writer) = ws.split();
        let writer = Arc::new(Mutex::new(writer));
        let pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let handlers: Arc<Mutex<HashMap<String, Vec<EventHandler>>>> =
            Arc::new(Mutex::new(HashMap::new()));

        let w_clone = Arc::clone(&writer);
        let p_clone = Arc::clone(&pending);
        let h_clone = Arc::clone(&handlers);
        tokio::spawn(async move {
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
                                    let _ = tx.send(Err(err.to_string()));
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
                        }
                    }
                    Ok(WsFrame::Ping(data)) => {
                        let pong = encode_frame(10, &data, true);
                        let mut g = w_clone.lock().await;
                        let _ = write_all_flush(&mut *g, &pong).await;
                    }
                    Ok(WsFrame::Close(_, _)) | Err(_) => {
                        let mut map = p_clone.lock().await;
                        for (_, tx) in map.drain() {
                            let _ = tx.send(Err("cdp connection closed".to_string()));
                        }
                        break;
                    }
                    _ => {}
                }
            }
        });

        Ok(Self {
            next_id: Arc::new(AtomicU64::new(1)),
            writer,
            pending,
            handlers,
        })
    }

    pub async fn on_event(&self, method: &str, cb: EventHandler) {
        self.handlers
            .lock()
            .await
            .entry(method.to_string())
            .or_default()
            .push(cb);
    }

    pub async fn call(&self, method: &str, params: Value) -> Result<Value, String> {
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
        rx.await.map_err(|_| "cdp reply channel dropped".to_string())?
    }
}

/// Guarded CDP browser session routing every navigation and sub-resource
/// request (`Fetch.enable`) through `stick_web::egress::Egress`.
pub struct Browser {
    cdp: CdpClient,
    egress: Egress,
    allowed_hosts: Vec<String>,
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
        };
        browser.install_fetch_gate().await?;
        let _ = browser.cdp.call("Page.enable", json!({})).await;
        let _ = browser.cdp.call("Runtime.enable", json!({})).await;
        Ok(browser)
    }

    async fn install_fetch_gate(&self) -> Result<(), String> {
        let cdp = self.cdp.clone();
        let egress = self.egress.clone();
        let allowed = self.allowed_hosts.clone();
        self.cdp
            .on_event(
                "Fetch.requestPaused",
                Arc::new(move |params| {
                    let cdp_c = cdp.clone();
                    let eg_c = egress.clone();
                    let allow_c = allowed.clone();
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
                        let allow = if lower.starts_with("http://") || lower.starts_with("https://")
                        {
                            eg_c.check_with(req_url, &allow_c).await.why.is_empty()
                        } else {
                            lower.starts_with("about:") || lower.starts_with("data:image/")
                        };
                        if allow {
                            let _ = cdp_c
                                .call("Fetch.continueRequest", json!({"requestId": req_id}))
                                .await;
                        } else {
                            let _ = cdp_c
                                .call(
                                    "Fetch.failRequest",
                                    json!({"requestId": req_id, "errorReason": "AccessDenied"}),
                                )
                                .await;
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
        let chk = self.egress.check_with(url, &self.allowed_hosts).await;
        if chk.why.is_empty() {
            Ok(())
        } else {
            Err(format!("blocked by domain policy: {}", chk.why))
        }
    }

    pub async fn eval_js(&self, expr: &str) -> Result<Value, String> {
        let res = self
            .cdp
            .call(
                "Runtime.evaluate",
                json!({"expression": expr, "returnByValue": true, "awaitPromise": true}),
            )
            .await?;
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

    pub async fn goto(&self, url: &str) -> Result<String, String> {
        self.check_url(url).await?;
        self.cdp
            .call("Page.navigate", json!({"url": url}))
            .await?;
        let final_url = self.current_url().await?;
        if !final_url.is_empty() && final_url != "about:blank" {
            self.check_url(&final_url).await?;
        }
        Ok(final_url)
    }

    pub async fn back(&self) -> Result<String, String> {
        let _ = self.eval_js("history.back()").await;
        let final_url = self.current_url().await?;
        if !final_url.is_empty() && final_url != "about:blank" {
            self.check_url(&final_url).await?;
        }
        Ok(final_url)
    }

    pub async fn text(&self) -> Result<String, String> {
        let v = self
            .eval_js("document.body ? document.body.innerText : ''")
            .await?;
        Ok(v.as_str().unwrap_or("").to_string())
    }

    pub async fn links(&self) -> Result<Vec<(String, String)>, String> {
        let v = self
            .eval_js(
                "Array.from(document.querySelectorAll('a[href]')).slice(0,50).map(a=>[a.innerText.trim(),a.href])",
            )
            .await?;
        let mut out = Vec::new();
        if let Some(arr) = v.as_array() {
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

    pub async fn click_label(&self, label: &str) -> Result<bool, String> {
        let js = ops::click_label_js(label);
        let v = self.eval_js(&js).await?;
        Ok(v.as_bool().unwrap_or(false))
    }
}
