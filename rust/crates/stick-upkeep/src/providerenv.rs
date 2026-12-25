//! API keys for model providers, mirroring `backend/stick/providerenv.py`.
//!
//! Keys are write-only in `listing()` (set/unset + masked hint, never values),
//! persisted to `<data_dir>/provider_env.json` with mode `0600`, marked under
//! `_rotated` so app-rotated values outrank stale deploy env vars on restart,
//! and registered into both `stick_safety::redact` and `stick_core::redact`.

#![deny(unsafe_code)]

use regex::Regex;
use serde_json::{json, Map, Value};
use std::collections::HashSet;
use std::env;
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use stick_core::atomicwrite::atomic_write_bytes_mode;

/// `(env_var, label, group)` catalog mirroring `providerenv.py::CATALOG`.
pub const CATALOG: &[(&str, &str, &str)] = &[
    ("OPENROUTER_API_KEY", "OpenRouter", "Aggregators"),
    ("NVIDIA_API_KEY", "NVIDIA NIM", "Aggregators"),
    ("ANTHROPIC_API_KEY", "Anthropic", "Major labs"),
    ("OPENAI_API_KEY", "OpenAI", "Major labs"),
    ("GEMINI_API_KEY", "Google Gemini", "Major labs"),
    ("GOOGLE_API_KEY", "Google AI Studio", "Major labs"),
    ("XAI_API_KEY", "xAI", "Major labs"),
    ("MISTRAL_API_KEY", "Mistral", "Major labs"),
    ("DEEPSEEK_API_KEY", "DeepSeek", "Major labs"),
    ("GROQ_API_KEY", "Groq", "Inference"),
    ("AMD_API_KEY", "AMD Radeon Cloud", "Inference"),
    ("TOGETHER_API_KEY", "Together AI", "Inference"),
    ("FIREWORKS_API_KEY", "Fireworks", "Inference"),
    ("CEREBRAS_API_KEY", "Cerebras", "Inference"),
    ("HF_TOKEN", "Hugging Face", "Inference"),
    ("ZAI_API_KEY", "Z.AI", "Other"),
    ("MOONSHOT_API_KEY", "Moonshot", "Other"),
    ("MINIMAX_API_KEY", "MiniMax", "Other"),
    ("PERPLEXITY_API_KEY", "Perplexity", "Other"),
];

/// `(env_var, provider_slug, base_url)` mirroring `providerenv.py::ENDPOINTS`.
pub const ENDPOINTS: &[(&str, &str, &str)] = &[
    ("OPENROUTER_API_KEY", "openrouter", "https://openrouter.ai/api/v1"),
    ("NVIDIA_API_KEY", "nvidia", "https://integrate.api.nvidia.com/v1"),
    ("ANTHROPIC_API_KEY", "anthropic", "https://api.anthropic.com/v1"),
    ("OPENAI_API_KEY", "openai", "https://api.openai.com/v1"),
    (
        "GEMINI_API_KEY",
        "gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    ),
    (
        "GOOGLE_API_KEY",
        "google",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    ),
    ("XAI_API_KEY", "xai", "https://api.x.ai/v1"),
    ("MISTRAL_API_KEY", "mistral", "https://api.mistral.ai/v1"),
    ("DEEPSEEK_API_KEY", "deepseek", "https://api.deepseek.com/v1"),
    ("GROQ_API_KEY", "groq", "https://api.groq.com/openai/v1"),
    ("AMD_API_KEY", "amd", "https://developer.amd.com.cn/radeon/api/v1"),
    ("TOGETHER_API_KEY", "together", "https://api.together.xyz/v1"),
    ("FIREWORKS_API_KEY", "fireworks", "https://api.fireworks.ai/inference/v1"),
    ("CEREBRAS_API_KEY", "cerebras", "https://api.cerebras.ai/v1"),
    ("HF_TOKEN", "huggingface", "https://router.huggingface.co/v1"),
    ("ZAI_API_KEY", "zai", "https://api.z.ai/api/paas/v4"),
    ("MOONSHOT_API_KEY", "moonshot", "https://api.moonshot.ai/v1"),
    ("MINIMAX_API_KEY", "minimax", "https://api.minimax.io/v1"),
    ("PERPLEXITY_API_KEY", "perplexity", "https://api.perplexity.ai"),
];

const ROTATED_KEY: &str = "_rotated";

fn env_name_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Z][A-Z0-9_]{2,63}$").unwrap())
}

