//! Speech-to-text (ASR) with retries on transient errors only, upload caps,
//! Hinglish prompt hints, noise filtering, OggS page-boundary splitting, and
//! seam deduplication mirroring `backend/stick/asr.py`.

use async_trait::async_trait;
use serde_json::Value;
use std::collections::HashMap;
use std::path::Path;
use std::time::Duration;

pub const DEFAULT_HINGLISH_PROMPT: &str =
    "Transcribe accurately in natural English or Hinglish (Roman or Devanagari as spoken).";
pub const RETRY_DELAYS_S: [u64; 3] = [1, 2, 4];

#[derive(Debug, Clone)]
pub struct AsrProvider {
    pub name: &'static str,
    pub url: &'static str,
    pub key_env: &'static str,
    pub model: &'static str,
}

pub const PROVIDERS: &[AsrProvider] = &[
    AsrProvider {
        name: "groq",
        url: "https://api.groq.com/openai/v1/audio/transcriptions",
        key_env: "GROQ_API_KEY",
        model: "whisper-large-v3-turbo",
    },
    AsrProvider {
        name: "openai",
        url: "https://api.openai.com/v1/audio/transcriptions",
        key_env: "OPENAI_API_KEY",
        model: "whisper-1",
    },
];

#[derive(Debug, Clone)]
pub struct AsrConfig {
    pub engine: String,
    pub language: String,
    pub prompt: String,
    pub max_mb: u64,
    pub max_seconds: u64,
    pub env: HashMap<String, String>,
}

impl Default for AsrConfig {
    fn default() -> Self {
        Self {
            engine: String::new(),
            language: String::new(),
            prompt: DEFAULT_HINGLISH_PROMPT.to_string(),
            max_mb: 25,
            max_seconds: 1800,
            env: HashMap::new(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct AsrHttpResponse {
    pub status: u16,
    pub body: String,
}

#[async_trait]
pub trait AsrTransport: Send + Sync {
    async fn post_audio(
        &self,
        url: &str,
        bearer_key: &str,
        model: &str,
        filename: &str,
        mime: &str,
        audio: Vec<u8>,
        language: &str,
        prompt: &str,
    ) -> Result<AsrHttpResponse, String>;
}

/// Production multipart uploader built without adding the `reqwest/multipart` feature.
pub struct ReqwestAsrTransport {
    client: reqwest::Client,
}

impl ReqwestAsrTransport {
    pub fn new() -> Self {
        Self {
            client: reqwest::Client::builder()
                .timeout(Duration::from_secs(60))
                .build()
                .unwrap_or_else(|_| reqwest::Client::new()),
        }
    }
}

impl Default for ReqwestAsrTransport {
    fn default() -> Self {
        Self::new()
    }
}

fn push_field(body: &mut Vec<u8>, boundary: &str, name: &str, val: &str) {
    body.extend_from_slice(
        format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n"
        )
        .as_bytes(),
    );
}

#[async_trait]
impl AsrTransport for ReqwestAsrTransport {
    async fn post_audio(
        &self,
        url: &str,
        bearer_key: &str,
        model: &str,
        filename: &str,
        mime: &str,
        audio: Vec<u8>,
        language: &str,
        prompt: &str,
    ) -> Result<AsrHttpResponse, String> {
        let boundary = "----StickAsrBoundary7MA4YWxkTrZu0gW";
        let mut body = Vec::with_capacity(audio.len() + 1024);
        push_field(&mut body, boundary, "model", model);
        if !language.is_empty() {
            push_field(&mut body, boundary, "language", language);
        }
        if !prompt.is_empty() {
            push_field(&mut body, boundary, "prompt", prompt);
        }
        let safe_name = filename.replace(['"', '\r', '\n'], "_");
        body.extend_from_slice(
            format!(
                "--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe_name}\"\r\nContent-Type: {mime}\r\n\r\n"
            )
            .as_bytes(),
        );
        body.extend_from_slice(&audio);
        body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());

        let resp = self
            .client
            .post(url)
            .header("Authorization", format!("Bearer {bearer_key}"))
            .header(
                "Content-Type",
                format!("multipart/form-data; boundary={boundary}"),
            )
            .body(body)
            .send()
            .await
            .map_err(|e| e.to_string())?;
        let status = resp.status().as_u16();
        let text = resp.text().await.unwrap_or_default();
        Ok(AsrHttpResponse { status, body: text })
    }
}

pub fn mime_for(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "ogg" | "oga" | "opus" => "audio/ogg",
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        "m4a" | "mp4" => "audio/mp4",
        "webm" => "audio/webm",
        "flac" => "audio/flac",
        _ => "application/octet-stream",
    }
}

pub fn is_supported_ext(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase()
            .as_str(),
        "ogg" | "oga" | "opus" | "mp3" | "wav" | "m4a" | "mp4" | "webm" | "flac"
    )
}

