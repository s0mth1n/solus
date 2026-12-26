//! WhatsApp Cloud API channel transport ported from `backend/stick/whatsapp.py`
//! and `backend/stick/waonboard.py`.
//!
//! Security:
//! - Every webhook `POST` is verified against `X-Hub-Signature-256` using
//!   HMAC-SHA256 over the raw body with the app secret. An empty secret never
//!   verifies.
//! - Unknown senders get nothing and are logged by number and timestamp only,
//!   never message text.
//! - Secrets are registered for literal redaction on load and never logged.
//! - Outbound free-form sends honour the Cloud API 24-hour customer service
//!   window: a closed window (locally known or Meta code `131047`) is refused
//!   without retrying, queueing, or marking the number dead.

#![deny(unsafe_code)]

pub mod deadmark;
pub mod dual;
pub mod messaging;
pub mod msgshape;
pub mod onboard;
mod webhook;

pub use dual::DualChannel;

use async_trait::async_trait;
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::Sha256;
use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_core::clock::{Clock, SystemClock};
use stick_core::env::EnvSource;
use stick_core::log::log_line;
use stick_core::redact::redact_literals;
use stick_core::types::{Attachment, AttachmentKind};
use stick_core::{
    Button, Channel, ChannelError, Config, DeliveryRow, InboundEvent, InboundKind, OutboundMessage,
    SendReceipt, Store,
};
use stick_safety::crypto::hex_encode;
use stick_safety::visible::strip_placeholders;
use stick_telegram::may_have_landed as tg_may_have_landed;
use stick_telegram::msgshape::outgoing_text;
use tokio::net::TcpListener;
use tokio::sync::{mpsc, Notify};
use tokio::task::JoinHandle;

type HmacSha256 = Hmac<Sha256>;

pub const DEFAULT_GRAPH: &str = "https://graph.facebook.com";
pub const DEFAULT_API_VERSION: &str = "v21.0";
pub const DEFAULT_HOST: &str = "127.0.0.1";
pub const DEFAULT_PORT: u16 = 8790;
pub const DEFAULT_PATH: &str = "/webhook";
pub const DEAD_KEY: &str = "wa_dead_target";
pub const OUTBOX_KEY: &str = "wa_outbox";
pub const LAST_INBOUND_KEY: &str = "wa_last_inbound";

const MB: u64 = 1024 * 1024;
pub const MEDIA_IMAGE_LIMIT: u64 = 5 * MB;
pub const MEDIA_AUDIO_LIMIT: u64 = 16 * MB;
pub const MEDIA_VIDEO_LIMIT: u64 = 16 * MB;
pub const MEDIA_DOCUMENT_LIMIT: u64 = 100 * MB;
pub const MEDIA_STICKER_LIMIT: u64 = 500 * 1024;

pub const WINDOW_SECS: f64 = 24.0 * 3600.0;
pub const ID_BASE: i64 = 2_000_000_000;
const CHAT_ID_HASH_BASE: i64 = 1_000_000_000_000_000;
pub const SEEN_MAX: usize = 1000;
pub const MAX_BODY: usize = 2 * 1024 * 1024;
pub const MAX_HEADER: usize = 16 * 1024;
pub const TEXT_LIMIT: usize = 4000;
pub const CAPTION_LIMIT: usize = 1024;
pub const BUTTON_MAX: usize = 3;
pub const BUTTON_TITLE: usize = 20;
pub const SEND_TRIES: usize = 3;
pub const SEND_BACKOFF_SECS: f64 = 1.0;

pub const OUTBOX_CAP: usize = 20;
pub const OUTBOX_LATE_SECS: f64 = 300.0;
pub const OUTBOX_STALE_SECS: f64 = 3600.0;
pub const OUTBOX_NOTICE_AGE_SECS: f64 = 24.0 * 3600.0;
pub const OUTBOX_BACKOFF_SECS: f64 = 30.0;
pub const OUTBOX_RETRY_MAX_SECS: f64 = 600.0;
pub const OUTBOX_ABANDON_SECS: f64 = 7.0 * 24.0 * 3600.0;

pub const FLOOD_FLOOR_SECS: f64 = 60.0;
pub const FLOOD_CAP_SECS: f64 = 900.0;
pub const FLOOD_SLACK_SECS: f64 = 2.0;

pub const UNCONFIRMED_WINDOW_SECS: f64 = 10.0 * 60.0;
pub const UNCONFIRMED_QUIET_SECS: f64 = 180.0;

pub const DUP_MARK: &str = "(sent again - this may be a repeat)";
pub const BARE_STICKER_ASK: &str = "What is in this sticker?";

pub const ENV_KEYS: &[(&str, &str)] = &[
    ("phone_number_id", "STICK_WA_PHONE_NUMBER_ID"),
    ("access_token", "STICK_WA_ACCESS_TOKEN"),
    ("app_secret", "STICK_WA_APP_SECRET"),
    ("verify_token", "STICK_WA_VERIFY_TOKEN"),
];
pub const REQUIRED: &[&str] = &["phone_number_id", "access_token", "app_secret"];

const DEAD_SIGNS: &[&str] = &[
    "131026",
    "undeliverable",
    "not a whatsapp user",
    "no whatsapp account",
    "not a valid whatsapp number",
    "invalid whatsapp number",
];

const WINDOW_SIGNS: &[&str] = &[
    "131047",
    "re-engagement",
    "reengagement",
    "24 hour",
    "24-hour",
    "window closed",
];

const FLOOD_SIGNS: &[&str] = &[
    "130429",
    "131056",
    "rate limit",
    "too many requests",
    "429",
];

const TRANSIENT_SIGNS: &[&str] = &[
    "130429",
    "131048",
    "131056",
    "rate limit",
    "too many",
    "429",
    "500",
    "502",
    "503",
    "504",
    "service unavailable",
    "temporarily",
    "try again",
    "timeout",
    "timed out",
    "connection",
    "without an ack",
];

pub fn file_limit_for(kind: &str) -> u64 {
    match kind {
        "image" => MEDIA_IMAGE_LIMIT,
        "audio" => MEDIA_AUDIO_LIMIT,
        "video" => MEDIA_VIDEO_LIMIT,
        "sticker" => MEDIA_STICKER_LIMIT,
        _ => MEDIA_DOCUMENT_LIMIT,
    }
}

/// Phone number as comparable ASCII digits (`"+91 90000 00001"` -> `"919000000001"`).
pub fn digits(number: &str) -> String {
    number.chars().filter(|c| c.is_ascii_digit()).collect()
}

pub fn normalize_allowed<I, S>(values: I) -> Vec<String>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut out = Vec::new();
    for v in values {
        let d = digits(v.as_ref());
        if !d.is_empty() && !out.contains(&d) {
            out.push(d);
        }
    }
    out
}

fn phone_to_chat_id_raw(number: &str) -> i64 {
    let d = digits(number);
    if !d.is_empty() && !d.starts_with('0') && d.len() <= 18 {
        if let Ok(n) = d.parse::<i64>() {
            if n > 0 {
                return n;
            }
        }
    }
    // Fallback for malformed or >18-digit numbers: deterministic positive FNV-1a.
    let mut h: u64 = 0xcbf29ce484222325;
    for b in d.bytes() {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x100000001b3);
    }
    CHAT_ID_HASH_BASE + (h % 1_000_000_000_000_000) as i64
}

fn hex_decode_32(s: &str) -> Option<[u8; 32]> {
    let bytes = s.as_bytes();
    if bytes.len() != 64 {
        return None;
    }
    let mut out = [0u8; 32];
    for i in 0..32 {
        let hi = match bytes[i * 2] {
            b'0'..=b'9' => bytes[i * 2] - b'0',
            b'a'..=b'f' => bytes[i * 2] - b'a' + 10,
            b'A'..=b'F' => bytes[i * 2] - b'A' + 10,
            _ => return None,
        };
        let lo = match bytes[i * 2 + 1] {
            b'0'..=b'9' => bytes[i * 2 + 1] - b'0',
            b'a'..=b'f' => bytes[i * 2 + 1] - b'a' + 10,
            b'A'..=b'F' => bytes[i * 2 + 1] - b'A' + 10,
            _ => return None,
        };
        out[i] = (hi << 4) | lo;
    }
    Some(out)
}

/// Verify Meta's `X-Hub-Signature-256` header over the raw request body.
/// An empty app secret never verifies.
pub fn signature_ok(body: &[u8], header: &str, app_secret: &str) -> bool {
    if app_secret.is_empty() || header.is_empty() {
        return false;
    }
    let trimmed = header.trim().to_ascii_lowercase();
    let Some(hex_sig) = trimmed.strip_prefix("sha256=") else {
        return false;
    };
    let Some(expected) = hex_decode_32(hex_sig) else {
        return false;
    };
    let Ok(mut mac) = HmacSha256::new_from_slice(app_secret.as_bytes()) else {
        return false;
    };
    mac.update(body);
    mac.verify_slice(&expected).is_ok()
}

/// Compute `sha256=<hex>` matching Meta's webhook signature header format.
pub fn sign_body(body: &[u8], app_secret: &str) -> String {
    let mut mac =
        HmacSha256::new_from_slice(app_secret.as_bytes()).expect("HMAC accepts any key length");
    mac.update(body);
    let tag = mac.finalize().into_bytes();
    format!("sha256={}", hex_encode(&tag))
}

/// Every `messages[]` object inside a webhook payload, in order.
pub fn messages_of(payload: &Value) -> Vec<Value> {
    let mut out = Vec::new();
    let Some(entries) = payload.get("entry").and_then(Value::as_array) else {
        return out;
    };
    for entry in entries {
        let Some(changes) = entry.get("changes").and_then(Value::as_array) else {
            continue;
        };
        for change in changes {
            let Some(messages) = change
                .get("value")
                .and_then(|v| v.get("messages"))
                .and_then(Value::as_array)
            else {
                continue;
            };
            for msg in messages {
                let has_id = msg
                    .get("id")
                    .and_then(Value::as_str)
                    .map(|s| !s.is_empty())
                    .unwrap_or(false);
                if msg.is_object() && has_id {
                    out.push(msg.clone());
                }
            }
        }
    }
    out
}