fn suffix_digits_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"_\d+$").unwrap())
}

pub fn endpoint_for(env_name: &str) -> Option<(&'static str, &'static str)> {
    ENDPOINTS
        .iter()
        .find(|(k, _, _)| *k == env_name)
        .map(|(_, slug, url)| (*slug, *url))
}

/// Non-bearer auth metadata mirroring `providerenv.py::ENDPOINT_AUTH`.
pub fn endpoint_auth(env_name: &str) -> Option<(&'static str, &'static [(&'static str, &'static str)])> {
    if env_name == "ANTHROPIC_API_KEY" {
        Some(("x_api_key", &[("anthropic-version", "2023-06-01")]))
    } else {
        None
    }
}

fn catalog_label(env_name: &str) -> Option<&'static str> {
    CATALOG
        .iter()
        .find(|(k, _, _)| *k == env_name)
        .map(|(_, label, _)| *label)
}

fn is_catalog_name(env_name: &str) -> bool {
    CATALOG.iter().any(|(k, _, _)| *k == env_name)
}

/// Display label for a provider entry (e.g. `nim-main` + `NVIDIA_API_KEY` ->
/// `"NVIDIA NIM · main"`).
pub fn label_for(name: &str, env_name: &str) -> String {
    let stripped = suffix_digits_re().replace(env_name, "");
    let brand = catalog_label(env_name).or_else(|| catalog_label(stripped.as_ref()));
    let Some(brand) = brand else {
        return name.to_string();
    };
    if name.starts_with("key-") || !name.contains('-') {
        return brand.to_string();
    }
    let rest = name
        .split_once('-')
        .map(|(_, r)| r.replace('-', " ").trim().to_string())
        .unwrap_or_default();
    if rest.is_empty() {
        brand.to_string()
    } else {
        format!("{brand} \u{00b7} {rest}")
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProviderEnvError {
    pub status: u16,
    pub msg: String,
}

impl ProviderEnvError {
    pub fn new(status: u16, msg: impl Into<String>) -> Self {
        Self {
            status,
            msg: msg.into(),
        }
    }
}

impl fmt::Display for ProviderEnvError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.msg)
    }
}

impl std::error::Error for ProviderEnvError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProviderEnvRow {
    pub env: String,
    pub label: String,
    pub group: String,
    pub set: bool,
    pub hint: String,
    pub source: String,
}

/// At most 8 chars: bullets only. Longer: `first4...last4`.
pub fn mask(v: &str) -> String {
    if v.is_empty() {
        return String::new();
    }
    let chars: Vec<char> = v.chars().collect();
    if chars.len() <= 8 {
        return std::iter::repeat('\u{2022}').take(chars.len()).collect();
    }
    let head: String = chars[..4].iter().collect();
    let tail: String = chars[chars.len() - 4..].iter().collect();
    format!("{head}...{tail}")
}

fn register_both(secret: &str) {
    stick_safety::redact::register_secret(secret);
    stick_core::redact::register_secret(secret);
}

pub struct ProviderEnv {
    path: PathBuf,
    extra: HashSet<String>,
}

impl ProviderEnv {
    pub fn new(data_dir: impl AsRef<Path>, extra_names: impl IntoIterator<Item = String>) -> Self {
        let extra = extra_names
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect();
        Self {
            path: data_dir.as_ref().join("provider_env.json"),
            extra,
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    fn load_map(&self) -> Map<String, Value> {
        fs::read_to_string(&self.path)
            .ok()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default()
    }

    fn rotated_set(map: &Map<String, Value>) -> HashSet<String> {
        map.get(ROTATED_KEY)
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect()
            })
            .unwrap_or_default()
    }