pub fn looks_like_noise(text: &str) -> bool {
    let low = text
        .trim()
        .to_ascii_lowercase()
        .trim_matches(|c: char| !c.is_alphanumeric() && c != ' ')
        .to_string();
    if low.is_empty() {
        return true;
    }
    matches!(
        low.as_str(),
        "thank you"
            | "thanks for watching"
            | "thank you for watching"
            | "subtitles by the amara org community"
            | "mbc"
            | "you"
            | "bye"
            | "music"
            | "applause"
            | "silence"
    )
}

pub fn words_that_matter(text: &str) -> bool {
    !looks_like_noise(text) && text.split_whitespace().count() >= 1
}

/// Split raw Ogg bytes into individual `OggS` page slices.
pub fn ogg_pages(data: &[u8]) -> Vec<&[u8]> {
    let mut out = Vec::new();
    let mut pos = 0usize;
    while pos + 27 <= data.len() && &data[pos..pos + 4] == b"OggS" {
        let segs = data[pos + 26] as usize;
        let table_end = pos + 27 + segs;
        if table_end > data.len() {
            break;
        }
        let body_len: usize = data[pos + 27..table_end].iter().map(|&b| b as usize).sum();
        let page_end = table_end + body_len;
        if page_end > data.len() {
            break;
        }
        out.push(&data[pos..page_end]);
        pos = page_end;
    }
    out
}

/// Group OggS pages into chunks up to `max_bytes`, preserving BOS/header pages
/// on each piece so every chunk stays playable/transcribable.
pub fn split_ogg(data: &[u8], max_bytes: usize) -> Vec<Vec<u8>> {
    let pages = ogg_pages(data);
    if pages.is_empty() || data.len() <= max_bytes {
        return vec![data.to_vec()];
    }
    let header_count = pages.len().min(2);
    let mut headers = Vec::new();
    for p in &pages[..header_count] {
        headers.extend_from_slice(p);
    }
    let mut pieces = Vec::new();
    let mut cur = headers.clone();
    for p in &pages[header_count..] {
        if cur.len() > headers.len() && cur.len() + p.len() > max_bytes {
            pieces.push(cur);
            cur = headers.clone();
        }
        cur.extend_from_slice(p);
    }
    if cur.len() > headers.len() {
        pieces.push(cur);
    }
    if pieces.is_empty() {
        vec![data.to_vec()]
    } else {
        pieces
    }
}

/// Deduplicate overlapping word seams when joining chunk transcripts.
pub fn join_seams(parts: &[String]) -> String {
    let mut out_words: Vec<String> = Vec::new();
    for part in parts {
        let words: Vec<String> = part.split_whitespace().map(ToString::to_string).collect();
        if words.is_empty() {
            continue;
        }
        let max_ov = out_words.len().min(words.len()).min(12);
        let mut overlap = 0usize;
        for k in (1..=max_ov).rev() {
            let tail = &out_words[out_words.len() - k..];
            let head = &words[..k];
            let eq = tail
                .iter()
                .zip(head.iter())
                .all(|(a, b)| a.to_ascii_lowercase() == b.to_ascii_lowercase());
            if eq {
                overlap = k;
                break;
            }
        }
        out_words.extend_from_slice(&words[overlap..]);
    }
    out_words.join(" ")
}

fn is_transient_status(status: u16) -> bool {
    status == 408 || status == 429 || (500..600).contains(&status)
}

pub fn resolve_provider(cfg: &AsrConfig) -> Option<(&'static AsrProvider, String)> {
    let want = cfg.engine.trim().to_ascii_lowercase();
    for p in PROVIDERS {
        if !want.is_empty() && p.name != want {
            continue;
        }
        if let Some(k) = cfg.env.get(p.key_env) {
            if !k.trim().is_empty() {
                return Some((p, k.trim().to_string()));
            }
        }
        if let Ok(k) = std::env::var(p.key_env) {
            if !k.trim().is_empty() {
                return Some((p, k.trim().to_string()));
            }
        }
    }
    None
}