pub fn is_flood_error(error: &str) -> bool {
    let low = error.to_ascii_lowercase();
    FLOOD_SIGNS.iter().any(|s| low.contains(s))
}

pub fn is_window_error(error: &str) -> bool {
    let low = error.to_ascii_lowercase();
    WINDOW_SIGNS.iter().any(|s| low.contains(s))
}

/// Extract a stated wait duration in seconds (`"retry after 120"`, `"flood_wait: 60"`),
/// returning `0.0` when none is present.
pub fn stated_wait(error: &str) -> f64 {
    let low = error.to_ascii_lowercase();
    let bytes = low.as_bytes();
    for i in 0..bytes.len() {
        let after_kw = if low[i..].starts_with("retry") {
            i + 5
        } else if low[i..].starts_with("flood") {
            i + 5
        } else {
            continue;
        };
        let mut p = after_kw;
        while p < bytes.len() && matches!(bytes[p], b' ' | b'_' | b'-') {
            p += 1;
        }
        let after_verb = if low[p..].starts_with("after") {
            p + 5
        } else if low[p..].starts_with("wait") {
            p + 4
        } else if low[p..].starts_with("in") {
            p + 2
        } else {
            continue;
        };
        let mut q = after_verb;
        while q < bytes.len() && matches!(bytes[q], b' ' | b':') {
            q += 1;
        }
        let num_start = q;
        while q < bytes.len() && bytes[q].is_ascii_digit() {
            q += 1;
        }
        if q == num_start {
            continue;
        }
        if q < bytes.len() && bytes[q] == b'.' {
            let dot = q;
            q += 1;
            let frac_start = q;
            while q < bytes.len() && bytes[q].is_ascii_digit() {
                q += 1;
            }
            if q == frac_start {
                q = dot;
            }
        }
        if let Ok(val) = low[num_start..q].parse::<f64>() {
            return val;
        }
    }
    0.0
}

/// Classify a send error as `dead`, `window`, `flood`, `transient`, or `unknown`.
/// Only `dead` marks a number unreachable; `131047` (24-hour window closed) is `window`.
pub fn classify_send_error(error: &str) -> (&'static str, Option<f64>) {
    let low = error.to_ascii_lowercase();
    if DEAD_SIGNS.iter().any(|s| low.contains(s)) {
        return ("dead", None);
    }
    if WINDOW_SIGNS.iter().any(|s| low.contains(s)) {
        return ("window", None);
    }
    if FLOOD_SIGNS.iter().any(|s| low.contains(s)) {
        let wait = stated_wait(&low);
        return ("flood", if wait > 0.0 { Some(wait) } else { None });
    }
    if TRANSIENT_SIGNS.iter().any(|s| low.contains(s)) {
        return ("transient", None);
    }
    ("unknown", None)
}

pub fn may_have_landed(err: &ChannelError) -> bool {
    match err {
        // Meta explicitly returned an error object inside HTTP 200.
        ChannelError::Api { code: Some(200), .. } => false,
        other => tg_may_have_landed(other),
    }
}

fn graph_error_text(status: u16, body: &str) -> String {
    if let Ok(val) = serde_json::from_str::<Value>(body) {
        if let Some(err) = val.get("error").and_then(Value::as_object) {
            let msg = err
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or(body);
            let code = err.get("code").and_then(|c| match c {
                Value::Number(n) => Some(n.to_string()),
                Value::String(s) if !s.is_empty() => Some(s.clone()),
                _ => None,
            });
            let formatted = match code {
                Some(c) => format!("[{c}] {msg}"),
                None => msg.to_string(),
            };
            return redact_literals(&formatted.chars().take(160).collect::<String>());
        }
        return redact_literals(&val.to_string().chars().take(160).collect::<String>());
    }
    let _ = status;
    redact_literals(&body.chars().take(160).collect::<String>())
}

fn wamid_from_json(val: &Value) -> String {
    val.get("messages")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .and_then(|m| m.get("id"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}

fn mime_for_name(name: &str) -> &'static str {
    let ext = Path::new(name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "jpg" | "jpeg" => "image/jpeg",
        "png" => "image/png",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "ogg" | "opus" => "audio/ogg",
        "mp3" => "audio/mpeg",
        "m4a" => "audio/mp4",
        "mp4" => "video/mp4",
        "pdf" => "application/pdf",
        "txt" | "md" => "text/plain",
        "csv" => "text/csv",
        "json" => "application/json",
        "zip" => "application/zip",
        "docx" => "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx" => "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx" => "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        _ => "application/octet-stream",
    }
}

fn media_kind_for_name(name: &str) -> &'static str {
    let low = name.to_ascii_lowercase();
    if (low.starts_with("voice-") && low.ends_with(".ogg"))
        || low.ends_with(".ogg")
        || low.ends_with(".opus")
    {
        return "audio";
    }
    match Path::new(&low).extension().and_then(|e| e.to_str()).unwrap_or("") {
        "jpg" | "jpeg" | "png" | "webp" | "gif" => "image",
        "mp4" => "video",
        _ => "document",
    }
}

fn ext_from_mime(mime: &str, fallback: &str) -> &'static str {
    let base = mime.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
    match base.as_str() {
        "image/jpeg" => "jpg",
        "image/png" => "png",
        "image/webp" => "webp",
        "image/gif" => "gif",
        "audio/ogg" => "ogg",
        "audio/mpeg" => "mp3",
        "audio/mp4" => "m4a",
        _ => match fallback {
            "jpg" => "jpg",
            "ogg" => "ogg",
            "webp" => "webp",
            _ => "bin",
        },
    }
}

fn json_u64(v: Option<&Value>) -> u64 {
    match v {
        Some(Value::Number(n)) => n.as_u64().unwrap_or(0),
        Some(Value::String(s)) => s.trim().parse::<u64>().unwrap_or(0),
        _ => 0,
    }
}

fn register_secret_both(secret: &str) {
    stick_core::redact::register_secret(secret);
    stick_safety::redact::register_secret(secret);
}

#[derive(Debug, Clone, Default)]
pub struct Credentials {
    pub phone_number_id: String,
    pub access_token: String,
    pub app_secret: String,
    pub verify_token: String,
    pub allowed: Vec<String>,
}

impl Credentials {
    pub fn missing(&self) -> Vec<&'static str> {
        let mut out = Vec::new();
        if self.phone_number_id.is_empty() {
            out.push("phone_number_id");
        }
        if self.access_token.is_empty() {
            out.push("access_token");
        }
        if self.app_secret.is_empty() {
            out.push("app_secret");
        }
        out
    }

    pub fn ready(&self) -> bool {
        self.missing().is_empty()
    }

    /// Status string only (`"set"` or `"missing"`), never the secret value.
    pub fn field_state(&self, key: &str) -> &'static str {
        let v = match key {
            "phone_number_id" => &self.phone_number_id,
            "access_token" => &self.access_token,
            "app_secret" => &self.app_secret,
            "verify_token" => &self.verify_token,
            _ => return "missing",
        };
        if v.is_empty() { "missing" } else { "set" }
    }
}

/// Load WhatsApp credentials with env vars winning over `data/messaging.json`.
/// Never reads secrets from `config.yaml`.
pub fn load_credentials(cfg: &Config, env: &dyn EnvSource) -> Credentials {
    let saved = messaging::load_whatsapp_fields(&cfg.data_dir);
    let field = |key: &str, env_name: &str| -> String {
        if let Some(v) = env.get(env_name) {
            let t = v.trim();
            if !t.is_empty() {
                return t.to_string();
            }
        }
        if let Some(v) = cfg.env_overrides.get(env_name) {
            let t = v.trim();
            if !t.is_empty() {
                return t.to_string();
            }
        }
        saved
            .get(key)
            .map(|s| s.trim().to_string())
            .unwrap_or_default()
    };

    let mut raw_allowed = cfg.whatsapp_allowed.clone();
    if let Some(csv) = env.get("STICK_WA_ALLOWED_NUMBERS") {
        for part in csv.split(',') {
            let t = part.trim();
            if !t.is_empty() {
                raw_allowed.push(t.to_string());
            }
        }
    }
    if let Some(csv) = saved.get("allowed_numbers") {
        for part in csv.split(',') {
            let t = part.trim();
            if !t.is_empty() {
                raw_allowed.push(t.to_string());
            }
        }
    }

    let creds = Credentials {
        phone_number_id: field("phone_number_id", "STICK_WA_PHONE_NUMBER_ID"),
        access_token: field("access_token", "STICK_WA_ACCESS_TOKEN"),
        app_secret: field("app_secret", "STICK_WA_APP_SECRET"),
        verify_token: field("verify_token", "STICK_WA_VERIFY_TOKEN"),
        allowed: normalize_allowed(raw_allowed),
    };
    if !creds.access_token.is_empty() {
        register_secret_both(&creds.access_token);
    }
    if !creds.app_secret.is_empty() {
        register_secret_both(&creds.app_secret);
    }
    if !creds.verify_token.is_empty() {
        register_secret_both(&creds.verify_token);
    }
    creds
}

