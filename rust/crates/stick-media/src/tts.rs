//! Text-to-speech planning, voice-vs-text policy, Devanagari-safe chunking,
//! and synthesis client mirroring `backend/stick/tts.py`.

use async_trait::async_trait;
use serde_json::json;
use std::path::Path;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReplyMode {
    Text,
    Voice,
    VoiceAndText,
}

#[derive(Debug, Clone)]
pub struct TtsConfig {
    pub base_url: String,
    pub api_key: String,
    pub model: String,
    pub chunk_chars: usize,
    pub max_notes: usize,
}

impl Default for TtsConfig {
    fn default() -> Self {
        Self {
            base_url: String::new(),
            api_key: String::new(),
            model: "tts-1".to_string(),
            chunk_chars: 600,
            max_notes: 3,
        }
    }
}

pub fn detect_language(text: &str) -> &'static str {
    if text.chars().any(|c| ('\u{0900}'..='\u{097f}').contains(&c)) {
        "hi"
    } else {
        "en"
    }
}

pub fn asks_for_voice(user_text: &str) -> bool {
    let low = user_text.to_ascii_lowercase();
    [
        "voice note",
        "voice reply",
        "reply in voice",
        "speak it",
        "say it out loud",
        "read it aloud",
        "audio reply",
        "send audio",
    ]
    .iter()
    .any(|p| low.contains(p))
}

pub fn is_ack(text: &str) -> bool {
    let low = text
        .trim()
        .to_ascii_lowercase()
        .trim_end_matches(['.', '!', '?'])
        .to_string();
    matches!(
        low.as_str(),
        "ok" | "okay" | "done" | "got it" | "sure" | "on it" | "yes" | "no"
    )
}

pub fn carries_copy(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    low.contains("http://")
        || low.contains("https://")
        || low.contains("```")
        || text.lines().any(|l| {
            let t = l.trim();
            t.starts_with("- ") && t.contains(':')
        })
}

pub fn needs_text(text: &str) -> bool {
    carries_copy(text) || is_ack(text) || text.chars().count() > 1200
}

/// Ordered candidate TTS engines for `lang`. Ensures `engine()` matches `voice_plan("en")[0]`.
pub fn voice_plan(lang: &str, cfg: &TtsConfig) -> Vec<&'static str> {
    let has_remote = !cfg.base_url.trim().is_empty() && !cfg.api_key.trim().is_empty();
    let mut plan = Vec::new();
    if lang == "hi" {
        if has_remote {
            plan.push("remote");
        }
        plan.push("espeak-ng");
    } else {
        if has_remote {
            plan.push("remote");
        }
        plan.push("espeak-ng");
    }
    plan
}

pub fn primary_engine(cfg: &TtsConfig) -> &'static str {
    voice_plan("en", cfg).first().copied().unwrap_or("none")
}

/// Policy matrix: returns whether the reply goes out as text, voice, or both.
pub fn policy(reply: &str, user_text: &str, user_sent_voice: bool) -> ReplyMode {
    let wanted = user_sent_voice || asks_for_voice(user_text);
    if !wanted {
        return ReplyMode::Text;
    }
    if is_ack(reply) {
        return ReplyMode::Text;
    }
    if needs_text(reply) {
        return ReplyMode::VoiceAndText;
    }
    ReplyMode::Voice
}

