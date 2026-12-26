//! Drop-in `config.yaml` (and JSON config) loader and validator matching
//! `backend/stick/config.py`. Secrets come from env vars or token files, never
//! hardcoded in config.

use crate::env::{EnvSource, OsEnv};
use crate::redact::register_secret;
use serde_json::Value;
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum ConfigError {
    #[error("failed to read config {path}: {source}")]
    Io {
        path: String,
        source: std::io::Error,
    },
    #[error("failed to parse config: {0}")]
    Parse(String),
    #[error("bad config: {0}")]
    Invalid(String),
}

#[derive(Debug, Clone, PartialEq)]
pub struct ProviderConfig {
    pub name: String,
    pub base_url: String,
    pub api_key_env: String,
    pub model: String,
    pub max_tokens: u32,
    pub vision: bool,
    pub cooldown_429: u64,
    pub cooldown_5xx: u64,
    pub timeout: u64,
    pub first_byte_timeout: u64,
    pub light: bool,
    pub rpm: u32,
    pub tpm: u32,
    pub rpd: u32,
    pub tpd: u32,
    pub price_in: f64,
    pub price_out: f64,
    pub price_from_catalog: bool,
    pub keyless: bool,
    pub context: usize,
    pub max_inflight: usize,
    pub account: String,
    pub enabled: bool,
    pub reasoning_levels: Vec<String>,
    pub catalog: bool,
    pub auth_style: String,
    pub extra_headers: BTreeMap<String, String>,
    pub models: Vec<String>,
}

impl ProviderConfig {
    pub fn api_key(&self, env_overrides: &BTreeMap<String, String>, env: &dyn EnvSource) -> String {
        if self.keyless || self.api_key_env.is_empty() {
            return String::new();
        }
        if let Some(v) = env.get(&self.api_key_env) {
            if !v.is_empty() {
                return v;
            }
        }
        env_overrides
            .get(&self.api_key_env)
            .cloned()
            .unwrap_or_default()
    }

    pub fn auth_headers(
        &self,
        env_overrides: &BTreeMap<String, String>,
        env: &dyn EnvSource,
    ) -> Vec<(String, String)> {
        let mut headers: Vec<(String, String)> = Vec::new();
        let style = self.auth_style.trim().to_ascii_lowercase();
        let key = self.api_key(env_overrides, env);
        if !key.is_empty() && style != "none" {
            match style.as_str() {
                "x_api_key" => headers.push(("x-api-key".to_string(), key)),
                "api_key" => headers.push(("api-key".to_string(), key)),
                _ => headers.push(("Authorization".to_string(), format!("Bearer {key}"))),
            }
        }
        for (k, v) in &self.extra_headers {
            headers.push((k.clone(), v.clone()));
        }
        headers
    }

    pub fn has_usable_credential(
        &self,
        env_overrides: &BTreeMap<String, String>,
        env: &dyn EnvSource,
    ) -> bool {
        self.keyless || !self.api_key(env_overrides, env).is_empty()
    }
}

/// One configured home device as (id, the name he gave it). A malformed entry
/// is skipped rather than guessed at.
fn home_entity(item: &Value) -> Option<(String, String)> {
    let id = match item {
        Value::String(id) => id.as_str(),
        _ => item.get("id").or_else(|| item.get("entity_id")).and_then(Value::as_str)?,
    }
    .trim()
    .to_ascii_lowercase();
    let (domain, object) = id.split_once('.')?;
    let plain = |s: &str| !s.is_empty() && s.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_');
    if !plain(domain) || !plain(object) {
        return None;
    }
    let name = item.get("name").and_then(Value::as_str).unwrap_or("").trim();
    let name = if name.is_empty() { object.replace('_', " ") } else { name.to_string() };
    Some((id.clone(), name))
}