#[derive(Debug, Clone)]
pub struct UnconfirmedRecord {
    pub text: String,
    pub to: String,
    pub why: String,
    pub delivery_id: Option<i64>,
    pub ts: f64,
    pub told: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OutboxItem {
    pub kind: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub caption: String,
    #[serde(default)]
    pub to: String,
    #[serde(default)]
    pub attempts: u32,
    #[serde(default)]
    pub next_at: f64,
    #[serde(default)]
    pub queued_at: f64,
    #[serde(default)]
    pub id: Option<i64>,
    #[serde(default)]
    pub notice: bool,
}

struct WhatsAppState {
    seq: i64,
    seen: BTreeMap<String, i64>,
    id_to_wamid: HashMap<i64, String>,
    last_inbound: BTreeMap<String, f64>,
    last_to: String,
    id_to_phone: HashMap<i64, String>,
    outbox: Vec<OutboxItem>,
    unconfirmed: Vec<UnconfirmedRecord>,
    out_seq: i64,
    out_texts: BTreeMap<i64, String>,
    last_bad_sig_log: f64,
    last_webhook_note: f64,
    flushing: bool,
}

pub struct WhatsAppClient {
    creds: Credentials,
    graph_base: String,
    api_version: String,
    host: String,
    port: AtomicU16,
    path: String,
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    client: reqwest::Client,
    send_backoff_secs: f64,
    state: Mutex<WhatsAppState>,
    inbound_tx: mpsc::UnboundedSender<InboundEvent>,
    inbound_rx: tokio::sync::Mutex<mpsc::UnboundedReceiver<InboundEvent>>,
    stopping: AtomicBool,
    pub(crate) stop_notify: Arc<Notify>,
    server_handle: Mutex<Option<JoinHandle<()>>>,
}

impl WhatsAppClient {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        creds: Credentials,
        graph_base: impl Into<String>,
        api_version: impl Into<String>,
        host: impl Into<String>,
        port: u16,
        path: impl Into<String>,
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
    ) -> Result<Self, ChannelError> {
        if !creds.access_token.is_empty() {
            register_secret_both(&creds.access_token);
        }
        if !creds.app_secret.is_empty() {
            register_secret_both(&creds.app_secret);
        }
        if !creds.verify_token.is_empty() {
            register_secret_both(&creds.verify_token);
        }
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(15))
            // 30s matches Python: slow-but-working sends become unconfirmed
            // instead of risking duplicate delivery via aggressive retries.
            .timeout(Duration::from_secs(30))
            .build()
            .map_err(|e| ChannelError::Other(e.to_string()))?;

        let seq = store
            .kv_get("wa_seq")
            .ok()
            .flatten()
            .and_then(|s| s.trim().parse::<i64>().ok())
            .unwrap_or(0);
        let seen: BTreeMap<String, i64> = store
            .kv_get("wa_seen")
            .ok()
            .flatten()
            .and_then(|raw| serde_json::from_str::<BTreeMap<String, i64>>(&raw).ok())
            .unwrap_or_default();
        let id_to_wamid: HashMap<i64, String> =
            seen.iter().map(|(w, id)| (*id, w.clone())).collect();
        let last_inbound: BTreeMap<String, f64> = store
            .kv_get(LAST_INBOUND_KEY)
            .ok()
            .flatten()
            .and_then(|raw| serde_json::from_str::<BTreeMap<String, f64>>(&raw).ok())
            .unwrap_or_default();
        let outbox = load_outbox(store.as_ref());

        let mut id_to_phone = HashMap::new();
        for num in &creds.allowed {
            id_to_phone.insert(phone_to_chat_id_raw(num), num.clone());
        }
        let last_to = creds.allowed.first().cloned().unwrap_or_default();
        let (inbound_tx, inbound_rx) = mpsc::unbounded_channel();
        let path_s = path.into();
        let clean_path = if path_s.is_empty() {
            DEFAULT_PATH.to_string()
        } else {
            path_s
        };

