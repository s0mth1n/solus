//! Shared Google OAuth2 + HTTP client mirroring `backend/stick/gauth.py`.
//! Improvement over Python: reuses one pooled `reqwest::Client` (lower RAM/TLS
//! cost on a 1 core / 2 GB VPS), enforces `stick_web::netpolicy::Policy`, and
//! supports injectable API base URLs for offline loopback tests.

use regex::Regex;
use reqwest::header::{HeaderMap, HeaderValue, AUTHORIZATION, CONTENT_TYPE, RETRY_AFTER};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use stick_web::netpolicy::Policy;
use tokio::sync::Mutex;

pub const DEFAULT_TOKEN_URL: &str = "https://oauth2.googleapis.com/token";
pub const DEFAULT_AUTH_URL: &str = "https://accounts.google.com/o/oauth2/v2/auth";
pub const DEFAULT_REDIRECT_URI: &str = "http://127.0.0.1:8765/callback";

pub const READ_SCOPES: &[&str] = &[
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/documents.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
];

pub const WRITE_SCOPES: &[&str] = &[
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets",
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TokenRecord {
    pub access_token: String,
    #[serde(default)]
    pub refresh_token: String,
    #[serde(default)]
    pub expires_at: f64,
    #[serde(default)]
    pub scopes: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct GoogleConfig {
    pub client_id: String,
    pub client_secret: String,
    pub token_path: PathBuf,
    pub token_url: String,
    pub auth_url: String,
    pub redirect_uri: String,
    pub write_enabled: bool,
    pub policy: Policy,
}

impl GoogleConfig {
    pub fn from_env(data_dir: &Path, env: &HashMap<String, String>) -> Self {
        let get = |k: &str| {
            env.get(k)
                .cloned()
                .or_else(|| std::env::var(k).ok())
                .unwrap_or_default()
        };
        let write_flag = get("STICK_GOOGLE_WRITE").to_ascii_lowercase();
        let write_enabled = matches!(write_flag.as_str(), "1" | "true" | "yes" | "on");
        Self {
            client_id: get("GOOGLE_CLIENT_ID"),
            client_secret: get("GOOGLE_CLIENT_SECRET"),
            token_path: data_dir.join("google_token.json"),
            token_url: DEFAULT_TOKEN_URL.to_string(),
            auth_url: DEFAULT_AUTH_URL.to_string(),
            redirect_uri: DEFAULT_REDIRECT_URI.to_string(),
            write_enabled,
            policy: Policy::default(),
        }
    }
}

pub fn now_unix() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn find_code(text: &str) -> Option<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"[?&]code=([^&\s]+)").unwrap());
    if let Some(c) = re.captures(text) {
        return Some(c[1].to_string());
    }
    let t = text.trim();
    if t.starts_with("4/") && !t.contains(' ') {
        return Some(t.to_string());
    }
    None
}

pub fn strip_code(text: &str) -> String {
    if let Some(code) = find_code(text) {
        text.replace(&code, "[oauth-code]")
    } else {
        text.to_string()
    }
}

pub fn split_code(raw: &str) -> (String, Option<String>) {
    let code = find_code(raw).unwrap_or_else(|| raw.trim().to_string());
    let state = Regex::new(r"[?&]state=([^&\s]+)")
        .ok()
        .and_then(|r| r.captures(raw))
        .map(|c| c[1].to_string());
    (code, state)
}

#[derive(Clone)]
pub struct GoogleAuth {
    cfg: GoogleConfig,
    client: reqwest::Client,
    token: Arc<Mutex<Option<TokenRecord>>>,
}