#[derive(Debug, Clone)]
pub struct Config {
    pub deployment: String,
    pub telegram_on: bool,
    pub telegram_token_env: String,
    pub telegram_token_file: String,
    pub telegram_unknown_senders: String,
    pub allowed_users: Vec<i64>,
    pub whatsapp_on: bool,
    pub whatsapp_allowed: Vec<String>,
    /// Loopback only: a TLS proxy stands in front.
    pub whatsapp_host: String,
    pub whatsapp_port: u16,
    pub whatsapp_path: String,
    /// His home hub (Home Assistant's REST API). Off unless all three are set;
    /// the entity list is the whole of what can be reached.
    /// Where inbound hooks listen (only with `STICK_HOOK_SECRET` set).
    pub hook_host: String,
    pub hook_port: u16,
    /// Read-only tools lent to another agent program, and where.
    pub mcp_server_tools: Vec<String>,
    pub mcp_server_port: u16,
    pub otlp_endpoint: String,
    pub home_base_url: String,
    pub home_token_env: String,
    pub home_entities: Vec<(String, String)>,
    pub app_api: bool,
    pub app_port: u16,
    pub app_dashboard: bool,
    pub owner_name: String,
    pub goal_max_steps: usize,
    pub goal_max_minutes: u64,
    pub providers: Vec<ProviderConfig>,
    /// Effort a front turn asks for, when the provider lists it.
    pub front_reasoning_default: String,
    pub data_dir: PathBuf,
    pub max_workers: usize,
    pub front_max_steps: usize,
    pub worker_max_steps: usize,
    pub history_messages: usize,
    pub front_timeout: u64,
    pub worker_timeout: u64,
    pub shell_timeout: u64,
    pub quiet_start: u8,
    pub quiet_end: u8,
    pub timezone: String,
    pub heartbeat_minutes: u64,
    pub selfmon_minutes: u64,
    pub budget_minutes: u64,
    pub brief_enabled: bool,
    /// Save durable facts from his messages without being asked.
    pub auto_memory: bool,
    pub brief_hour: u8,
    pub brief_minute: u8,
    pub mem_pause_percent: u8,
    pub mem_resume_percent: u8,
    pub disk_warn_percent: u8,
    pub jobs_poll_s: u64,
    /// How long an approval card stays good.
    pub approval_ttl_minutes: u64,
    pub reminder_poll_s: u64,
    pub daily_fire_cap: u32,
    pub key_setaside_after: u32,
    pub shell_sandbox_required: bool,
    pub shell_sandbox: bool,
    pub shell_network_unsandboxed: bool,
    pub shell_mem_mb: u64,
    pub unconfined_refuse: bool,
    pub deny_paths: Vec<String>,
    pub net_allow: Vec<String>,
    pub net_deny: Vec<String>,
    pub tool_deny: Vec<String>,
    pub public_base_url: String,
    pub approval_mode: String,
    // Phase 6: web search, browser, voice, and MCP config paths (all optional).
    pub search_chain: Vec<String>,
    pub search_results_max: usize,
    pub search_keenable_url: String,
    pub search_searxng_url: String,
    pub browser_enabled: bool,
    pub browser_endpoint: String,
    pub browser_max_contexts: usize,
    pub asr_engine: String,
    pub asr_language: String,
    pub asr_prompt: String,
    pub voice_max_mb: u64,
    pub voice_max_seconds: u64,
    pub tts_base_url: String,
    pub tts_key_env: String,
    pub tts_model: String,
    pub speech_chunk_chars: usize,
    pub speech_max_notes: usize,
    pub mcp_config_path: String,
    pub loaded_from: Option<PathBuf>,
    /// Secrets carried in JSON config `env:` maps, registered with redactor.
    pub env_overrides: BTreeMap<String, String>,
}

impl Config {
    /// Secure forms, reveals and file links are pages the app API serves. With
    /// it off a link would open nothing, so none is offered. True when an
    /// address he set is being ignored.
    pub fn drop_unserved_links(&mut self) -> bool {
        if self.app_api || self.public_base_url.is_empty() {
            return false;
        }
        self.public_base_url.clear();
        true
    }

    pub fn load(path: impl AsRef<Path>) -> Result<Self, ConfigError> {
        Self::load_with_env(path, &OsEnv)
    }