        Ok(Self {
            creds,
            graph_base: graph_base.into().trim_end_matches('/').to_string(),
            api_version: api_version.into().trim_matches('/').to_string(),
            host: host.into(),
            port: AtomicU16::new(port),
            path: clean_path,
            store,
            clock,
            client,
            send_backoff_secs: SEND_BACKOFF_SECS,
            state: Mutex::new(WhatsAppState {
                seq,
                seen,
                id_to_wamid,
                last_inbound,
                last_to,
                id_to_phone,
                outbox,
                unconfirmed: Vec::new(),
                out_seq: 0,
                out_texts: BTreeMap::new(),
                last_bad_sig_log: 0.0,
                last_webhook_note: 0.0,
                flushing: false,
            }),
            inbound_tx,
            inbound_rx: tokio::sync::Mutex::new(inbound_rx),
            stopping: AtomicBool::new(false),
            stop_notify: Arc::new(Notify::new()),
            server_handle: Mutex::new(None),
        })
    }

    pub fn with_send_backoff(mut self, secs: f64) -> Self {
        self.send_backoff_secs = secs.max(0.0);
        self
    }

    pub fn from_config(
        cfg: &Config,
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        env: &dyn EnvSource,
    ) -> Option<Self> {
        let creds = load_credentials(cfg, env);
        if !creds.ready() {
            eprintln!(
                "[whatsapp] not started: missing {} (put them in the Messaging page or the env file; nothing else is affected)",
                creds.missing().join(", ")
            );
            return None;
        }
        if creds.allowed.is_empty() {
            eprintln!(
                "[whatsapp] not started: no allowed numbers (the allowlist is what makes a sender the owner)"
            );
            return None;
        }
        if creds.verify_token.is_empty() {
            eprintln!(
                "[whatsapp] no verify token set: Meta's GET handshake will be refused until one is"
            );
        }
        let graph = env
            .get("STICK_WA_GRAPH")
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| DEFAULT_GRAPH.to_string());
        let version = env
            .get("STICK_WA_API_VERSION")
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| DEFAULT_API_VERSION.to_string());
        let allowed_count = creds.allowed.len();
        match Self::new(
            creds,
            graph,
            version,
            cfg.whatsapp_host.clone(),
            cfg.whatsapp_port,
            cfg.whatsapp_path.clone(),
            store,
            clock,
        ) {
            Ok(wa) => {
                eprintln!("[whatsapp] ready: {allowed_count} number(s) allowed");
                Some(wa)
            }
            Err(e) => {
                eprintln!("[whatsapp] not started: {e}");
                None
            }
        }
    }

    pub fn from_config_system(
        cfg: &Config,
        store: Arc<dyn Store>,
        env: &dyn EnvSource,
    ) -> Option<Self> {
        Self::from_config(cfg, store, Arc::new(SystemClock), env)
    }

    pub fn creds(&self) -> &Credentials {
        &self.creds
    }

    pub fn host(&self) -> &str {
        &self.host
    }

    pub fn port(&self) -> u16 {
        self.port.load(Ordering::SeqCst)
    }

    pub fn path(&self) -> &str {
        &self.path
    }

    pub fn is_stopping(&self) -> bool {
        self.stopping.load(Ordering::SeqCst)
    }

    pub fn owns_chat_id(&self, chat_id: i64) -> bool {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .id_to_phone
            .contains_key(&chat_id)
    }

    pub fn has_message_id(&self, message_id: i64) -> bool {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .id_to_wamid
            .contains_key(&message_id)
    }

    pub fn set_recipient(&self, number: &str) {
        let d = digits(number);
        if d.is_empty() {
            return;
        }
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let cid = phone_to_chat_id_raw(&d);
        st.id_to_phone.insert(cid, d.clone());
        st.last_to = d;
    }

    fn resolve_recipient(&self, chat_id: i64) -> String {
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if chat_id != 0 {
            if let Some(num) = st.id_to_phone.get(&chat_id) {
                return num.clone();
            }
            if chat_id > 0 {
                let s = chat_id.to_string();
                if self.creds.allowed.contains(&s) {
                    return s;
                }
            }
        }
        st.last_to.clone()
    }

    pub fn last_inbound_ts(&self, number: &str) -> Option<f64> {
        let d = digits(number);
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .last_inbound
            .get(&d)
            .copied()
    }

    /// True only when an inbound message from `number` arrived within the last 24 hours.
    pub fn window_open(&self, number: &str) -> bool {
        let Some(ts) = self.last_inbound_ts(number) else {
            return false;
        };
        let elapsed = self.clock.now_unix() - ts;
        elapsed < WINDOW_SECS
    }

    /// True when we recorded an inbound message from `number` and 24 hours have passed.
    pub fn window_closed(&self, number: &str) -> bool {
        let Some(ts) = self.last_inbound_ts(number) else {
            return false;
        };
        self.clock.now_unix() - ts >= WINDOW_SECS
    }

    pub fn window_remaining_secs(&self, number: &str) -> Option<f64> {
        let ts = self.last_inbound_ts(number)?;
        let rem = WINDOW_SECS - (self.clock.now_unix() - ts);
        Some(rem.max(0.0))
    }

    fn record_inbound_ts(&self, number: &str) {
        let d = digits(number);
        if d.is_empty() {
            return;
        }
        let now = self.clock.now_unix();
        let serialized = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.last_inbound.insert(d.clone(), now);
            st.last_to = d.clone();
            let cid = phone_to_chat_id_raw(&d);
            st.id_to_phone.insert(cid, d);
            serde_json::to_string(&st.last_inbound).ok()
        };
        if let Some(json) = serialized {
            let _ = self.store.kv_set(LAST_INBOUND_KEY, &json);
        }
    }

    pub fn dead_target_info(&self, number: &str) -> Option<deadmark::DeadMark> {
        deadmark::info(self.store.as_ref(), DEAD_KEY, &digits(number))
    }

    pub fn target_dead(&self, number: &str) -> bool {
        deadmark::marked(self.store.as_ref(), DEAD_KEY, &digits(number))
    }

    pub fn undelivered(&self) -> usize {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .outbox
            .len()
    }

    pub fn unconfirmed(&self) -> Vec<UnconfirmedRecord> {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .unconfirmed
            .clone()
    }

    /// Map a Meta `wamid` to a stable integer above `ID_BASE` and report whether
    /// it was newly seen (deduping webhook redeliveries across restarts).
    pub fn message_id_for(&self, wamid: &str) -> (i64, bool) {
        let (id, fresh, persist) = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if wamid.is_empty() {
                st.seq = st.seq.max(ID_BASE) + 1;
                return (st.seq, true);
            }
            if let Some(&existing) = st.seen.get(wamid) {
                return (existing, false);
            }
            st.seq = st.seq.max(ID_BASE) + 1;
            let id = st.seq;
            st.seen.insert(wamid.to_string(), id);
            st.id_to_wamid.insert(id, wamid.to_string());
            while st.seen.len() > SEEN_MAX {
                if let Some(oldest_key) = st.seen.keys().next().cloned() {
                    if let Some(old_id) = st.seen.remove(&oldest_key) {
                        st.id_to_wamid.remove(&old_id);
                    }
                } else {
                    break;
                }
            }
            let seq_s = st.seq.to_string();
            let seen_json = serde_json::to_string(&st.seen).ok();
            (id, true, (seq_s, seen_json))
        };
        let _ = self.store.kv_set("wa_seq", &persist.0);
        if let Some(js) = persist.1 {
            let _ = self.store.kv_set("wa_seen", &js);
        }
        (id, fresh)
    }

    fn note_stranger(&self, number: &str) {
        // Log only number and timestamp, never message content.
        let who = if number.is_empty() { "unknown" } else { number };
        eprintln!("[whatsapp] stranger message from={who} (not on the allowlist: ignored)");
        let mut fields = Map::new();
        fields.insert("from".to_string(), json!(who));
        log_line(
            self.store.data_dir(),
            "whatsapp_stranger_ignored",
            self.clock.now_unix(),
            fields,
        );
    }

    fn note_unsupported(&self, kind: &str, number: &str) {
        let mut fields = Map::new();
        fields.insert(
            "kind".to_string(),
            json!(if kind.is_empty() { "unknown" } else { kind }),
        );
        fields.insert(
            "from".to_string(),
            json!(if number.is_empty() { "unknown" } else { number }),
        );
        log_line(
            self.store.data_dir(),
            "whatsapp_unsupported_ignored",
            self.clock.now_unix(),
            fields,
        );
    }

    pub(crate) fn note_bad_signature(&self, peer: &str) {
        let now = self.clock.now_unix();
        {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if st.last_bad_sig_log > 0.0 && now - st.last_bad_sig_log < 60.0 {
                return;
            }
            st.last_bad_sig_log = now;
        }
        eprintln!("[whatsapp] unsigned or badly signed POST from={peer} (refused)");
    }

    pub(crate) fn note_webhook(&self) {
        let now = self.clock.now_unix();
        {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if st.last_webhook_note > 0.0 && now - st.last_webhook_note < 20.0 {
                return;
            }
            st.last_webhook_note = now;
        }
        let _ = self.store.kv_set("wa_last_webhook", &format!("{now:.3}"));
    }

    /// Parse a verified webhook body into inbound events, resolving delivery
    /// receipts and dropping strangers, duplicates, and reactions.
    pub fn inbound(&self, payload: &Value) -> Vec<InboundEvent> {
        self.read_statuses(payload);
        let mut out = Vec::new();
        for msg in messages_of(payload) {
            let number = digits(msg.get("from").and_then(Value::as_str).unwrap_or(""));
            if !self.creds.allowed.contains(&number) {
                self.note_stranger(&number);
                continue;
            }
            if let Some(ev) = self.event_for(&msg, &number) {
                out.push(ev);
            }
        }
        out
    }

    fn read_statuses(&self, payload: &Value) {
        let Some(entries) = payload.get("entry").and_then(Value::as_array) else {
            return;
        };
        for entry in entries {
            let Some(changes) = entry.get("changes").and_then(Value::as_array) else {
                continue;
            };
            for change in changes {
                let Some(statuses) = change
                    .get("value")
                    .and_then(|v| v.get("statuses"))
                    .and_then(Value::as_array)
                else {
                    continue;
                };
                for st in statuses {
                    let status = st.get("status").and_then(Value::as_str).unwrap_or("");
                    if status == "delivered" || status == "read" {
                        let recip = digits(
                            st.get("recipient_id").and_then(Value::as_str).unwrap_or(""),
                        );
                        let wamid = st.get("id").and_then(Value::as_str).unwrap_or("");
                        self.resolve_one(&recip, wamid);
                    }
                }
            }
        }
    }

    /// Resolve an unconfirmed send only when exactly one candidate fits the
    /// recipient and window; ambiguity stays unconfirmed.
    fn resolve_one(&self, number: &str, wamid: &str) -> bool {
        let now = self.clock.now_unix();
        let resolved_did = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            let mut matching_indices = Vec::new();
            for (idx, u) in st.unconfirmed.iter().enumerate() {
                let recip_ok = u.to.is_empty() || number.is_empty() || u.to == number;
                let fresh_ok = now - u.ts <= UNCONFIRMED_WINDOW_SECS;
                if u.delivery_id.is_some() && recip_ok && fresh_ok {
                    matching_indices.push(idx);
                }
            }
            if matching_indices.len() != 1 {
                eprintln!(
                    "[whatsapp] receipt for {} left unconfirmed: {} candidate(s)",
                    if wamid.is_empty() { "?" } else { wamid },
                    matching_indices.len()
                );
                return false;
            }
            let rec = st.unconfirmed.remove(matching_indices[0]);
            eprintln!("[whatsapp] unconfirmed resolved as delivered: {:?}", rec.text);
            rec.delivery_id
        };
        if let Some(did) = resolved_did {
            let _ = self.store.delivery_sent(did, now);
        }
        true
    }

    fn event_for(&self, msg: &Value, number: &str) -> Option<InboundEvent> {
        let kind = msg.get("type").and_then(Value::as_str).unwrap_or("");
        let wamid = msg.get("id").and_then(Value::as_str).unwrap_or("");
        let (msg_id, fresh) = self.message_id_for(wamid);
        if !fresh {
            eprintln!("[whatsapp] duplicate delivery dropped");
            return None;
        }

        // Refresh the 24-hour customer service window on real inbound messages.
        self.record_inbound_ts(number);

        let chat_id = phone_to_chat_id_raw(number);
        let ts = msg
            .get("timestamp")
            .and_then(|v| match v {
                Value::String(s) => s.parse::<f64>().ok(),
                Value::Number(n) => n.as_f64(),
                _ => None,
            })
            .or_else(|| Some(self.clock.now_unix()));

        let base = |ev_kind: InboundKind, text: String, attachment: Option<Attachment>| InboundEvent {
            update_id: msg_id,
            kind: ev_kind,
            message_id: Some(msg_id),
            chat_id,
            chat_type: "private".to_string(),
            chat_title: String::new(),
            from_id: chat_id,
            from_name: number.to_string(),
            text,
            edited: false,
            thread_id: None,
            reply_to_mid: None,
            reply_to_bot: false,
            forwarded_from: None,
            forwarded_kind: None,
            mentioned: false,
            ts,
            attachment,
        };

        match kind {
            "text" => {
                let body = msg
                    .get("text")
                    .and_then(|t| t.get("body"))
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                Some(base(InboundKind::Message, body, None))
            }
            "image" | "sticker" => {
                let media = msg.get(kind).unwrap_or(&Value::Null);
                let id = media.get("id").and_then(Value::as_str).unwrap_or("");
                let mime = media
                    .get("mime_type")
                    .and_then(Value::as_str)
                    .unwrap_or(if kind == "sticker" { "image/webp" } else { "image/jpeg" })
                    .to_ascii_lowercase();
                let ext = ext_from_mime(&mime, if kind == "sticker" { "webp" } else { "jpg" });
                let caption = media
                    .get("caption")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                let text = if !caption.is_empty() {
                    caption
                } else if kind == "sticker" {
                    BARE_STICKER_ASK.to_string()
                } else {
                    String::new()
                };
                Some(base(
                    InboundKind::Message,
                    text,
                    Some(Attachment {
                        kind: AttachmentKind::Photo,
                        file_id: format!("wa:{id}"),
                        name: format!("{kind}.{ext}"),
                        mime,
                        size: 0,
                        duration_s: 0,
                        note: String::new(),
                        image: String::new(),
                    }),
                ))
            }
            "voice" | "audio" => {
                let media = msg.get(kind).unwrap_or(&Value::Null);
                let id = media.get("id").and_then(Value::as_str).unwrap_or("");
                let mime = media
                    .get("mime_type")
                    .and_then(Value::as_str)
                    .unwrap_or("audio/ogg")
                    .to_ascii_lowercase();
                let ext = ext_from_mime(&mime, "ogg");
                let duration_s = json_u64(media.get("duration"));
                Some(base(
                    InboundKind::Message,
                    String::new(),
                    Some(Attachment {
                        kind: AttachmentKind::Voice,
                        file_id: format!("wa:{id}"),
                        name: format!("voice.{ext}"),
                        mime,
                        size: 0,
                        duration_s,
                        note: String::new(),
                        image: String::new(),
                    }),
                ))
            }
            "document" => {
                let doc = msg.get("document").unwrap_or(&Value::Null);
                let id = doc.get("id").and_then(Value::as_str).unwrap_or("");
                let name = doc
                    .get("filename")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or("file")
                    .to_string();
                let mime = doc
                    .get("mime_type")
                    .and_then(Value::as_str)
                    .unwrap_or("application/octet-stream")
                    .to_ascii_lowercase();
                let caption = doc
                    .get("caption")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                Some(base(
                    InboundKind::Message,
                    caption,
                    Some(Attachment {
                        kind: AttachmentKind::Document,
                        file_id: format!("wa:{id}"),
                        name,
                        mime,
                        size: 0,
                        duration_s: 0,
                        note: String::new(),
                        image: String::new(),
                    }),
                ))
            }
            "button" => {
                let b = msg.get("button").unwrap_or(&Value::Null);
                let text = b
                    .get("text")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                let payload = b.get("payload").and_then(Value::as_str).unwrap_or("");
                if !payload.is_empty() {
                    Some(base(
                        InboundKind::Callback {
                            callback_id: format!("wa:{payload}"),
                            data: payload.to_string(),
                        },
                        text,
                        None,
                    ))
                } else {
                    Some(base(InboundKind::Message, text, None))
                }
            }
            "interactive" => {
                let inter = msg.get("interactive").unwrap_or(&Value::Null);
                let reply = inter
                    .get("button_reply")
                    .or_else(|| inter.get("list_reply"))
                    .unwrap_or(&Value::Null);
                let id = reply.get("id").and_then(Value::as_str).unwrap_or("");
                if id.is_empty() {
                    self.note_unsupported("interactive", number);
                    return None;
                }
                let title = reply
                    .get("title")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                Some(base(
                    InboundKind::Callback {
                        callback_id: format!("wa:{id}"),
                        data: id.to_string(),
                    },
                    title,
                    None,
                ))
            }
            "reaction" => None,
            other => {
                self.note_unsupported(other, number);
                None
            }
        }
    }

    pub(crate) fn enqueue_inbound(&self, events: Vec<InboundEvent>) {
        for ev in events {
            let _ = self.inbound_tx.send(ev);
        }
    }

    pub async fn poll_inbound(&self) -> Vec<InboundEvent> {
        let mut rx = self.inbound_rx.lock().await;
        if let Ok(first) = rx.try_recv() {
            let mut out = vec![first];
            while let Ok(more) = rx.try_recv() {
                out.push(more);
            }
            return out;
        }
        if self.is_stopping() {
            return Vec::new();
        }
        let first = tokio::select! {
            msg = rx.recv() => msg,
            _ = self.stop_notify.notified() => None,
        };
        let Some(ev) = first else {
            return Vec::new();
        };
        let mut out = vec![ev];
        while let Ok(more) = rx.try_recv() {
            out.push(more);
        }
        out
    }

    pub async fn start(self: &Arc<Self>) -> Result<(), String> {
        {
            let guard = self.server_handle.lock().unwrap_or_else(|e| e.into_inner());
            if guard.is_some() {
                return Ok(());
            }
        }
        self.stopping.store(false, Ordering::SeqCst);
        let addr = format!("{}:{}", self.host, self.port());
        let listener = TcpListener::bind(&addr)
            .await
            .map_err(|e| format!("{addr}: {e}"))?;
        if let Ok(local) = listener.local_addr() {
            self.port.store(local.port(), Ordering::SeqCst);
        }
        let handle = webhook::spawn_listener(Arc::clone(self), listener);
        *self.server_handle.lock().unwrap_or_else(|e| e.into_inner()) = Some(handle);
        self.flush_outbox(false).await;
        Ok(())
    }

    pub async fn start_guarded(self: &Arc<Self>) -> bool {
        match self.start().await {
            Ok(()) => {
                eprintln!(
                    "[whatsapp] webhook listening on http://{}:{}{}",
                    self.host,
                    self.port(),
                    self.path
                );
                true
            }
            Err(e) => {
                eprintln!(
                    "[whatsapp] webhook did not start on {}:{}: {e}",
                    self.host,
                    self.port()
                );
                false
            }
        }
    }

    pub fn stop(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        self.stop_notify.notify_waiters();
        if let Some(h) = self
            .server_handle
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take()
        {
            h.abort();
        }
    }

    pub fn close(&self) {
        self.stop();
    }

    fn base_url(&self) -> String {
        format!("{}/{}", self.graph_base, self.api_version)
    }

    fn check_window_for(&self, to: &str) -> Result<(), ChannelError> {
        if self.window_closed(to) {
            return Err(ChannelError::Api {
                code: Some(400),
                message: "[131047] 24-hour customer service window closed: free-form reply requires a new message from the owner or an approved template"
                    .to_string(),
            });
        }
        Ok(())
    }

    async fn post_graph(&self, payload: &Value) -> Result<Value, ChannelError> {
        let url = format!("{}/{}/messages", self.base_url(), self.creds.phone_number_id);
        let resp = self
            .client
            .post(&url)
            .bearer_auth(&self.creds.access_token)
            .json(payload)
            .send()
            .await
            .map_err(|e| ChannelError::Transport {
                never_left: e.is_connect() && !e.is_timeout(),
                message: redact_literals(&e.without_url().to_string()),
            })?;
        let status = resp.status().as_u16();
        let body_text = resp.text().await.map_err(|e| ChannelError::Transport {
            never_left: false,
            message: redact_literals(&e.without_url().to_string()),
        })?;
        if status >= 400 {
            return Err(ChannelError::Api {
                code: Some(status),
                message: format!("graph {status}: {}", graph_error_text(status, &body_text)),
            });
        }
        let body: Value = serde_json::from_str(&body_text).map_err(|_| ChannelError::Api {
            code: Some(status),
            message: format!("graph {status}: answer was not JSON"),
        })?;
        // A 200 carrying an error object is still a failure, never a delivery.
        if body.get("error").map(|e| !e.is_null()).unwrap_or(false) {
            return Err(ChannelError::Api {
                code: Some(200),
                message: format!("graph 200: {}", graph_error_text(200, &body_text)),
            });
        }
        Ok(body)
    }

    fn note_unconfirmed(&self, to: &str, text: &str, why: &str, did: Option<i64>) {
        let first: String = text
            .trim()
            .lines()
            .next()
            .unwrap_or("")
            .chars()
            .take(60)
            .collect();
        let now = self.clock.now_unix();
        let final_did = match did {
            Some(id) => Some(id),
            None => self.store.delivery_add("whatsapp", "text", &first, now).ok(),
        };
        if let Some(id) = final_did {
            let _ = self.store.delivery_attempt(id, why, "unconfirmed", None, now);
        }
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .unconfirmed
            .push(UnconfirmedRecord {
                text: first.clone(),
                to: digits(to),
                why: why.to_string(),
                delivery_id: final_did,
                ts: now,
                told: false,
            });
        eprintln!("[whatsapp] unconfirmed, not resent: {first:?} ({why})");
    }

    fn remember_out(&self, text: &str) -> i64 {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.out_seq += 1;
        let id = st.out_seq;
        st.out_texts.insert(id, text.to_string());
        while st.out_texts.len() > 200 {
            if let Some(k) = st.out_texts.keys().next().copied() {
                st.out_texts.remove(&k);
            } else {
                break;
            }
        }
        id
    }

    fn queue_item(&self, mut item: OutboxItem) {
        let now = self.clock.now_unix();
        if item.queued_at <= 0.0 {
            item.queued_at = now;
        }
        if item.id.is_none() {
            let summary_src = if !item.text.is_empty() {
                &item.text
            } else if !item.name.is_empty() {
                &item.name
            } else {
                Path::new(&item.path)
                    .file_name()
                    .and_then(|s| s.to_str())
                    .unwrap_or("(file)")
            };
            let summary: String = summary_src
                .trim()
                .lines()
                .next()
                .unwrap_or("(file)")
                .chars()
                .take(120)
                .collect();
            item.id = self.store.delivery_add("whatsapp", &item.kind, &summary, now).ok();
        }
        let serialized = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.outbox.push(item);
            if st.outbox.len() > OUTBOX_CAP {
                let drop_n = st.outbox.len() - OUTBOX_CAP;
                st.outbox.drain(0..drop_n);
                eprintln!("[whatsapp] outbox full: dropped {drop_n} oldest");
            }
            serde_json::to_string(&st.outbox).ok()
        };
        if let Some(js) = serialized {
            let _ = self.store.kv_set(OUTBOX_KEY, &js);
        }
    }

    fn save_outbox(&self) {
        let serialized = {
            let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            serde_json::to_string(&st.outbox).ok()
        };
        if let Some(js) = serialized {
            let _ = self.store.kv_set(OUTBOX_KEY, &js);
        }
    }

    async fn report_unconfirmed(&self, to: &str) {
        let now = self.clock.now_unix();
        let has_due = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .unconfirmed
            .iter()
            .any(|u| !u.told && now - u.ts >= UNCONFIRMED_QUIET_SECS);
        if !has_due {
            return;
        }
        let line = "I sent you something a few minutes ago and never got word that it arrived. If it didn't show up, tell me and I'll send it again.";
        if let Ok(r) = self.send_text_inner(to, line, None).await {
            if r.message_id.is_some() {
                let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                for u in &mut st.unconfirmed {
                    if !u.told && now - u.ts >= UNCONFIRMED_QUIET_SECS {
                        u.told = true;
                    }
                }
            }
        }
    }

    /// Retry a Graph POST with exponential backoff. Never retries timeouts,
    /// dead numbers (`131026`), or closed 24-hour windows (`131047`). Marks
    /// retries with `DUP_MARK` when a prior attempt may have landed.
    async fn post_with_retry<F>(
        &self,
        what: &str,
        to: &str,
        did: Option<i64>,
        build_payload: F,
    ) -> Result<Value, (ChannelError, bool)>
    where
        F: Fn(bool) -> Value,
    {
        let tries = if what == "send" && self.target_dead(to) {
            1
        } else {
            SEND_TRIES
        };
        let mut delay = self.send_backoff_secs;
        let mut dup_mark = false;
        let mut last_err = ChannelError::Other("send failed".to_string());

        for attempt in 1..=tries {
            let payload = build_payload(dup_mark);
            match self.post_graph(&payload).await {
                Ok(val) => {
                    if what == "send" && wamid_from_json(&val).is_empty() {
                        return Err((
                            ChannelError::Transport {
                                message: "the server answered without an ack".to_string(),
                                never_left: false,
                            },
                            true,
                        ));
                    }
                    return Ok(val);
                }
                Err(err) => {
                    let msg = err.to_string();
                    let is_timeout = msg.to_ascii_lowercase().contains("timeout")
                        || msg.to_ascii_lowercase().contains("timed out");
                    if is_timeout {
                        return Err((err, true));
                    }
                    let (kind, wait_s) = classify_send_error(&msg);
                    if kind == "dead" {
                        deadmark::mark(
                            self.store.as_ref(),
                            DEAD_KEY,
                            &digits(to),
                            &msg,
                            self.clock.now_unix(),
                        );
                        if let Some(id) = did {
                            let _ = self.store.delivery_attempt(
                                id,
                                &msg,
                                kind,
                                wait_s,
                                self.clock.now_unix(),
                            );
                        }
                        return Err((err, false));
                    }
                    if kind == "window" {
                        if let Some(id) = did {
                            let _ = self.store.delivery_attempt(
                                id,
                                &msg,
                                kind,
                                wait_s,
                                self.clock.now_unix(),
                            );
                        }
                        return Err((err, false));
                    }
                    if may_have_landed(&err) {
                        dup_mark = true;
                        if let Some(id) = did {
                            let note = format!("dup_risk attempt={attempt}: {msg}");
                            let _ = self.store.delivery_attempt(
                                id,
                                &note,
                                kind,
                                wait_s,
                                self.clock.now_unix(),
                            );
                        }
                    } else if let Some(id) = did {
                        let _ = self.store.delivery_attempt(
                            id,
                            &msg,
                            kind,
                            wait_s,
                            self.clock.now_unix(),
                        );
                    }
                    last_err = err;
                    if attempt == tries {
                        eprintln!(
                            "[whatsapp] {what} failed after {tries} tries: {}",
                            redact_literals(&last_err.to_string().chars().take(160).collect::<String>())
                        );
                        return Err((last_err, false));
                    }
                    if delay > 0.0 {
                        self.clock.sleep(Duration::from_secs_f64(delay)).await;
                        delay *= 2.0;
                    }
                }
            }
        }
        Err((last_err, false))
    }

    async fn send_text_inner(
        &self,
        to: &str,
        text: &str,
        existing_did: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        if to.is_empty() || text.is_empty() {
            return Ok(SendReceipt {
                message_id: None,
                ambiguous: false,
                chunks_sent: 0,
                queued_tail: false,
            });
        }
        if !text.chars().any(|c| c.is_alphanumeric() || c == '?') {
            return Ok(SendReceipt {
                message_id: None,
                ambiguous: false,
                chunks_sent: 0,
                queued_tail: false,
            });
        }
        let summary: String = text.lines().next().unwrap_or("").chars().take(120).collect();
        let did = existing_did.or_else(|| {
            self.store
                .delivery_add("whatsapp", "text", &summary, self.clock.now_unix())
                .ok()
        });
        if let Err(win_err) = self.check_window_for(to) {
            if let Some(id) = did {
                let _ = self.store.delivery_attempt(
                    id,
                    &win_err.to_string(),
                    "window",
                    None,
                    self.clock.now_unix(),
                );
            }
            return Err(win_err);
        }

        let chunks = msgshape::split_whatsapp(text, TEXT_LIMIT);
        let mut sent_count = 0usize;
        for chunk in &chunks {
            let res = self
                .post_with_retry("send", to, did, |dup| {
                    let body = if dup {
                        format!("{DUP_MARK}\n{chunk}")
                    } else {
                        chunk.clone()
                    };
                    json!({
                        "messaging_product": "whatsapp",
                        "recipient_type": "individual",
                        "to": to,
                        "type": "text",
                        "text": { "preview_url": false, "body": body },
                    })
                })
                .await;
            match res {
                Ok(_) => sent_count += 1,
                Err((err, true)) => {
                    self.note_unconfirmed(to, text, &err.to_string(), did);
                    return Ok(SendReceipt {
                        message_id: None,
                        ambiguous: true,
                        chunks_sent: sent_count,
                        queued_tail: false,
                    });
                }
                Err((err, false)) => {
                    let (kind, _) = classify_send_error(&err.to_string());
                    if kind != "dead" && kind != "window" && !text.trim().is_empty() && existing_did.is_none() {
                        let tail = chunks[sent_count..].join("\n");
                        self.queue_item(OutboxItem {
                            kind: "text".to_string(),
                            text: tail,
                            path: String::new(),
                            name: String::new(),
                            caption: String::new(),
                            to: digits(to),
                            attempts: 0,
                            next_at: 0.0,
                            queued_at: self.clock.now_unix(),
                            id: did,
                            notice: false,
                        });
                        if sent_count > 0 {
                            return Ok(SendReceipt {
                                message_id: None,
                                ambiguous: false,
                                chunks_sent: sent_count,
                                queued_tail: true,
                            });
                        }
                    }
                    return Err(err);
                }
            }
        }
        if let Some(id) = did {
            let _ = self.store.delivery_sent(id, self.clock.now_unix());
        }
        deadmark::clear(self.store.as_ref(), DEAD_KEY, &digits(to));
        let out_id = self.remember_out(text);
        Ok(SendReceipt {
            message_id: Some(out_id),
            ambiguous: false,
            chunks_sent: sent_count,
            queued_tail: false,
        })
    }

    async fn send_buttons_inner(
        &self,
        to: &str,
        text: &str,
        buttons: &[Button],
    ) -> Result<SendReceipt, ChannelError> {
        if to.is_empty() || buttons.is_empty() {
            return Ok(SendReceipt {
                message_id: None,
                ambiguous: false,
                chunks_sent: 0,
                queued_tail: false,
            });
        }
        let summary: String = text.lines().next().unwrap_or("").chars().take(120).collect();
        let did = self
            .store
            .delivery_add("whatsapp", "text", &summary, self.clock.now_unix())
            .ok();
        if let Err(win_err) = self.check_window_for(to) {
            if let Some(id) = did {
                let _ = self.store.delivery_attempt(
                    id,
                    &win_err.to_string(),
                    "window",
                    None,
                    self.clock.now_unix(),
                );
            }
            return Err(win_err);
        }

        // Cloud API accepts at most 3 reply buttons with 20-char titles; fall back to text.
        if buttons.len() > BUTTON_MAX
            || buttons
                .iter()
                .any(|b| b.label.chars().count() > BUTTON_TITLE)
        {
            let labels: Vec<&str> = buttons.iter().map(|b| b.label.as_str()).collect();
            let fallback = format!("{text}\n\n{}", labels.join(" / "));
            return self.send_text_inner(to, &fallback, did).await;
        }

        let body_text: String = if text.is_empty() { "?" } else { text }
            .chars()
            .take(1024)
            .collect();
        let btn_json: Vec<Value> = buttons
            .iter()
            .map(|b| {
                let cid: String = b.callback_data.chars().take(256).collect();
                json!({
                    "type": "reply",
                    "reply": { "id": cid, "title": b.label }
                })
            })
            .collect();
        let res = self
            .post_with_retry("send", to, did, |dup| {
                let shown: String = if dup {
                    format!("{DUP_MARK}\n{body_text}")
                        .chars()
                        .take(1024)
                        .collect()
                } else {
                    body_text.clone()
                };
                json!({
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to,
                    "type": "interactive",
                    "interactive": {
                        "type": "button",
                        "body": { "text": shown },
                        "action": { "buttons": btn_json }
                    }
                })
            })
            .await;
        match res {
            Ok(_) => {
                if let Some(id) = did {
                    let _ = self.store.delivery_sent(id, self.clock.now_unix());
                }
                deadmark::clear(self.store.as_ref(), DEAD_KEY, &digits(to));
                let out_id = self.remember_out(text);
                Ok(SendReceipt {
                    message_id: Some(out_id),
                    ambiguous: false,
                    chunks_sent: 1,
                    queued_tail: false,
                })
            }
            Err((err, true)) => {
                self.note_unconfirmed(to, text, &err.to_string(), did);
                Ok(SendReceipt {
                    message_id: None,
                    ambiguous: true,
                    chunks_sent: 0,
                    queued_tail: false,
                })
            }
            Err((err, false)) => {
                let (kind, _) = classify_send_error(&err.to_string());
                if kind != "dead" && kind != "window" && !text.trim().is_empty() {
                    self.queue_item(OutboxItem {
                        kind: "text".to_string(),
                        text: text.to_string(),
                        path: String::new(),
                        name: String::new(),
                        caption: String::new(),
                        to: digits(to),
                        attempts: 0,
                        next_at: 0.0,
                        queued_at: self.clock.now_unix(),
                        id: did,
                        notice: false,
                    });
                }
                Err(err)
            }
        }
    }

    async fn upload_media(
        &self,
        data: &[u8],
        mime: &str,
        name: &str,
    ) -> Result<String, ChannelError> {
        let url = format!("{}/{}/media", self.base_url(), self.creds.phone_number_id);
        let mut delay = self.send_backoff_secs;
        let mut last_err = ChannelError::Other("upload failed".to_string());
        for attempt in 1..=SEND_TRIES {
            let part = reqwest::multipart::Part::bytes(data.to_vec())
                .file_name(name.to_string())
                .mime_str(mime)
                .map_err(|e| ChannelError::Api {
                    code: None,
                    message: redact_literals(&e.to_string()),
                })?;
            let form = reqwest::multipart::Form::new()
                .text("messaging_product", "whatsapp")
                .text("type", mime.to_string())
                .part("file", part);
            let sent = self
                .client
                .post(&url)
                .bearer_auth(&self.creds.access_token)
                .multipart(form)
                .send()
                .await;
            let err = match sent {
                Ok(resp) => {
                    let status = resp.status().as_u16();
                    let body = resp.text().await.unwrap_or_default();
                    if status >= 400 {
                        ChannelError::Api {
                            code: Some(status),
                            message: format!("graph {status}: {}", graph_error_text(status, &body)),
                        }
                    } else if let Ok(v) = serde_json::from_str::<Value>(&body) {
                        if let Some(id) = v.get("id").and_then(Value::as_str) {
                            if !id.is_empty() {
                                return Ok(id.to_string());
                            }
                        }
                        ChannelError::Api {
                            code: Some(status),
                            message: "graph returned no media id".to_string(),
                        }
                    } else {
                        ChannelError::Api {
                            code: Some(status),
                            message: "graph media response was not JSON".to_string(),
                        }
                    }
                }
                Err(e) => ChannelError::Transport {
                    never_left: e.is_connect() && !e.is_timeout(),
                    message: redact_literals(&e.without_url().to_string()),
                },
            };
            last_err = err;
            if attempt == SEND_TRIES {
                return Err(last_err);
            }
            if delay > 0.0 {
                self.clock.sleep(Duration::from_secs_f64(delay)).await;
                delay *= 2.0;
            }
        }
        Err(last_err)
    }

    async fn send_media_inner(
        &self,
        to: &str,
        kind: &str,
        media_id: &str,
        caption: &str,
        filename: &str,
    ) -> Result<SendReceipt, ChannelError> {
        let mut obj = Map::new();
        obj.insert("id".to_string(), Value::String(media_id.to_string()));
        if !caption.is_empty() && matches!(kind, "image" | "document") {
            let capped: String = caption.chars().take(CAPTION_LIMIT).collect();
            obj.insert("caption".to_string(), Value::String(redact_literals(&capped)));
        }
        if !filename.is_empty() && kind == "document" {
            obj.insert("filename".to_string(), Value::String(filename.to_string()));
        }
        let res = self
            .post_with_retry("send", to, None, |_dup| {
                json!({
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to,
                    "type": kind,
                    kind: obj,
                })
            })
            .await;
        match res {
            Ok(_) => {
                deadmark::clear(self.store.as_ref(), DEAD_KEY, &digits(to));
                let out_id = self.remember_out(if caption.is_empty() { filename } else { caption });
                Ok(SendReceipt {
                    message_id: Some(out_id),
                    ambiguous: false,
                    chunks_sent: 1,
                    queued_tail: false,
                })
            }
            Err((err, true)) => {
                self.note_unconfirmed(
                    to,
                    if caption.is_empty() { filename } else { caption },
                    &err.to_string(),
                    None,
                );
                Ok(SendReceipt {
                    message_id: None,
                    ambiguous: true,
                    chunks_sent: 0,
                    queued_tail: false,
                })
            }
            Err((err, false)) => Err(err),
        }
    }

    pub async fn flush_outbox(&self, force: bool) {
        {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if st.flushing || st.outbox.is_empty() {
                return;
            }
            st.flushing = true;
        }
        let now = self.clock.now_unix();
        let snapshot: Vec<OutboxItem> = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .outbox
            .clone();
        let mut keep = Vec::new();
        let mut stop_pass = false;
        let mut lead_used = false;

        for mut item in snapshot {
            let to = if item.to.is_empty() {
                self.resolve_recipient(0)
            } else {
                item.to.clone()
            };
            if self.target_dead(&to) && !item.notice {
                continue;
            }
            let age = if item.queued_at > 0.0 {
                Some(now - item.queued_at)
            } else {
                None
            };
            if !item.notice {
                if let Some(a) = age {
                    if a >= OUTBOX_STALE_SECS {
                        continue;
                    }
                }
            } else if let Some(a) = age {
                if a > OUTBOX_NOTICE_AGE_SECS {
                    continue;
                }
            }
            if stop_pass || (!force && item.next_at > now) {
                keep.push(item);
                continue;
            }
            let ok = match item.kind.as_str() {
                "text" => {
                    let mut body = msgshape::for_whatsapp(&redact_literals(&outgoing_text(&item.text)));
                    if !item.notice && age.map(|a| a > OUTBOX_LATE_SECS).unwrap_or(true) {
                        let when = match age {
                            None => "earlier".to_string(),
                            Some(a) => {
                                let mins = (a / 60.0) as i64;
                                if mins < 90 {
                                    format!("{mins} minutes")
                                } else {
                                    format!("{} hours", ((mins as f64) / 60.0).round() as i64)
                                }
                            }
                        };
                        body = format!("This was ready {when} ago, so it may be out of date.\n{body}");
                    }
                    if !item.notice && !lead_used {
                        lead_used = true;
                        body = format!("One message didn't get through earlier. Here it is:\n{body}");
                    }
                    self.send_text_inner(&to, &body, item.id).await
                }
                "doc" | "photo" | "voice" => {
                    let path = Path::new(&item.path);
                    match std::fs::read(path) {
                        Ok(bytes) => {
                            let name = if item.name.is_empty() {
                                path.file_name()
                                    .and_then(|s| s.to_str())
                                    .unwrap_or("file")
                                    .to_string()
                            } else {
                                item.name.clone()
                            };
                            let mime = if item.kind == "voice" {
                                "audio/ogg"
                            } else {
                                mime_for_name(&name)
                            };
                            let kind = match item.kind.as_str() {
                                "voice" => "audio",
                                "photo" => "image",
                                _ => "document",
                            };
                            match self.upload_media(&bytes, mime, &name).await {
                                Ok(mid) => {
                                    self.send_media_inner(&to, kind, &mid, &item.caption, &name)
                                        .await
                                }
                                Err(e) => Err(e),
                            }
                        }
                        Err(e) => Err(ChannelError::Api {
                            code: None,
                            message: e.to_string(),
                        }),
                    }
                }
                _ => Ok(SendReceipt {
                    message_id: None,
                    ambiguous: false,
                    chunks_sent: 0,
                    queued_tail: false,
                }),
            };
            match ok {
                Ok(_) => {
                    if let Some(id) = item.id {
                        let _ = self.store.delivery_sent(id, self.clock.now_unix());
                    }
                    deadmark::clear(self.store.as_ref(), DEAD_KEY, &digits(&to));
                }
                Err(e) => {
                    let msg = e.to_string();
                    let (kind, wait_s) = classify_send_error(&msg);
                    item.attempts = item.attempts.saturating_add(1);
                    if kind == "dead" || kind == "window" {
                        if let Some(id) = item.id {
                            let _ = self.store.delivery_attempt(id, &msg, kind, wait_s, now);
                        }
                        stop_pass = true;
                        continue;
                    }
                    if kind == "flood" {
                        let w = wait_s.unwrap_or(0.0);
                        if w >= OUTBOX_STALE_SECS {
                            if let Some(id) = item.id {
                                let _ = self.store.delivery_attempt(id, &msg, kind, Some(w), now);
                            }
                            stop_pass = true;
                            continue;
                        }
                        let base = if w > 0.0 {
                            w
                        } else {
                            OUTBOX_BACKOFF_SECS * (2.0_f64.powi((item.attempts - 1) as i32))
                        };
                        let delay = base.clamp(FLOOD_FLOOR_SECS, FLOOD_CAP_SECS) + FLOOD_SLACK_SECS;
                        item.next_at = now + delay;
                    } else {
                        let delay = (OUTBOX_BACKOFF_SECS
                            * (2.0_f64.powi((item.attempts - 1) as i32)))
                        .min(OUTBOX_RETRY_MAX_SECS);
                        item.next_at = now + delay;
                    }
                    if let Some(id) = item.id {
                        let _ = self.store.delivery_attempt(id, &msg, kind, wait_s, now);
                    }
                    keep.push(item);
                    stop_pass = true;
                }
            }
        }

        {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.outbox = keep;
            st.flushing = false;
        }
        self.save_outbox();
    }

    pub fn delivery_row(&self, id: i64) -> Option<DeliveryRow> {
        self.store.delivery_get(id).ok().flatten()
    }
}