/// Keep letters, digits, basic punctuation, and Devanagari combining marks intact.
pub fn speakable(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        let is_deva = ('\u{0900}'..='\u{097f}').contains(&ch);
        if ch.is_alphanumeric()
            || is_deva
            || ch.is_whitespace()
            || matches!(ch, '.' | ',' | '!' | '?' | ';' | ':' | '\'' | '-' | '\u{0964}')
        {
            out.push(ch);
        } else if matches!(ch, '*' | '_' | '`' | '#' | '[' | ']') {
            // drop markdown syntax
        } else {
            out.push(' ');
        }
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Split spoken text into chunks bounded by `max_chars` and `max_notes`.
pub fn chunks(text: &str, max_chars: usize, max_notes: usize) -> Vec<String> {
    let clean = speakable(text);
    if clean.is_empty() {
        return Vec::new();
    }
    let limit = max_chars.max(80);
    let mut out = Vec::new();
    let mut cur = String::new();
    for word in clean.split_whitespace() {
        if cur.is_empty() {
            cur = word.to_string();
        } else if cur.chars().count() + 1 + word.chars().count() <= limit {
            cur.push(' ');
            cur.push_str(word);
        } else {
            out.push(std::mem::take(&mut cur));
            if out.len() >= max_notes.max(1) {
                return out;
            }
            cur = word.to_string();
        }
    }
    if !cur.is_empty() && out.len() < max_notes.max(1) {
        out.push(cur);
    }
    out
}

pub fn one_liner(text: &str) -> String {
    let clean = speakable(text);
    clean
        .split(['.', '!', '?', '\u{0964}'])
        .next()
        .unwrap_or(&clean)
        .trim()
        .chars()
        .take(180)
        .collect()
}

#[async_trait]
pub trait TtsTransport: Send + Sync {
    async fn post_speech(
        &self,
        url: &str,
        bearer_key: &str,
        model: &str,
        voice: &str,
        input: &str,
    ) -> Result<(u16, Vec<u8>), String>;
}

pub struct ReqwestTtsTransport {
    client: reqwest::Client,
}

impl ReqwestTtsTransport {
    pub fn new() -> Self {
        Self {
            client: reqwest::Client::builder()
                .timeout(Duration::from_secs(30))
                .build()
                .unwrap_or_else(|_| reqwest::Client::new()),
        }
    }
}

impl Default for ReqwestTtsTransport {
    fn default() -> Self {
        Self::new()
    }
}

#[async_trait]
impl TtsTransport for ReqwestTtsTransport {
    async fn post_speech(
        &self,
        url: &str,
        bearer_key: &str,
        model: &str,
        voice: &str,
        input: &str,
    ) -> Result<(u16, Vec<u8>), String> {
        let payload = json!({
            "model": model,
            "voice": voice,
            "input": input,
            "response_format": "opus"
        });
        let resp = self
            .client
            .post(url)
            .header("Authorization", format!("Bearer {bearer_key}"))
            .json(&payload)
            .send()
            .await
            .map_err(|e| e.to_string())?;
        let status = resp.status().as_u16();
        let bytes = resp.bytes().await.map_err(|e| e.to_string())?.to_vec();
        Ok((status, bytes))
    }
}

pub async fn synthesize(
    cfg: &TtsConfig,
    transport: &dyn TtsTransport,
    text: &str,
    voice: &str,
) -> Result<Vec<u8>, String> {
    let spoken = speakable(text);
    if spoken.is_empty() {
        return Err("nothing speakable to synthesize".to_string());
    }
    if cfg.base_url.trim().is_empty() || cfg.api_key.trim().is_empty() {
        return Err("no TTS endpoint/key configured".to_string());
    }
    let url = format!("{}/audio/speech", cfg.base_url.trim_end_matches('/'));
    let (status, bytes) = transport
        .post_speech(&url, &cfg.api_key, &cfg.model, voice, &spoken)
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("TTS endpoint returned HTTP {status}"));
    }
    if bytes.is_empty() {
        return Err("TTS endpoint returned empty audio".to_string());
    }
    Ok(bytes)
}

/// Optional local `opusenc`/`ffmpeg` conversion helper (checked by PATH only).
pub async fn convert_to_ogg_opus(src: &Path, dst: &Path) -> Result<(), String> {
    let status = tokio::process::Command::new("ffmpeg")
        .args(["-y", "-i"])
        .arg(src)
        .args(["-c:a", "libopus", "-b:a", "24k"])
        .arg(dst)
        .status()
        .await
        .map_err(|e| format!("ffmpeg unavailable: {e}"))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!("ffmpeg exited with status {status}"))
    }
}