    pub fn load_with_env(
        path: impl AsRef<Path>,
        env: &dyn EnvSource,
    ) -> Result<Self, ConfigError> {
        let p = path.as_ref();
        let text = fs::read_to_string(p).map_err(|source| ConfigError::Io {
            path: p.display().to_string(),
            source,
        })?;
        let is_json = p
            .extension()
            .and_then(|e| e.to_str())
            .map(|e| e.eq_ignore_ascii_case("json"))
            .unwrap_or(false)
            || text.trim_start().starts_with('{');
        let abs_path = fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf());
        let mut cfg = Self::parse_str(&text, is_json, env)?;
        cfg.loaded_from = Some(abs_path);
        // With no id in the config or the environment, the owner is whoever
        // paired with the code from this server.
        if cfg.allowed_users.is_empty() {
            cfg.allowed_users.extend(load_owner(&cfg.data_dir));
        }
        Ok(cfg)
    }

    pub fn parse_str(
        text: &str,
        is_json: bool,
        env: &dyn EnvSource,
    ) -> Result<Self, ConfigError> {
        let raw_val: Value = if is_json {
            serde_json::from_str(text).map_err(|e| ConfigError::Parse(e.to_string()))?
        } else {
            let y: serde_yaml::Value =
                serde_yaml::from_str(text).map_err(|e| ConfigError::Parse(e.to_string()))?;
            serde_json::to_value(y).map_err(|e| ConfigError::Parse(e.to_string()))?
        };
        let raw = raw_val;
        let obj = raw
            .as_object()
            .ok_or_else(|| ConfigError::Invalid("config root must be a mapping".to_string()))?;

        let mut env_overrides = BTreeMap::new();
        if let Some(env_map) = obj.get("env").and_then(Value::as_object) {
            for (k, v) in env_map {
                if let Some(s) = v.as_str() {
                    if !s.is_empty() {
                        register_secret(s);
                        env_overrides.insert(k.clone(), s.to_string());
                    }
                }
            }
        }

        let tg = obj.get("telegram").and_then(Value::as_object);
        let wa = obj.get("whatsapp").and_then(Value::as_object);
        let services = obj.get("services").and_then(Value::as_object);
        let limits = obj.get("limits").and_then(Value::as_object);
        let paths = obj.get("paths").and_then(Value::as_object);
        let net = obj.get("net").and_then(Value::as_object);
        let tools_cfg = obj.get("tools").and_then(Value::as_object);

        let raw_providers = obj
            .get("providers")
            .and_then(Value::as_array)
            .ok_or_else(|| ConfigError::Invalid("no providers configured".to_string()))?;
        let providers = expand_provider_keys(raw_providers)?;

        // Register any provider key visible in the environment for redaction.
        for p in &providers {
            let k = p.api_key(&env_overrides, env);
            if !k.is_empty() {
                register_secret(&k);
            }
        }

        let telegram_token_env = tg
            .and_then(|m| m.get("token_env"))
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or("STICK_TG_TOKEN")
            .to_string();

        let telegram_token_file = tg
            .and_then(|m| m.get("token_file"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();

        let telegram_on = tg
            .and_then(|m| m.get("enabled"))
            .map(|v| flag_value(v, false))
            .unwrap_or(false)
            || env
                .get("STICK_TG_ENABLED")
                .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
                .unwrap_or(false);

        let telegram_unknown_senders = tg
            .and_then(|m| m.get("unknown_senders"))
            .and_then(Value::as_str)
            .unwrap_or("silent")
            .trim()
            .to_ascii_lowercase();

        let allowed_users = parse_allowed_users(tg, env);

        let whatsapp_on = wa
            .and_then(|m| m.get("enabled"))
            .map(|v| flag_value(v, false))
            .unwrap_or(false)
            || env
                .get("STICK_WA_ENABLED")
                .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
                .unwrap_or(false);

        let app_api = services
            .and_then(|m| m.get("app_api"))
            .map(|v| flag_value(v, false))
            .unwrap_or(false);
        let app_port_raw = services
            .and_then(|m| m.get("app_port"))
            .map(|_| get_u64(services.unwrap(), "app_port", 8787))
            .unwrap_or(8787);
        let app_port = if app_port_raw <= 65535 {
            app_port_raw as u16
        } else {
            8787
        };
        let app_dashboard = services
            .and_then(|m| m.get("app_dashboard"))
            .map(|v| flag_value(v, false))
            .unwrap_or(false);
        let owner_name = get_str(obj, "name", "");
        let goal_max_steps = get_u64(obj, "goal_max_steps", 40).max(1) as usize;
        let goal_max_minutes = get_u64(obj, "goal_max_minutes", 180).max(1);

        let data_raw = paths
            .and_then(|m| m.get("data"))
            .and_then(Value::as_str)
            .unwrap_or("./data");
        let data_dir = absolutize(Path::new(data_raw));

        let mut shell_sandbox_required = limits
            .and_then(|m| m.get("shell_sandbox_required"))
            .map(|v| flag_value(v, false))
            .unwrap_or(false);
        if let Some(req) = env.get("STICK_REQUIRE_SANDBOX") {
            let w = req.trim().to_ascii_lowercase();
            if !w.is_empty() {
                shell_sandbox_required = matches!(w.as_str(), "1" | "true" | "yes" | "on");
            }
        }

        let approval_mode = match obj.get("approval_mode").and_then(Value::as_str) {
            Some(m @ ("smart" | "manual" | "off")) => m.to_string(),
            _ => "smart".to_string(),
        };

        let str_list = |map: Option<&serde_json::Map<String, Value>>, key: &str| -> Vec<String> {
            map.and_then(|m| m.get(key))
                .and_then(Value::as_array)
                .map(|a| {
                    a.iter()
                        .filter_map(Value::as_str)
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect()
                })
                .unwrap_or_default()
        };
        let shell_sandbox = limits
            .and_then(|m| m.get("shell_sandbox"))
            .map(|v| flag_value(v, true))
            .unwrap_or(true);
        let shell_network_unsandboxed = limits
            .and_then(|m| m.get("shell_network_unsandboxed"))
            .map(|v| flag_value(v, false))
            .unwrap_or(false);
        let shell_mem_mb = limits.map(|m| get_u64(m, "shell_mem_mb", 512)).unwrap_or(512);
        let unconfined_refuse = limits
            .and_then(|m| m.get("unconfined_refuse"))
            .map(|v| flag_value(v, true))
            .unwrap_or(true);
        let deny_paths = str_list(paths, "deny");
        let net_allow = str_list(net, "allow");
        let net_deny = str_list(net, "deny");
        let tool_deny = str_list(
            tools_cfg.and_then(|t| t.get("policy")).and_then(Value::as_object),
            "deny",
        );
        let public_base_url = obj
            .get("public_base_url")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .trim_end_matches('/')
            .to_string();

        let search_cfg = obj.get("search").and_then(Value::as_object);
        let browser_cfg = obj.get("browser").and_then(Value::as_object);
        let voice_cfg = obj.get("voice").and_then(Value::as_object);
        let mcp_cfg = obj.get("mcp").and_then(Value::as_object);
        let search_chain_raw = str_list(search_cfg, "chain");
        let search_chain = if search_chain_raw.is_empty() {
            vec!["ddgs".to_string(), "keenable".to_string()]
        } else {
            search_chain_raw
        };
        let search_results_max = search_cfg
            .map(|m| get_u64(m, "results_max", 6))
            .unwrap_or(6)
            .clamp(1, 20) as usize;
        let search_keenable_url = search_cfg
            .map(|m| get_str(m, "keenable_url", ""))
            .unwrap_or_default();
        let search_searxng_url = search_cfg
            .map(|m| get_str(m, "searxng_url", ""))
            .unwrap_or_default();
        let browser_enabled = services
            .and_then(|m| m.get("browser"))
            .or_else(|| browser_cfg.and_then(|m| m.get("enabled")))
            .map(|v| flag_value(v, false))
            .unwrap_or(false);
        let browser_endpoint = browser_cfg
            .map(|m| get_str(m, "endpoint", ""))
            .unwrap_or_default();
        let browser_max_contexts = browser_cfg
            .map(|m| get_u64(m, "max_contexts", 2))
            .unwrap_or(2) as usize;
        let asr_engine = voice_cfg
            .map(|m| get_str(m, "asr_engine", ""))
            .unwrap_or_default();
        let asr_language = voice_cfg
            .map(|m| get_str(m, "asr_language", ""))
            .unwrap_or_default();
        let asr_prompt = voice_cfg
            .map(|m| get_str(m, "asr_prompt", ""))
            .unwrap_or_default();
        let voice_max_mb = voice_cfg
            .map(|m| get_u64(m, "max_mb", 25))
            .unwrap_or(25)
            .max(1);
        let voice_max_seconds = voice_cfg
            .map(|m| get_u64(m, "max_seconds", 1800))
            .unwrap_or(1800)
            .max(10);
        let tts_base_url = voice_cfg
            .map(|m| get_str(m, "tts_base_url", ""))
            .unwrap_or_default();
        let tts_key_env = voice_cfg
            .map(|m| get_str(m, "tts_key_env", ""))
            .unwrap_or_default();
        let tts_model = voice_cfg
            .map(|m| get_str(m, "tts_model", ""))
            .unwrap_or_default();
        let speech_chunk_chars = voice_cfg
            .map(|m| get_u64(m, "speech_chunk_chars", 600))
            .unwrap_or(600)
            .max(120) as usize;
        let speech_max_notes = voice_cfg
            .map(|m| get_u64(m, "speech_max_notes", 3))
            .unwrap_or(3)
            .clamp(1, 10) as usize;
        let mcp_config_path = services
            .and_then(|m| m.get("mcp_config"))
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToString::to_string)
            .or_else(|| mcp_cfg.map(|m| get_str(m, "config", "")))
            .unwrap_or_default();

        let cfg = Self {
            deployment: get_str(obj, "deployment", ""),
            telegram_on,
            telegram_token_env,
            telegram_token_file,
            telegram_unknown_senders,
            allowed_users,
            whatsapp_on,
            whatsapp_allowed: wa
                .and_then(|m| m.get("allowed_numbers"))
                .and_then(Value::as_array)
                .map(|list| {
                    list.iter()
                        .map(|v| v.as_str().map_or_else(|| v.to_string(), str::to_string))
                        .collect()
                })
                .unwrap_or_default(),
            hook_host: obj
                .get("hook")
                .and_then(|h| h.get("host"))
                .and_then(Value::as_str)
                .unwrap_or("127.0.0.1")
                .to_string(),
            hook_port: obj
                .get("hook")
                .and_then(|h| h.get("port"))
                .and_then(Value::as_u64)
                .and_then(|p| u16::try_from(p).ok())
                .unwrap_or(8791),
            mcp_server_tools: obj
                .get("mcp_server")
                .and_then(|m| m.get("tools"))
                .and_then(Value::as_array)
                .map(|list| list.iter().filter_map(Value::as_str).map(str::to_string).collect())
                .unwrap_or_default(),
            mcp_server_port: obj
                .get("mcp_server")
                .and_then(|m| m.get("port"))
                .and_then(Value::as_u64)
                .and_then(|p| u16::try_from(p).ok())
                .unwrap_or(8792),
            otlp_endpoint: obj
                .get("telemetry")
                .and_then(|m| m.get("otlp_endpoint"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string(),
            home_base_url: obj
                .get("home")
                .and_then(|h| h.get("base_url"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .trim_end_matches('/')
                .to_string(),
            home_token_env: obj
                .get("home")
                .and_then(|h| h.get("token_env"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string(),
            home_entities: obj
                .get("home")
                .and_then(|h| h.get("entities"))
                .and_then(Value::as_array)
                .map(|list| list.iter().filter_map(home_entity).collect())
                .unwrap_or_default(),
            whatsapp_host: wa
                .and_then(|m| m.get("host"))
                .and_then(Value::as_str)
                .unwrap_or("127.0.0.1")
                .to_string(),
            whatsapp_port: wa
                .and_then(|m| m.get("port"))
                .and_then(Value::as_u64)
                .and_then(|n| u16::try_from(n).ok())
                .filter(|n| *n > 0)
                .unwrap_or(8790),
            whatsapp_path: wa
                .and_then(|m| m.get("path"))
                .and_then(Value::as_str)
                .filter(|p| p.starts_with('/'))
                .unwrap_or("/webhook")
                .to_string(),
            app_api,
            app_port,
            app_dashboard,
            owner_name,
            goal_max_steps,
            goal_max_minutes,
            providers,
            front_reasoning_default: get_str(obj, "front_reasoning_default", "none"),
            data_dir,
            max_workers: limits.map(|m| get_u64(m, "workers", 4)).unwrap_or(4) as usize,
            front_max_steps: limits
                .map(|m| get_u64(m, "front_max_steps", 8))
                .unwrap_or(8) as usize,
            worker_max_steps: limits
                .map(|m| get_u64(m, "worker_max_steps", 25))
                .unwrap_or(25) as usize,
            history_messages: limits.map(|m| get_u64(m, "history", 60)).unwrap_or(60) as usize,
            front_timeout: get_u64(obj, "front_timeout", 240),
            worker_timeout: limits
                .map(|m| get_u64(m, "worker_timeout", 1800))
                .unwrap_or(1800),
            shell_timeout: limits
                .map(|m| get_u64(m, "shell_timeout", 120))
                .unwrap_or(120),
            quiet_start: get_u64(obj, "quiet_start", 23) as u8,
            quiet_end: get_u64(obj, "quiet_end", 7) as u8,
            timezone: get_str(obj, "timezone", "Asia/Calcutta"),
            heartbeat_minutes: get_u64(obj, "heartbeat_minutes", 0),
            selfmon_minutes: get_u64(obj, "selfmon_minutes", 10),
            budget_minutes: get_u64(obj, "budget_minutes", 360),
            auto_memory: obj
                .get("auto_memory")
                .and_then(Value::as_bool)
                .unwrap_or(true),
            brief_enabled: obj
                .get("brief_enabled")
                .map(|v| flag_value(v, true))
                .unwrap_or(true),
            brief_hour: get_u64(obj, "brief_hour", 8) as u8,
            brief_minute: get_u64(obj, "brief_minute", 0) as u8,
            mem_pause_percent: get_u64(obj, "mem_pause_percent", 85) as u8,
            mem_resume_percent: get_u64(obj, "mem_resume_percent", 70) as u8,
            disk_warn_percent: get_u64(obj, "disk_warn_percent", 85) as u8,
            jobs_poll_s: get_u64(obj, "jobs_poll_s", 60),
            approval_ttl_minutes: get_u64(obj, "approval_ttl_minutes", 30).max(1),
            reminder_poll_s: get_u64(obj, "reminder_poll", 20),
            daily_fire_cap: get_u64(obj, "daily_fire_cap", 20) as u32,
            key_setaside_after: get_u64(obj, "key_setaside_after", 3) as u32,
            shell_sandbox_required,
            shell_sandbox,
            shell_network_unsandboxed,
            shell_mem_mb,
            unconfined_refuse,
            deny_paths,
            net_allow,
            net_deny,
            tool_deny,
            public_base_url,
            approval_mode,
            search_chain,
            search_results_max,
            search_keenable_url,
            search_searxng_url,
            browser_enabled,
            browser_endpoint,
            browser_max_contexts,
            asr_engine,
            asr_language,
            asr_prompt,
            voice_max_mb,
            voice_max_seconds,
            tts_base_url,
            tts_key_env,
            tts_model,
            speech_chunk_chars,
            speech_max_notes,
            mcp_config_path,
            loaded_from: None,
            env_overrides,
        };
        cfg.validate()?;
        Ok(cfg)
    }

    pub fn validate(&self) -> Result<(), ConfigError> {
        let mut problems = Vec::new();
        if self.providers.is_empty() {
            problems.push("no providers configured".to_string());
        }
        for p in &self.providers {
            if !p.base_url.starts_with("http://") && !p.base_url.starts_with("https://") {
                problems.push(format!("provider {}: bad base_url", p.name));
            }
            if !p.price_in.is_finite() || p.price_in < 0.0 {
                problems.push(format!(
                    "provider {}: price_in must be a finite number, 0 or more",
                    p.name
                ));
            }
            if !p.price_out.is_finite() || p.price_out < 0.0 {
                problems.push(format!(
                    "provider {}: price_out must be a finite number, 0 or more",
                    p.name
                ));
            }
            if p.cooldown_429 < 1 || p.timeout < 5 {
                problems.push(format!("provider {}: cooldown/timeout too small", p.name));
            }
        }
        for (name, val) in [
            ("front_timeout", self.front_timeout),
            ("worker_timeout", self.worker_timeout),
            ("shell_timeout", self.shell_timeout),
        ] {
            if val < 10 {
                problems.push(format!("{name} must be >= 10s"));
            }
        }
        if self.quiet_start > 23 || self.quiet_end > 23 {
            problems.push("quiet_start/quiet_end must be hours 0-23".to_string());
        }
        if self.brief_hour > 23 || self.brief_minute > 59 {
            problems.push("brief_hour must be 0-23 and brief_minute 0-59".to_string());
        }
        if self.mem_pause_percent > 100 || self.mem_resume_percent > 100 {
            problems.push("mem_pause_percent/mem_resume_percent must be 0-100".to_string());
        }
        if self.mem_pause_percent > 0 && self.mem_resume_percent >= self.mem_pause_percent {
            problems.push("mem_resume_percent must be lower than mem_pause_percent".to_string());
        }
        if self.disk_warn_percent > 100 {
            problems.push("disk_warn_percent must be 0-100".to_string());
        }
        if self.telegram_unknown_senders != "silent" && self.telegram_unknown_senders != "pair" {
            problems.push("telegram.unknown_senders is silent or pair".to_string());
        }
        if self.allowed_users.is_empty()
            && !self.app_api
            && !self.telegram_on
            && !self.whatsapp_on
        {
            problems.push(
                "no front door: set a Telegram token and allowed_users, or turn on services.app_api, or whatsapp.enabled"
                    .to_string(),
            );
        }
        if problems.is_empty() {
            Ok(())
        } else {
            Err(ConfigError::Invalid(problems.join("; ")))
        }
    }

    pub fn telegram_token(&self, env: &dyn EnvSource) -> String {
        if let Some(v) = env.get(&self.telegram_token_env) {
            let t = v.trim();
            if !t.is_empty() {
                register_secret(t);
                return t.to_string();
            }
        }
        if let Some(v) = self.env_overrides.get(&self.telegram_token_env) {
            let t = v.trim();
            if !t.is_empty() {
                register_secret(t);
                return t.to_string();
            }
        }
        let env_file = if !self.telegram_token_file.is_empty() {
            self.telegram_token_file.clone()
        } else {
            env.get("STICK_TG_TOKEN_FILE")
                .map(|s| s.trim().to_string())
                .unwrap_or_default()
        };
        let default_file = self.data_dir.join("telegram_token");
        let candidates = [
            (!env_file.is_empty()).then(|| PathBuf::from(env_file)),
            Some(default_file),
        ];
        for cand in candidates.into_iter().flatten() {
            if let Ok(content) = fs::read_to_string(&cand) {
                let t = content.trim();
                if !t.is_empty() {
                    register_secret(t);
                    return t.to_string();
                }
            }
        }
        String::new()
    }

    /// A Telegram bot with a token and nobody to answer: it pairs an owner
    /// before anything else runs.
    pub fn needs_pairing(&self, env: &dyn EnvSource) -> bool {
        self.telegram_enabled(env) && self.allowed_users.is_empty() && !self.whatsapp_on
    }

    pub fn telegram_enabled(&self, env: &dyn EnvSource) -> bool {
        self.telegram_on && !self.telegram_token(env).is_empty()
    }

    pub fn any_usable(&self, env: &dyn EnvSource) -> bool {
        self.providers
            .iter()
            .any(|p| p.enabled && p.has_usable_credential(&self.env_overrides, env))
    }
}

/// The owner who paired from chat, kept in the data folder (the service cannot
/// write its config).
pub const OWNER_FILE: &str = "owner.json";

pub fn load_owner(data_dir: &Path) -> Option<i64> {
    let text = fs::read_to_string(data_dir.join(OWNER_FILE)).ok()?;
    let v: Value = serde_json::from_str(&text).ok()?;
    v.get("telegram_id").and_then(Value::as_i64).filter(|id| *id > 0)
}

pub fn save_owner(data_dir: &Path, telegram_id: i64) -> std::io::Result<()> {
    let body = serde_json::json!({ "telegram_id": telegram_id }).to_string();
    crate::atomicwrite::atomic_write_bytes_mode(&data_dir.join(OWNER_FILE), body.as_bytes(), Some(0o600))
}

/// Coerce YAML/JSON bool-like scalars identically to `stick.config._flag`.
pub fn flag_value(v: &Value, default: bool) -> bool {
    match v {
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(default),
        Value::String(s) => match s.trim().to_ascii_lowercase().as_str() {
            "" | "false" | "off" | "no" | "0" | "none" | "disabled" => false,
            "true" | "on" | "yes" | "1" | "enabled" => true,
            _ => default,
        },
        _ => default,
    }
}

fn parse_allowed_users(tg: Option<&serde_json::Map<String, Value>>, env: &dyn EnvSource) -> Vec<i64> {
    let mut ids = Vec::new();
    if let Some(arr) = tg.and_then(|m| m.get("allowed_users")).and_then(Value::as_array) {
        for v in arr {
            if let Some(id) = v.as_i64().or_else(|| v.as_str().and_then(|s| s.trim().parse().ok())) {
                if !ids.contains(&id) {
                    ids.push(id);
                }
            }
        }
    }
    if let Some(csv) = env.get("STICK_TG_ALLOWED_USERS") {
        for part in csv.split(',') {
            let trimmed = part.trim();
            if !trimmed.is_empty() && trimmed.chars().all(|c| c.is_ascii_digit()) {
                if let Ok(id) = trimmed.parse::<i64>() {
                    if !ids.contains(&id) {
                        ids.push(id);
                    }
                }
            }
        }
    }
    ids
}

fn expand_provider_keys(raw: &[Value]) -> Result<Vec<ProviderConfig>, ConfigError> {
    let mut out = Vec::new();
    for item in raw {
        let obj = item
            .as_object()
            .ok_or_else(|| ConfigError::Invalid("each provider must be a mapping".to_string()))?;
        let base_name = get_str(obj, "name", "");
        let base_url = get_str(obj, "base_url", "");
        let model = get_str(obj, "model", "");
        let account = get_str(obj, "account", "");
        let envs: Vec<String> = obj
            .get("api_key_envs")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .filter_map(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(ToString::to_string)
                    .collect()
            })
            .unwrap_or_default();

        if envs.is_empty() {
            out.push(build_provider(
                obj,
                base_name,
                base_url,
                get_str(obj, "api_key_env", ""),
                model,
                account,
            ));
            continue;
        }
        for (idx, env_name) in envs.into_iter().enumerate() {
            let n = idx + 1;
            let name = if n == 1 {
                base_name.clone()
            } else {
                format!("{base_name}-k{n}")
            };
            let acct = if !account.is_empty() {
                account.clone()
            } else {
                format!("{base_name}-k{n}")
            };
            out.push(build_provider(
                obj,
                name,
                base_url.clone(),
                env_name,
                model.clone(),
                acct,
            ));
        }
    }
    Ok(out)
}

fn build_provider(
    obj: &serde_json::Map<String, Value>,
    name: String,
    base_url: String,
    api_key_env: String,
    model: String,
    account: String,
) -> ProviderConfig {
    let extra_headers = obj
        .get("extra_headers")
        .and_then(Value::as_object)
        .map(|m| {
            m.iter()
                .filter_map(|(k, v)| v.as_str().map(|s| (k.clone(), s.to_string())))
                .collect()
        })
        .unwrap_or_default();
    let reasoning_levels = obj
        .get("reasoning_levels")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();
    let models = obj
        .get("models")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .filter(|s| !s.is_empty())
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();

    ProviderConfig {
        name,
        base_url,
        api_key_env,
        model,
        max_tokens: get_u64(obj, "max_tokens", 4096) as u32,
        vision: obj.get("vision").map(|v| flag_value(v, false)).unwrap_or(false),
        cooldown_429: get_u64(obj, "cooldown_429", 60),
        cooldown_5xx: get_u64(obj, "cooldown_5xx", 30),
        timeout: get_u64(obj, "timeout", 120),
        first_byte_timeout: get_u64(obj, "first_byte_timeout", 18),
        light: obj.get("light").map(|v| flag_value(v, false)).unwrap_or(false),
        rpm: get_u64(obj, "rpm", 0) as u32,
        tpm: get_u64(obj, "tpm", 0) as u32,
        rpd: get_u64(obj, "rpd", 0) as u32,
        tpd: get_u64(obj, "tpd", 0) as u32,
        price_in: get_f64(obj, "price_in", 0.0),
        price_out: get_f64(obj, "price_out", 0.0),
        price_from_catalog: obj
            .get("price_from_catalog")
            .map(|v| flag_value(v, true))
            .unwrap_or(true),
        keyless: obj.get("keyless").map(|v| flag_value(v, false)).unwrap_or(false),
        context: get_u64(obj, "context", 0) as usize,
        max_inflight: get_u64(obj, "max_inflight", 0) as usize,
        account,
        enabled: obj.get("enabled").map(|v| flag_value(v, true)).unwrap_or(true),
        reasoning_levels,
        catalog: obj.get("catalog").map(|v| flag_value(v, false)).unwrap_or(false),
        auth_style: get_str(obj, "auth_style", "bearer"),
        extra_headers,
        models,
    }
}

fn get_str(obj: &serde_json::Map<String, Value>, key: &str, default: &str) -> String {
    obj.get(key)
        .and_then(Value::as_str)
        .unwrap_or(default)
        .to_string()
}

fn get_u64(obj: &serde_json::Map<String, Value>, key: &str, default: u64) -> u64 {
    match obj.get(key) {
        Some(Value::Number(n)) => n
            .as_u64()
            .or_else(|| n.as_i64().filter(|i| *i >= 0).map(|i| i as u64))
            .unwrap_or(default),
        Some(Value::String(s)) => s.trim().parse().unwrap_or(default),
        _ => default,
    }
}

fn get_f64(obj: &serde_json::Map<String, Value>, key: &str, default: f64) -> f64 {
    match obj.get(key) {
        Some(Value::Number(n)) => n.as_f64().unwrap_or(default),
        Some(Value::String(s)) => s.trim().parse().unwrap_or(default),
        _ => default,
    }
}

fn absolutize(p: &Path) -> PathBuf {
    if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(p))
            .unwrap_or_else(|_| p.to_path_buf())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::env::MapEnv;

    #[test]
    fn parses_yaml_with_string_flags_and_key_expansion() {
        let yaml = r#"
telegram:
  enabled: "on"
  token_env: STICK_TG_TOKEN
  allowed_users: [111]
paths:
  data: /tmp/stick-cfg-test
providers:
  - name: nim
    base_url: https://example.com/v1
    api_key_envs: [KEY_A, KEY_B]
    model: m1
    enabled: "yes"
    keyless: "off"
"#;
        let env = MapEnv::from_pairs([
            ("STICK_TG_TOKEN", "123456:ABCDEF"),
            ("STICK_TG_ALLOWED_USERS", "222, 111, bad"),
            ("KEY_A", "secret-key-a-12345"),
            ("KEY_B", "secret-key-b-67890"),
        ]);
        let cfg = Config::parse_str(yaml, false, &env).expect("valid config");
        assert!(cfg.telegram_on);
        assert_eq!(cfg.telegram_token_env, "STICK_TG_TOKEN");
        assert_eq!(cfg.allowed_users, vec![111, 222]);
        assert_eq!(cfg.providers.len(), 2);
        assert_eq!(cfg.providers[0].name, "nim");
        assert_eq!(cfg.providers[0].account, "nim-k1");
        assert_eq!(cfg.providers[1].name, "nim-k2");
        assert_eq!(cfg.providers[1].account, "nim-k2");
        assert!(cfg.providers[0].enabled);
        assert!(!cfg.providers[0].keyless);
        assert!(cfg.any_usable(&env));
    }

    #[test]
    fn rejects_bad_base_url_and_empty_providers() {
        let env = MapEnv::default();
        assert!(Config::parse_str("providers: []\n", false, &env).is_err());
        let bad_url = r#"
telegram:
  enabled: true
providers:
  - name: bad
    base_url: ftp://nope
    api_key_env: K
    model: m
"#;
        assert!(Config::parse_str(bad_url, false, &env).is_err());
    }
}