fn load_outbox(store: &dyn Store) -> Vec<OutboxItem> {
    let Ok(Some(raw)) = store.kv_get(OUTBOX_KEY) else {
        return Vec::new();
    };
    let Ok(items) = serde_json::from_str::<Vec<OutboxItem>>(&raw) else {
        return Vec::new();
    };
    if items.len() > OUTBOX_CAP {
        items[items.len() - OUTBOX_CAP..].to_vec()
    } else {
        items
    }
}

#[async_trait]
impl Channel for WhatsAppClient {
    async fn setup(&self) -> Result<(), ChannelError> {
        Ok(())
    }

    async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> {
        Ok(self.poll_inbound().await)
    }

    async fn send(&self, msg: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
        let to = self.resolve_recipient(msg.chat_id);
        let cleaned = strip_placeholders(&msg.text.replace('\0', ""));
        self.report_unconfirmed(&to).await;
        if !msg.buttons.is_empty() {
            return self.send_buttons_inner(&to, &cleaned, &msg.buttons).await;
        }
        let shaped = msgshape::for_whatsapp(&redact_literals(&outgoing_text(&cleaned)));
        let receipt = self.send_text_inner(&to, &shaped, None).await?;
        if receipt.message_id.is_some() {
            self.flush_outbox(false).await;
        }
        Ok(receipt)
    }