    fn save_map(&self, map: &Map<String, Value>) -> std::io::Result<()> {
        let body = serde_json::to_vec(&Value::Object(map.clone()))
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        atomic_write_bytes_mode(&self.path, &body, Some(0o600))
    }

    /// Load saved keys into the process env and register every visible key for
    /// redaction. App-rotated keys beat stale deploy environment variables.
    pub fn load_into_env(&self) {
        let saved = self.load_map();
        let rotated = Self::rotated_set(&saved);
        for (k, v) in &saved {
            if k.starts_with('_') {
                continue;
            }
            let Some(s) = v.as_str() else { continue };
            if s.is_empty() {
                continue;
            }
            register_both(s);
            let cur_empty = env::var(k).map(|val| val.is_empty()).unwrap_or(true);
            if rotated.contains(k) || cur_empty {
                env::set_var(k, s);
            }
        }
        let mut names: HashSet<String> = rotated;
        for (n, _, _) in CATALOG {
            names.insert((*n).to_string());
        }
        for n in &self.extra {
            names.insert(n.clone());
        }
        for k in names {
            if let Ok(v) = env::var(&k) {
                if !v.is_empty() {
                    register_both(&v);
                }
            }
        }
    }

    pub fn listing(&self) -> Vec<ProviderEnvRow> {
        let saved = self.load_map();
        let mut rows = Vec::new();
        let mut known: Vec<(String, String, String)> = CATALOG
            .iter()
            .map(|(n, l, g)| ((*n).to_string(), (*l).to_string(), (*g).to_string()))
            .collect();
        let mut extras: Vec<String> = self
            .extra
            .iter()
            .filter(|n| !is_catalog_name(n))
            .cloned()
            .collect();
        extras.sort();
        for n in extras {
            known.push((n.clone(), n, "From config".to_string()));
        }
        for (n, label, group) in known {
            let env_val = env::var(&n).ok().filter(|s| !s.is_empty());
            let saved_val = saved
                .get(&n)
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .map(ToString::to_string);
            let v = env_val.or_else(|| saved_val.clone()).unwrap_or_default();
            let source = if saved_val.is_some() {
                "app"
            } else if !v.is_empty() {
                "environment"
            } else {
                ""
            };
            rows.push(ProviderEnvRow {
                env: n,
                label,
                group,
                set: !v.is_empty(),
                hint: mask(&v),
                source: source.to_string(),
            });
        }
        rows
    }

    fn check_name(&self, name: &str) -> Result<String, ProviderEnvError> {
        if !env_name_re().is_match(name) {
            return Err(ProviderEnvError::new(400, "env must be an upper case name"));
        }
        if !is_catalog_name(name) && !self.extra.contains(name) {
            return Err(ProviderEnvError::new(404, "unknown provider key"));
        }
        Ok(name.to_string())
    }

    pub fn set(&self, name: &str, value: &str) -> Result<Value, ProviderEnvError> {
        let name = self.check_name(name)?;
        let trimmed = value.trim();
        let nchars = trimmed.chars().count();
        if trimmed.is_empty() {
            return Err(ProviderEnvError::new(400, "value is the key text"));
        }
        if !(8..=512).contains(&nchars) || trimmed.chars().any(char::is_whitespace) {
            return Err(ProviderEnvError::new(400, "that does not look like an API key"));
        }
        let mut map = self.load_map();
        let old = map
            .get(&name)
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(ToString::to_string)
            .or_else(|| env::var(&name).ok().filter(|s| !s.is_empty()));
        map.insert(name.clone(), Value::String(trimmed.to_string()));
        let mut rot = Self::rotated_set(&map);
        rot.insert(name.clone());
        let mut rot_vec: Vec<String> = rot.into_iter().collect();
        rot_vec.sort();
        map.insert(
            ROTATED_KEY.to_string(),
            Value::Array(rot_vec.into_iter().map(Value::String).collect()),
        );
        self.save_map(&map)
            .map_err(|e| ProviderEnvError::new(500, e.to_string()))?;
        if let Some(old_val) = old {
            if old_val != trimmed {
                // Keep replaced credentials scrubbed from stale logs/rows.
                register_both(&old_val);
            }
        }
        register_both(trimmed);
        env::set_var(&name, trimmed);
        Ok(json!({
            "env": name,
            "set": true,
            "hint": mask(trimmed),
        }))
    }