/// Transcribe raw audio bytes with size cap and retry policy (3 retries, 1/2/4s
/// backoff on 408/429/5xx/transport ONLY; never retries other 4xx errors).
/// Above this one upload loses words; cut into pieces of this length.
pub const SPLIT_AFTER_S: f64 = 120.0;
pub const SPLIT_PIECE_S: f64 = 60.0;

/// A long note is heard a piece at a time, so it comes through whole. A piece
/// that fails does not lose the others, and the gap is said.
pub async fn transcribe_note(
    cfg: &AsrConfig,
    transport: &dyn AsrTransport,
    filename: &str,
    mime: &str,
    audio: Vec<u8>,
    duration_s: Option<f64>,
    retry_delays: &[u64],
) -> Result<String, String> {
    let Some(seconds) = duration_s.filter(|d| *d > SPLIT_AFTER_S && *d <= cfg.max_seconds as f64) else {
        return transcribe_bytes(cfg, transport, filename, mime, audio, duration_s, retry_delays).await;
    };
    let wanted = (seconds / SPLIT_PIECE_S).ceil().max(2.0) as usize;
    let parts = split_ogg(&audio, audio.len().div_ceil(wanted));
    if parts.len() < 2 {
        return transcribe_bytes(cfg, transport, filename, mime, audio, duration_s, retry_delays).await;
    }
    let each = seconds / parts.len() as f64;
    let mut texts = Vec::new();
    let mut failed = None;
    let total = parts.len();
    for part in parts {
        match transcribe_bytes(cfg, transport, filename, mime, part, Some(each), retry_delays).await {
            Ok(text) if !text.is_empty() => texts.push(text),
            Ok(_) => {}
            Err(e) => failed = Some(e),
        }
    }
    let mut joined = join_seams(&texts);
    match failed {
        Some(e) if joined.is_empty() => Err(e),
        Some(_) => {
            joined.push_str(&format!(
                "\n[Only {} of {total} parts of this voice note could be heard. Say that part is missing.]",
                texts.len()
            ));
            Ok(joined)
        }
        None => Ok(joined),
    }
}

pub async fn transcribe_bytes(
    cfg: &AsrConfig,
    transport: &dyn AsrTransport,
    filename: &str,
    mime: &str,
    audio: Vec<u8>,
    duration_s: Option<f64>,
    retry_delays: &[u64],
) -> Result<String, String> {
    let max_bytes = cfg.max_mb.saturating_mul(1024 * 1024) as usize;
    if audio.is_empty() {
        return Err("audio file is empty".to_string());
    }
    if audio.len() > max_bytes {
        return Err(format!("voice note exceeds {} MB limit", cfg.max_mb));
    }
    if let Some(d) = duration_s {
        if d > cfg.max_seconds as f64 {
            return Err(format!("voice note exceeds {}s limit", cfg.max_seconds));
        }
    }
    let (provider, key) =
        resolve_provider(cfg).ok_or_else(|| "no speech-to-text API key configured".to_string())?;
    let mut last_err = String::new();
    for attempt in 0..=retry_delays.len() {
        let res = transport
            .post_audio(
                provider.url,
                &key,
                provider.model,
                filename,
                mime,
                audio.clone(),
                &cfg.language,
                &cfg.prompt,
            )
            .await;
        match res {
            Ok(resp) if (200..300).contains(&resp.status) => {
                let text = serde_json::from_str::<Value>(&resp.body)
                    .ok()
                    .and_then(|v| v.get("text").and_then(Value::as_str).map(ToString::to_string))
                    .unwrap_or(resp.body);
                let trimmed = text.trim().to_string();
                return Ok(if looks_like_noise(&trimmed) {
                    String::new()
                } else {
                    trimmed
                });
            }
            Ok(resp) if !is_transient_status(resp.status) => {
                return Err(format!(
                    "{} rejected audio (HTTP {}): {}",
                    provider.name,
                    resp.status,
                    resp.body.chars().take(160).collect::<String>()
                ));
            }
            Ok(resp) => {
                last_err = format!("{} transient HTTP {}", provider.name, resp.status);
            }
            Err(e) => {
                last_err = format!("{} transport error: {e}", provider.name);
            }
        }
        if attempt < retry_delays.len() {
            tokio::time::sleep(Duration::from_secs(retry_delays[attempt])).await;
        }
    }
    Err(last_err)
}