    async fn react(&self, chat_id: i64, message_id: i64, emoji: &str) -> Result<bool, ChannelError> {
        let to = self.resolve_recipient(chat_id);
        let wamid = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .id_to_wamid
            .get(&message_id)
            .cloned()
            .unwrap_or_else(|| message_id.to_string());
        if to.is_empty() || wamid.is_empty() {
            return Ok(false);
        }
        let res = self
            .post_with_retry("react", &to, None, |_dup| {
                json!({
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to,
                    "type": "reaction",
                    "reaction": { "message_id": wamid, "emoji": emoji }
                })
            })
            .await;
        match res {
            Ok(val) => Ok(!wamid_from_json(&val).is_empty()),
            Err((err, _)) => {
                eprintln!(
                    "[whatsapp] react on {message_id} unconfirmed: {}",
                    redact_literals(&err.to_string().chars().take(120).collect::<String>())
                );
                Ok(false)
            }
        }
    }

    async fn answer_callback(&self, _callback_id: &str, _text: &str) -> Result<(), ChannelError> {
        // Cloud API has no callback toast.
        Ok(())
    }

    async fn edit_message(
        &self,
        chat_id: i64,
        message_id: i64,
        text: &str,
        verbatim: bool,
    ) -> Result<bool, ChannelError> {
        let trimmed = text.trim();
        if trimmed.is_empty() {
            return Ok(false);
        }
        let old = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .out_texts
            .get(&message_id)
            .cloned();
        if old.as_deref() == Some(trimmed) {
            return Ok(false);
        }
        let to = self.resolve_recipient(chat_id);
        if verbatim {
            let shaped = redact_literals(&trimmed.replace('\0', ""));
            return Ok(self.send_text_inner(&to, &shaped, None).await?.message_id.is_some());
        }
        if let (Some(prev), Some((head, gained))) = (old.as_deref(), trimmed.split_once(" - ")) {
            if prev.starts_with(head) {
                let tail = gained.trim_matches(|c: char| {
                    c.is_whitespace() || matches!(c, '-' | '–' | '—' | ':' | '.' | ',')
                });
                if tail.is_empty() {
                    return Ok(false);
                }
                let mut chars = tail.chars();
                let mut line = match chars.next() {
                    Some(c) => format!("{}{}", c.to_uppercase(), chars.as_str()),
                    None => return Ok(false),
                };
                if !line.ends_with('.') {
                    line.push('.');
                }
                return Ok(self
                    .send_text_inner(&to, &redact_literals(&line), None)
                    .await?
                    .message_id
                    .is_some());
            }
        }
        let msg = OutboundMessage::plain(chat_id, trimmed, None);
        Ok(self.send(&msg).await?.message_id.is_some())
    }