impl GoogleAuth {
    pub fn new(cfg: GoogleConfig) -> Self {
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(12))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        let initial = fs::read_to_string(&cfg.token_path)
            .ok()
            .and_then(|s| serde_json::from_str::<TokenRecord>(&s).ok());
        if let Some(ref t) = initial {
            if !t.access_token.is_empty() {
                stick_safety::redact::register_secret(&t.access_token);
            }
            if !t.refresh_token.is_empty() {
                stick_safety::redact::register_secret(&t.refresh_token);
            }
        }
        Self {
            cfg,
            client,
            token: Arc::new(Mutex::new(initial)),
        }
    }

    pub fn missing(&self) -> Vec<&'static str> {
        let mut m = Vec::new();
        if self.cfg.client_id.trim().is_empty() {
            m.push("GOOGLE_CLIENT_ID");
        }
        if self.cfg.client_secret.trim().is_empty() {
            m.push("GOOGLE_CLIENT_SECRET");
        }
        m
    }

    pub fn setup_hint(&self) -> String {
        let miss = self.missing();
        if !miss.is_empty() {
            format!("Missing Google OAuth credentials: {}.", miss.join(", "))
        } else {
            "Google account is not connected yet. Complete the OAuth consent link first.".to_string()
        }
    }

    pub fn can_write(&self) -> bool {
        self.cfg.write_enabled
    }

    pub fn write_refusal(&self, action: &str) -> Option<String> {
        if self.cfg.write_enabled {
            None
        } else {
            Some(format!(
                "Google write access is turned off, so I did not {action}."
            ))
        }
    }

    pub fn consent_url(&self, state: &str, include_write: bool) -> String {
        let mut scopes: Vec<&str> = READ_SCOPES.to_vec();
        if include_write {
            scopes.extend_from_slice(WRITE_SCOPES);
        }
        let scope_s: String =
            url::form_urlencoded::byte_serialize(scopes.join(" ").as_bytes()).collect();
        let redir: String =
            url::form_urlencoded::byte_serialize(self.cfg.redirect_uri.as_bytes()).collect();
        let cid: String =
            url::form_urlencoded::byte_serialize(self.cfg.client_id.as_bytes()).collect();
        let st: String = url::form_urlencoded::byte_serialize(state.as_bytes()).collect();
        format!(
            "{}?client_id={cid}&redirect_uri={redir}&response_type=code&access_type=offline&prompt=consent&scope={scope_s}&state={st}",
            self.cfg.auth_url
        )
    }

    fn save_token(&self, tok: &TokenRecord) {
        if !tok.access_token.is_empty() {
            stick_safety::redact::register_secret(&tok.access_token);
        }
        if !tok.refresh_token.is_empty() {
            stick_safety::redact::register_secret(&tok.refresh_token);
        }
        if let Some(parent) = self.cfg.token_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(json) = serde_json::to_string_pretty(tok) {
            let _ = stick_media::zip_pure::write_bytes_atomic(&self.cfg.token_path, json.as_bytes());
        }
    }

    pub async fn exchange_code(&self, raw_code: &str) -> Result<TokenRecord, String> {
        let (code, _) = split_code(raw_code);
        let form = format!(
            "code={}&client_id={}&client_secret={}&redirect_uri={}&grant_type=authorization_code",
            url::form_urlencoded::byte_serialize(code.as_bytes()).collect::<String>(),
            url::form_urlencoded::byte_serialize(self.cfg.client_id.as_bytes()).collect::<String>(),
            url::form_urlencoded::byte_serialize(self.cfg.client_secret.as_bytes())
                .collect::<String>(),
            url::form_urlencoded::byte_serialize(self.cfg.redirect_uri.as_bytes())
                .collect::<String>(),
        );
        let resp = self
            .client
            .post(&self.cfg.token_url)
            .header(CONTENT_TYPE, "application/x-www-form-urlencoded")
            .body(form)
            .send()
            .await
            .map_err(|e| format!("token exchange failed: {e}"))?;
        let status = resp.status().as_u16();
        let body: Value = resp
            .json()
            .await
            .map_err(|e| format!("bad token response: {e}"))?;
        if !(200..300).contains(&status) {
            return Err(format!("token exchange rejected (HTTP {status})"));
        }
        let access_token = body
            .get("access_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if access_token.is_empty() {
            return Err("token response missing access_token".to_string());
        }
        let refresh_token = body
            .get("refresh_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let expires_in = body.get("expires_in").and_then(Value::as_f64).unwrap_or(3600.0);
        let rec = TokenRecord {
            access_token,
            refresh_token,
            expires_at: now_unix() + expires_in,
            scopes: body
                .get("scope")
                .and_then(Value::as_str)
                .map(|s| s.split_whitespace().map(ToString::to_string).collect())
                .unwrap_or_default(),
        };
        self.save_token(&rec);
        *self.token.lock().await = Some(rec.clone());
        Ok(rec)
    }

    pub async fn require(&self) -> Result<String, String> {
        let mut g = self.token.lock().await;
        let cur = g.clone().ok_or_else(|| self.setup_hint())?;
        if cur.expires_at > now_unix() + 60.0 || cur.refresh_token.is_empty() {
            return Ok(cur.access_token);
        }
        let refreshed = self.refresh_locked(&cur.refresh_token).await?;
        *g = Some(refreshed.clone());
        Ok(refreshed.access_token)
    }

    async fn refresh_locked(&self, refresh_token: &str) -> Result<TokenRecord, String> {
        let form = format!(
            "refresh_token={}&client_id={}&client_secret={}&grant_type=refresh_token",
            url::form_urlencoded::byte_serialize(refresh_token.as_bytes()).collect::<String>(),
            url::form_urlencoded::byte_serialize(self.cfg.client_id.as_bytes()).collect::<String>(),
            url::form_urlencoded::byte_serialize(self.cfg.client_secret.as_bytes())
                .collect::<String>(),
        );
        let resp = self
            .client
            .post(&self.cfg.token_url)
            .header(CONTENT_TYPE, "application/x-www-form-urlencoded")
            .body(form)
            .send()
            .await
            .map_err(|e| format!("token refresh failed: {e}"))?;
        let status = resp.status().as_u16();
        let body: Value = resp
            .json()
            .await
            .map_err(|e| format!("bad refresh response: {e}"))?;
        if !(200..300).contains(&status) {
            return Err(format!("token refresh rejected (HTTP {status})"));
        }
        let access_token = body
            .get("access_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if access_token.is_empty() {
            return Err("refresh response missing access_token".to_string());
        }
        let expires_in = body.get("expires_in").and_then(Value::as_f64).unwrap_or(3600.0);
        let rec = TokenRecord {
            access_token,
            refresh_token: refresh_token.to_string(),
            expires_at: now_unix() + expires_in,
            scopes: Vec::new(),
        };
        self.save_token(&rec);
        Ok(rec)
    }

    pub fn set_token_for_test(&self, rec: TokenRecord) {
        if let Ok(mut g) = self.token.try_lock() {
            *g = Some(rec);
        }
    }

    fn parse_retry_after(headers: &HeaderMap) -> Duration {
        headers
            .get(RETRY_AFTER)
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.trim().parse::<u64>().ok())
            .map(|s| Duration::from_secs(s.min(5)))
            .unwrap_or(Duration::from_millis(200))
    }

    /// Perform an authenticated JSON request with 1 refresh on 401 and bounded
    /// retry on 429/5xx respecting `Retry-After`.
    pub async fn call(
        &self,
        method: &str,
        url: &str,
        body: Option<&Value>,
        timeout: Duration,
    ) -> Result<(u16, Value), String> {
        let (status, bytes) = self
            .fetch_bytes(method, url, body.map(|v| ("application/json", v.to_string().into_bytes())), timeout)
            .await?;
        let val = if bytes.is_empty() {
            Value::Null
        } else {
            serde_json::from_slice(&bytes)
                .unwrap_or_else(|_| Value::String(String::from_utf8_lossy(&bytes).into_owned()))
        };
        Ok((status, val))
    }

    pub async fn fetch_bytes(
        &self,
        method: &str,
        url: &str,
        payload: Option<(&str, Vec<u8>)>,
        timeout: Duration,
    ) -> Result<(u16, Vec<u8>), String> {
        let blocked = self.cfg.policy.blocked(url);
        if !blocked.is_empty() {
            return Err(format!("blocked by domain policy: {blocked}"));
        }
        let mut refreshed_once = false;
        let mut retries = 0usize;
        loop {
            let tok = self.require().await?;
            let m = reqwest::Method::from_bytes(method.as_bytes())
                .map_err(|e| format!("bad http method: {e}"))?;
            let mut req = self.client.request(m, url).timeout(timeout);
            let auth_val = HeaderValue::from_str(&format!("Bearer {tok}"))
                .map_err(|e| format!("bad token header: {e}"))?;
            req = req.header(AUTHORIZATION, auth_val);
            if let Some((ct, ref bytes)) = payload {
                req = req.header(CONTENT_TYPE, ct).body(bytes.clone());
            }
            let resp = req
                .send()
                .await
                .map_err(|e| format!("google request failed: {e}"))?;
            let status = resp.status().as_u16();
            if status == 401 && !refreshed_once {
                refreshed_once = true;
                let mut g = self.token.lock().await;
                if let Some(cur) = g.clone() {
                    if !cur.refresh_token.is_empty() {
                        if let Ok(new_tok) = self.refresh_locked(&cur.refresh_token).await {
                            *g = Some(new_tok);
                            continue;
                        }
                    }
                }
            }
            if (status == 429 || (500..600).contains(&status)) && retries < 2 {
                retries += 1;
                let wait = Self::parse_retry_after(resp.headers());
                tokio::time::sleep(wait).await;
                continue;
            }
            let bytes = resp
                .bytes()
                .await
                .map_err(|e| format!("google body read failed: {e}"))?
                .to_vec();
            return Ok((status, bytes));
        }
    }
}