    pub fn rotate(&self, name: &str, value: &str) -> Result<Value, ProviderEnvError> {
        self.set(name, value)
    }

    pub fn delete(&self, name: &str) -> Result<Value, ProviderEnvError> {
        let name = self.check_name(name)?;
        let mut map = self.load_map();
        let old = map
            .remove(&name)
            .and_then(|v| v.as_str().map(ToString::to_string));
        self.save_map(&map)
            .map_err(|e| ProviderEnvError::new(500, e.to_string()))?;
        if let Some(old_val) = old {
            // stick_core::redact intentionally keeps literals registered.
            stick_safety::redact::forget_secret(&old_val);
            if env::var(&name).ok().as_deref() == Some(old_val.as_str()) {
                env::remove_var(&name);
            }
        }
        let cur = env::var(&name).unwrap_or_default();
        Ok(json!({
            "env": name,
            "set": !cur.is_empty(),
            "hint": mask(&cur),
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = env::temp_dir().join(format!(
            "stick-providerenv-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn label_mask_and_rotated_precedence() {
        assert_eq!(label_for("nim-main", "NVIDIA_API_KEY"), "NVIDIA NIM \u{00b7} main");
        assert_eq!(label_for("key-openrouter", "OPENROUTER_API_KEY"), "OpenRouter");
        assert_eq!(label_for("custom-x", "UNKNOWN_ENV"), "custom-x");
        assert_eq!(mask(""), "");
        assert_eq!(mask("short"), "\u{2022}\u{2022}\u{2022}\u{2022}\u{2022}");
        assert_eq!(mask("sk-1234567890abcd"), "sk-1...abcd");
        assert_eq!(endpoint_auth("ANTHROPIC_API_KEY").unwrap().0, "x_api_key");

        let dir = temp_dir("rot");
        let custom_env = format!("STICK_UPKEEP_TEST_KEY_{}", std::process::id());
        let pe = ProviderEnv::new(&dir, [custom_env.clone()]);
        assert_eq!(pe.set("badname", "123456789").unwrap_err().status, 400);
        assert_eq!(pe.set("NO_SUCH_KEY", "123456789").unwrap_err().status, 404);
        assert_eq!(pe.set(&custom_env, "tiny").unwrap_err().status, 400);

        env::set_var(&custom_env, "stale-deploy-key-0001");
        let saved = pe.set(&custom_env, "fresh-rotated-key-9999").unwrap();
        assert_eq!(saved["set"], true);
        assert_eq!(saved["hint"], "fres...9999");

        // Simulate restart with stale deploy env still set.
        env::set_var(&custom_env, "stale-deploy-key-0001");
        pe.load_into_env();
        assert_eq!(env::var(&custom_env).unwrap(), "fresh-rotated-key-9999");

        // Secret value never leaks in listing and is scrubbed by both redactors.
        let rows = pe.listing();
        let row = rows.iter().find(|r| r.env == custom_env).unwrap();
        assert_eq!(row.source, "app");
        assert_eq!(row.hint, "fres...9999");
        assert_eq!(
            stick_core::redact::redact_literals("leak fresh-rotated-key-9999"),
            "leak [redacted]"
        );
        assert_eq!(
            stick_safety::redact::redact("leak fresh-rotated-key-9999"),
            "leak [redacted]"
        );

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(pe.path()).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }

        let _ = pe.delete(&custom_env).unwrap();
        env::remove_var(&custom_env);
        let _ = fs::remove_dir_all(&dir);
    }
}