    async fn fetch_file(&self, file_id: &str, max_bytes: usize) -> Result<Vec<u8>, ChannelError> {
        let mid = file_id.strip_prefix("wa:").unwrap_or(file_id);
        if mid.is_empty() {
            return Err(ChannelError::Api {
                code: None,
                message: "whatsapp gave no media id".to_string(),
            });
        }
        let failed = |e: reqwest::Error| ChannelError::Transport {
            never_left: e.is_connect(),
            message: redact_literals(&e.without_url().to_string()),
        };
        let meta_url = format!("{}/{mid}", self.base_url());
        let resp = self
            .client
            .get(&meta_url)
            .bearer_auth(&self.creds.access_token)
            .send()
            .await
            .map_err(failed)?;
        let status = resp.status().as_u16();
        let body = resp.text().await.map_err(failed)?;
        if status >= 400 {
            return Err(ChannelError::Api {
                code: Some(status),
                message: format!("graph {status}: {}", graph_error_text(status, &body)),
            });
        }
        let val: Value = serde_json::from_str(&body).map_err(|_| ChannelError::Api {
            code: Some(status),
            message: "graph media metadata was not JSON".to_string(),
        })?;
        let url = val.get("url").and_then(Value::as_str).unwrap_or("");
        if url.is_empty() {
            return Err(ChannelError::Api {
                code: None,
                message: "graph returned no media url".to_string(),
            });
        }
        let mut dl = self
            .client
            .get(url)
            .bearer_auth(&self.creds.access_token)
            .timeout(Duration::from_secs(60))
            .send()
            .await
            .map_err(failed)?;
        if !dl.status().is_success() {
            return Err(ChannelError::Api {
                code: Some(dl.status().as_u16()),
                message: "whatsapp would not hand over the file".to_string(),
            });
        }
        let mut out = Vec::new();
        while let Some(chunk) = dl.chunk().await.map_err(failed)? {
            if out.len() + chunk.len() > max_bytes {
                return Err(ChannelError::Api {
                    code: None,
                    message: "the file is too large".to_string(),
                });
            }
            out.extend_from_slice(&chunk);
        }
        Ok(out)
    }

    async fn send_file(
        &self,
        chat_id: i64,
        path: &Path,
        _reply_to: Option<i64>,
        _thread_id: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        let to = self.resolve_recipient(chat_id);
        let name: String = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_else(|| "file".to_string())
            .chars()
            .take(120)
            .collect();
        let meta = std::fs::metadata(path).map_err(|e| ChannelError::Api {
            code: None,
            message: format!("cannot read {name}: {e}"),
        })?;
        let kind = media_kind_for_name(&name);
        let limit = file_limit_for(kind);
        if meta.len() > limit {
            return Err(ChannelError::Api {
                code: None,
                message: format!(
                    "{name} is {:.1}MB and WhatsApp takes up to {}MB for {kind}",
                    (meta.len() as f64) / (MB as f64),
                    limit / MB
                ),
            });
        }
        self.check_window_for(&to)?;
        let bytes = std::fs::read(path).map_err(|e| ChannelError::Api {
            code: None,
            message: format!("cannot read {name}: {e}"),
        })?;
        let mime = mime_for_name(&name);
        let outbox_kind = match kind {
            "audio" => "voice",
            "image" => "photo",
            _ => "doc",
        };
        let caption = if matches!(kind, "document" | "image") {
            name.as_str()
        } else {
            ""
        };
        let media_id = match self.upload_media(&bytes, mime, &name).await {
            Ok(id) => id,
            Err(err) => {
                let (ek, _) = classify_send_error(&err.to_string());
                if ek != "dead" && ek != "window" {
                    self.queue_item(OutboxItem {
                        kind: outbox_kind.to_string(),
                        text: String::new(),
                        path: path.to_string_lossy().into_owned(),
                        name: name.clone(),
                        caption: caption.to_string(),
                        to: digits(&to),
                        attempts: 0,
                        next_at: 0.0,
                        queued_at: self.clock.now_unix(),
                        id: None,
                        notice: false,
                    });
                }
                return Err(err);
            }
        };
        match self.send_media_inner(&to, kind, &media_id, caption, &name).await {
            Ok(r) => Ok(r),
            Err(err) => {
                let (ek, _) = classify_send_error(&err.to_string());
                if ek != "dead" && ek != "window" {
                    self.queue_item(OutboxItem {
                        kind: outbox_kind.to_string(),
                        text: String::new(),
                        path: path.to_string_lossy().into_owned(),
                        name: name.clone(),
                        caption: caption.to_string(),
                        to: digits(&to),
                        attempts: 0,
                        next_at: 0.0,
                        queued_at: self.clock.now_unix(),
                        id: None,
                        notice: false,
                    });
                }
                Err(err)
            }
        }
    }

    async fn send_album(
        &self,
        chat_id: i64,
        paths: &[PathBuf],
        _reply_to: Option<i64>,
        _thread_id: Option<i64>,
    ) -> Result<SendReceipt, ChannelError> {
        if paths.is_empty() {
            return Err(ChannelError::Api {
                code: None,
                message: "there is nothing to send".to_string(),
            });
        }
        let to = self.resolve_recipient(chat_id);
        self.check_window_for(&to)?;
        let names: Vec<String> = paths
            .iter()
            .filter_map(|p| p.file_name().map(|n| n.to_string_lossy().into_owned()))
            .collect();
        let first_caption = names.join(", ");
        let mut last = SendReceipt {
            message_id: None,
            ambiguous: false,
            chunks_sent: 0,
            queued_tail: false,
        };
        for (idx, path) in paths.iter().enumerate() {
            let name = path
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| format!("photo{idx}.jpg"));
            let meta = std::fs::metadata(path).map_err(|e| ChannelError::Api {
                code: None,
                message: format!("cannot read {name}: {e}"),
            })?;
            if meta.len() > MEDIA_IMAGE_LIMIT {
                return Err(ChannelError::Api {
                    code: None,
                    message: format!(
                        "{name} is {:.1}MB and WhatsApp takes up to {}MB for image",
                        (meta.len() as f64) / (MB as f64),
                        MEDIA_IMAGE_LIMIT / MB
                    ),
                });
            }
            let bytes = std::fs::read(path).map_err(|e| ChannelError::Api {
                code: None,
                message: format!("cannot read {name}: {e}"),
            })?;
            let media_id = self.upload_media(&bytes, mime_for_name(&name), &name).await?;
            let caption = if idx == 0 { first_caption.as_str() } else { "" };
            last = self
                .send_media_inner(&to, "image", &media_id, caption, &name)
                .await?;
        }
        Ok(last)
    }

    async fn typing(&self, _chat_id: i64, _thread_id: Option<i64>) {}

    fn commit_offset(&self) {}

    fn rollback_offset(&self) {}

    fn allowed_users(&self) -> Vec<i64> {
        self.creds
            .allowed
            .iter()
            .map(|n| phone_to_chat_id_raw(n))
            .collect()
    }

    fn owner_id(&self) -> Option<i64> {
        self.creds
            .allowed
            .first()
            .map(|n| phone_to_chat_id_raw(n))
            .or_else(|| {
                let last = self
                    .state
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .last_to
                    .clone();
                (!last.is_empty()).then(|| phone_to_chat_id_raw(&last))
            })
    }
}

/// Build the WhatsApp channel if credentials and allowlist are present, or log
/// what is missing and return `None` so the rest of Stick keeps running.
pub fn register(
    cfg: &Config,
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    env: &dyn EnvSource,
) -> Option<Arc<WhatsAppClient>> {
    WhatsAppClient::from_config(cfg, store, clock, env).map(Arc::new)
}
