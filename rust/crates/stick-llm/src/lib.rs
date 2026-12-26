//! OpenAI-compatible provider chain with failover, cooldown ladders,
//! `Retry-After` & daily-cap detection, error classification, SSE body fallback,
//! key parking, key-pool reporting, and persisted pool state matching
//! `backend/stick/llm.py`.

#![deny(unsafe_code)]

pub mod keys;

use async_trait::async_trait;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, CONTENT_TYPE};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_core::clock::{Clock, SystemClock};
use stick_core::env::{EnvSource, OsEnv};
use stick_core::redact::redact_with_key;
use stick_core::types::ToolCallFunction;
use stick_core::{
    ChatRequest, ChatResponse, KeyOutEvent, Provider, ProviderConfig, ProviderError, Store,
    ToolCall, Usage,
};

pub const POOL_STATE_KEY: &str = "llm_pool_state";
const REASONING_FLOOR: u32 = 1024;
const CALL_GRACE_SECS: u64 = 30;
const COOLDOWN_LADDER: [f64; 4] = [60.0, 300.0, 900.0, 3600.0];
const BILLING_COOLDOWN_SECS: f64 = 4.0 * 3600.0;
const RETIRED_BENCH_SECS: f64 = 86_400.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PersistedPoolState {
    #[serde(default)]
    down_until: HashMap<String, f64>,
    #[serde(default)]
    setaside: HashMap<String, f64>,
    #[serde(default)]
    setaside_reason: HashMap<String, String>,
    #[serde(default)]
    fails: HashMap<String, (u32, f64)>,
}

#[derive(Debug, Default)]
struct PoolState {
    down_until: HashMap<String, f64>,
    down_reason: HashMap<String, String>,
    down_kind: HashMap<String, String>,
    setaside: HashMap<String, f64>,
    setaside_reason: HashMap<String, String>,
    fails: HashMap<String, (u32, f64)>,
    parked: HashMap<String, String>,
    last_wait: HashMap<String, f64>,
    last_served: Option<String>,
    empties_seen: u32,
    key_out_events: Vec<KeyOutEvent>,
    key_out_emitted: HashMap<String, f64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProviderStatus {
    pub name: String,
    pub model: String,
    pub state: &'static str,
    pub reason: String,
}

pub struct ProviderChain {
    providers: Vec<ProviderConfig>,
    env_overrides: BTreeMap<String, String>,
    env: Arc<dyn EnvSource>,
    clock: Arc<dyn Clock>,
    store: Option<Arc<dyn Store>>,
    client: reqwest::Client,
    state: Mutex<PoolState>,
    front_reasoning: String,
    /// The owner's zone: usage is counted per local day.
    timezone: String,
}

/// VISION V06/V71: a free model tier is keyless, a `:free` model id, or
/// configured at zero price without catalog pricing.
fn is_free_tier(p: &ProviderConfig) -> bool {
    p.keyless
        || p.model.ends_with(":free")
        || (p.price_in == 0.0 && p.price_out == 0.0 && !p.price_from_catalog)
}

impl ProviderChain {
    pub fn new(
        providers: Vec<ProviderConfig>,
        env_overrides: BTreeMap<String, String>,
        env: Arc<dyn EnvSource>,
        clock: Arc<dyn Clock>,
        store: Option<Arc<dyn Store>>,
    ) -> Result<Self, ProviderError> {
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(20))
            .timeout(Duration::from_secs(150))
            .build()
            .map_err(|e| ProviderError::BadResponse {
                provider: "client".to_string(),
                message: e.to_string(),
            })?;
        let chain = Self {
            providers,
            env_overrides,
            env,
            clock,
            store,
            client,
            state: Mutex::new(PoolState::default()),
            front_reasoning: "none".to_string(),
            timezone: String::new(),
        };
        chain.load_pool_state();
        Ok(chain)
    }

    pub fn from_config(
        cfg: &stick_core::Config,
        store: Option<Arc<dyn Store>>,
    ) -> Result<Self, ProviderError> {
        let mut chain = Self::new(
            cfg.providers.clone(),
            cfg.env_overrides.clone(),
            Arc::new(OsEnv),
            Arc::new(SystemClock),
            store,
        )?;
        chain.front_reasoning = cfg.front_reasoning_default.clone();
        chain.timezone = cfg.timezone.clone();
        Ok(chain)
    }

    pub fn last_served(&self) -> Option<String> {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .last_served
            .clone()
    }

    pub fn key_report(&self) -> String {
        let now = self.clock.now_unix();
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let rows = keys::describe(&self.providers, &st.down_until, &st.parked, now, true);
        keys::report_line(&rows)
    }

    pub fn fallback_for(&self, name: &str) -> Option<String> {
        let now = self.clock.now_unix();
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        self.providers
            .iter()
            .find(|q| {
                q.name != name
                    && q.enabled
                    && !st.parked.contains_key(&q.name)
                    && q.has_usable_credential(&self.env_overrides, self.env.as_ref())
                    && st.down_until.get(&q.name).copied().unwrap_or(0.0) <= now
                    && st.setaside.get(&q.name).copied().unwrap_or(0.0) <= now
            })
            .map(|q| q.name.clone())
    }

    pub fn drain_key_out_events(&self) -> Vec<KeyOutEvent> {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        std::mem::take(&mut st.key_out_events)
    }

    pub fn provider_configs(&self) -> &[ProviderConfig] {
        &self.providers
    }

    /// Expose whether a provider entry is currently usable (used by tests and ops).
    pub fn available_names(&self, light: bool) -> Vec<String> {
        self.available(light).into_iter().map(|p| p.name).collect()
    }

    pub fn provider_states(&self) -> Vec<ProviderStatus> {
        let now = self.clock.now_unix();
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        self.providers
            .iter()
            .map(|p| {
                let (state, reason) = if !p.enabled {
                    ("disabled", "disabled in config".to_string())
                } else if st.parked.contains_key(&p.name) {
                    (
                        "parked",
                        st.parked.get(&p.name).cloned().unwrap_or_default(),
                    )
                } else if st.down_until.get(&p.name).copied().unwrap_or(0.0) > now {
                    (
                        "cooldown",
                        st.down_reason
                            .get(&p.name)
                            .cloned()
                            .unwrap_or_else(|| "cooling".to_string()),
                    )
                } else if st.setaside.get(&p.name).copied().unwrap_or(0.0) > now {
                    (
                        "cooldown",
                        st.setaside_reason
                            .get(&p.name)
                            .cloned()
                            .unwrap_or_default(),
                    )
                } else if !p.has_usable_credential(&self.env_overrides, self.env.as_ref()) {
                    ("no_key", format!("no key ({})", p.api_key_env))
                } else {
                    ("ready", String::new())
                };
                ProviderStatus {
                    name: p.name.clone(),
                    model: p.model.clone(),
                    state,
                    reason,
                }
            })
            .collect()
    }

    fn load_pool_state(&self) {
        let Some(store) = &self.store else { return };
        let Ok(Some(raw)) = store.kv_get(POOL_STATE_KEY) else {
            return;
        };
        let Ok(data) = serde_json::from_str::<PersistedPoolState>(&raw) else {
            return;
        };
        let now = self.clock.now_unix();
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        for (name, until) in data.down_until {
            if self.has_provider(&name) && until.is_finite() && until > now {
                st.down_until.insert(name, until);
            }
        }
        for (name, until) in data.setaside {
            if self.has_provider(&name) && until.is_finite() && until > now {
                st.setaside.insert(name.clone(), until);
                if let Some(why) = data.setaside_reason.get(&name) {
                    st.setaside_reason.insert(name, why.clone());
                }
            }
        }
        for (name, (n, ts)) in data.fails {
            if self.has_provider(&name) && n > 0 && ts.is_finite() && (now - ts) <= 86_400.0 {
                st.fails.insert(name, (n, ts));
            }
        }
    }

    fn save_pool_state(&self, st: &PoolState) {
        let Some(store) = &self.store else { return };
        let payload = PersistedPoolState {
            down_until: st.down_until.clone(),
            setaside: st.setaside.clone(),
            setaside_reason: st.setaside_reason.clone(),
            fails: st.fails.clone(),
        };
        if let Ok(json) = serde_json::to_string(&payload) {
            let _ = store.kv_set(POOL_STATE_KEY, &json);
        }
    }

    fn has_provider(&self, name: &str) -> bool {
        self.providers.iter().any(|p| p.name == name)
    }

    /// Count the call. A provider that reports nothing is estimated at four
    /// characters to a token, so a cap still holds.
    fn record_usage(&self, p: &ProviderConfig, req: &ChatRequest, out: &ChatResponse) {
        let Some(store) = &self.store else { return };
        let (mut prompt, mut completion) =
            (out.usage.prompt_tokens as i64, out.usage.completion_tokens as i64);
        let mut estimated = false;
        if prompt == 0 && completion == 0 {
            if out.usage.total_tokens > 0 {
                completion = out.usage.total_tokens as i64;
            } else {
                estimated = true;
                prompt = req.messages.iter().map(|m| m.content.len() as i64 / 4).sum();
                let called: usize = out.tool_calls.iter().map(|c| c.function.arguments.len()).sum();
                completion = (out.content.len() + called) as i64 / 4;
            }
        }
        // Accounting never breaks a reply.
        let _ = stick_store::usage::record_call(
            store.as_ref(),
            p,
            prompt,
            completion,
            None,
            !req.background,
            estimated,
            &self.timezone,
            self.clock.now_unix(),
            None,
        );
    }

    /// Whether any provider could take a request right now.
    pub fn any_available(&self) -> bool {
        !self.available(false).is_empty()
    }

    fn available(&self, light: bool) -> Vec<ProviderConfig> {
        let now = self.clock.now_unix();
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let mut out: Vec<ProviderConfig> = self
            .providers
            .iter()
            .filter(|p| p.enabled)
            .filter(|p| st.down_until.get(&p.name).copied().unwrap_or(0.0) <= now)
            .filter(|p| st.setaside.get(&p.name).copied().unwrap_or(0.0) <= now)
            .filter(|p| !st.parked.contains_key(&p.name))
            .filter(|p| p.has_usable_credential(&self.env_overrides, self.env.as_ref()))
            .cloned()
            .collect();
        // VISION V06/V71: free model tiers are tried before paid ones.
        // Stable sort keeps the configured order inside each group.
        out.sort_by_key(|p| (!is_free_tier(p), light && !p.light));
        out
    }

    fn others_can_serve(&self, current: &str, st: &PoolState, now: f64) -> bool {
        self.providers.iter().any(|q| {
            q.name != current
                && q.enabled
                && !st.parked.contains_key(&q.name)
                && q.has_usable_credential(&self.env_overrides, self.env.as_ref())
                && st.down_until.get(&q.name).copied().unwrap_or(0.0) <= now
        })
    }

    fn record_failure(&self, p: &ProviderConfig, kind: &str, server_wait: f64, daily: bool) -> f64 {
        let now = self.clock.now_unix();
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let down_kind = match kind {
            "429" => "quota",
            "auth" => "key",
            "billing" => "credit",
            _ => "fault",
        };
        st.down_kind.insert(p.name.clone(), down_kind.to_string());

        let (mut n, last) = st.fails.get(&p.name).copied().unwrap_or((0, 0.0));
        if (now - last) > 86_400.0 {
            n = 0;
        }
        n += 1;
        st.fails.insert(p.name.clone(), (n, now));

        let wait = if kind == "billing" || kind == "auth" {
            BILLING_COOLDOWN_SECS
        } else if server_wait > 0.0 && server_wait.is_finite() {
            server_wait
        } else {
            let base = if kind == "429" {
                p.cooldown_429 as f64
            } else {
                p.cooldown_5xx as f64
            };
            let rung = COOLDOWN_LADDER[(n.saturating_sub(1) as usize).min(3)];
            base.max(rung)
        };

        if kind == "billing" || kind == "auth" || (n >= 4 && !daily) {
            let why = if kind == "auth" {
                "bad API key".to_string()
            } else if kind == "billing" {
                "out of credit".to_string()
            } else {
                format!("{kind} {n} times in a row")
            };
            st.parked.insert(p.name.clone(), why.clone());
            st.down_reason.insert(p.name.clone(), format!("parked: {why}"));
        }

        // Daily exhaustion ALWAYS stops using that key until reset, even when
        // it is the only key, and emits one KeyOutEvent (VISION V72).
        if daily {
            let until = now + wait;
            st.down_until.insert(p.name.clone(), until);
            st.setaside.insert(p.name.clone(), until);
            st.setaside_reason
                .insert(p.name.clone(), "daily allowance exhausted".to_string());
            let prev = st.key_out_emitted.get(&p.name).copied().unwrap_or(0.0);
            if (until - prev).abs() > 60.0 {
                let fallback = self
                    .providers
                    .iter()
                    .find(|q| {
                        q.name != p.name
                            && q.enabled
                            && !st.parked.contains_key(&q.name)
                            && q.has_usable_credential(&self.env_overrides, self.env.as_ref())
                            && st.down_until.get(&q.name).copied().unwrap_or(0.0) <= now
                            && st.setaside.get(&q.name).copied().unwrap_or(0.0) <= now
                    })
                    .map(|q| q.name.clone());
                st.key_out_emitted.insert(p.name.clone(), until);
                st.key_out_events.push(KeyOutEvent {
                    label: p.name.clone(),
                    until,
                    reason: "daily allowance exhausted".to_string(),
                    fallback,
                });
            }
            self.save_pool_state(&st);
            return wait;
        }

        if !self.others_can_serve(&p.name, &st, now) {
            st.down_reason
                .insert(p.name.clone(), format!("{kind} (only provider, not benched)"));
            st.last_wait.insert(p.name.clone(), wait);
            self.save_pool_state(&st);
            return 0.0;
        }
        st.down_until.insert(p.name.clone(), now + wait);
        self.save_pool_state(&st);
        wait
    }

    fn record_success(&self, p: &ProviderConfig) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.empties_seen = 0;
        let cleared = st.fails.remove(&p.name).is_some()
            | st.setaside.remove(&p.name).is_some();
        st.setaside_reason.remove(&p.name);
        st.down_reason.remove(&p.name);
        st.down_kind.remove(&p.name);
        st.last_wait.remove(&p.name);
        st.last_served = Some(p.name.clone());
        if cleared {
            self.save_pool_state(&st);
        }
    }

    async fn call_once(
        &self,
        p: &ProviderConfig,
        req: &ChatRequest,
        wire: &[Value],
        max_tokens: u32,
    ) -> Result<ChatResponse, ProviderError> {
        let url = format!("{}/chat/completions", p.base_url.trim_end_matches('/'));
        let key = p.api_key(&self.env_overrides, self.env.as_ref());
        let mut headers = HeaderMap::new();
        headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/json"));
        for (k, v) in p.auth_headers(&self.env_overrides, self.env.as_ref()) {
            if let (Ok(hn), Ok(hv)) = (
                HeaderName::from_bytes(k.as_bytes()),
                HeaderValue::from_str(&v),
            ) {
                headers.insert(hn, hv);
            }
        }

        let mut body = json!({
            "model": p.model,
            "messages": wire,
            "max_tokens": max_tokens,
            "temperature": req.temperature.unwrap_or(0.4),
        });
        if !req.tools.is_empty() {
            let tools_json: Vec<Value> = req.tools.iter().map(|t| t.to_openai_json()).collect();
            body["tools"] = Value::Array(tools_json);
            body["tool_choice"] = Value::String("auto".to_string());
        }

        apply_reasoning(p, req, &self.front_reasoning, &mut body);

        let resp = self
            .client
            .post(&url)
            .headers(headers)
            .timeout(Duration::from_secs(p.timeout + CALL_GRACE_SECS))
            .json(&body)
            .send()
            .await
            .map_err(|e| ProviderError::Transport {
                provider: p.name.clone(),
                message: redact_with_key(&e.to_string(), &key),
            })?;

        let status = resp.status().as_u16();
        let ctype = resp
            .headers()
            .get(CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_ascii_lowercase();
        let retry_after_hdr = parse_retry_after_headers(resp.headers(), self.clock.now_unix());
        let text = resp.text().await.map_err(|e| ProviderError::Transport {
            provider: p.name.clone(),
            message: redact_with_key(&e.to_string(), &key),
        })?;

        if status == 429 {
            let dw = daily_cap_wait(&text, self.clock.now_unix());
            return Err(ProviderError::RateLimited {
                provider: p.name.clone(),
                retry_after_secs: retry_after_hdr.max(dw),
                message: err_words(&text, &key),
                daily: dw > 0.0,
            });
        }
        if status == 402 {
            return Err(ProviderError::Billing {
                provider: p.name.clone(),
                message: "402 payment/credits".to_string(),
            });
        }
        if status == 401 || status == 403 {
            let low = text.to_ascii_lowercase();
            if low.contains("insufficient") || low.contains("billing") || low.contains("quota") {
                return Err(ProviderError::Billing {
                    provider: p.name.clone(),
                    message: format!("{status} quota/billing"),
                });
            }
            return Err(ProviderError::Auth {
                provider: p.name.clone(),
            });
        }
        if matches!(status, 500 | 502 | 503 | 504) {
            return Err(ProviderError::Server {
                provider: p.name.clone(),
                status,
                retry_after_secs: retry_after_hdr,
                message: err_words(&text, &key),
            });
        }
        if status == 400 {
            return Err(classify_400(&p.name, &redact_with_key(&text, &key)));
        }
        if matches!(status, 404 | 409 | 413 | 422) {
            return Err(ProviderError::Request {
                provider: p.name.clone(),
                status,
                body: truncate(&redact_with_key(&text, &key), 200),
            });
        }
        if status != 200 {
            return Err(ProviderError::BadResponse {
                provider: p.name.clone(),
                message: format!("HTTP {status}: {}", truncate(&redact_with_key(&text, &key), 200)),
            });
        }

        if ctype.contains("text/event-stream") || text.trim_start().starts_with("data:") {
            return parse_sse_completion(p, &text);
        }
        if text.trim().is_empty() {
            return Err(ProviderError::Empty {
                provider: p.name.clone(),
                reasoning_only: false,
            });
        }

        let data: Value = serde_json::from_str(&text).map_err(|_| {
            let kind = if text.trim_start().starts_with('<') {
                "an HTML page"
            } else {
                "a non-JSON body"
            };
            ProviderError::BadResponse {
                provider: p.name.clone(),
                message: format!("200 {kind}, not a completion"),
            }
        })?;

        let no_choices = data
            .get("choices")
            .and_then(Value::as_array)
            .map(|a| a.is_empty())
            .unwrap_or(true);
        if data.get("error").is_some() && no_choices {
            return Err(classify_200_error(
                &p.name,
                &data,
                &key,
                self.clock.now_unix(),
            ));
        }

        parse_openai_completion(p, &data)
    }

    fn stuck_for_good_locked(&self, st: &PoolState) -> Option<(&'static str, String)> {
        let mut has_key = false;
        let mut has_credit = false;
        let mut names = Vec::new();
        for p in &self.providers {
            if !p.enabled || !p.has_usable_credential(&self.env_overrides, self.env.as_ref()) {
                continue;
            }
            if !st.fails.contains_key(&p.name) && !st.parked.contains_key(&p.name) {
                return None;
            }
            let said = st
                .down_reason
                .get(&p.name)
                .or_else(|| st.parked.get(&p.name))
                .map(String::as_str)
                .unwrap_or("");
            let low = said
                .strip_prefix("parked: ")
                .unwrap_or(said)
                .to_ascii_lowercase();
            if low.starts_with("bad api key") {
                has_key = true;
            } else if low.starts_with("quota/billing") || low.starts_with("out of credit") {
                has_credit = true;
            } else {
                return None;
            }
            names.push(p.name.clone());
        }
        if names.is_empty() {
            return None;
        }
        let kind = if has_key {
            "key"
        } else if has_credit {
            "credit"
        } else {
            return None;
        };
        let shown: Vec<String> = names.into_iter().take(3).collect();
        Some((kind, shown.join(", ")))
    }

    /// Return `("key" | "credit", provider names)` when waiting cannot bring
    /// any usable model back on its own.
    pub fn stuck_for_good(&self) -> Option<(&'static str, String)> {
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        self.stuck_for_good_locked(&st)
    }

    fn all_down_error(&self, last_err: Option<&ProviderError>) -> ProviderError {
        let now = self.clock.now_unix();
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let soonest = self.providers.iter().min_by(|a, b| {
            let ta = st.down_until.get(&a.name).copied().unwrap_or(0.0);
            let tb = st.down_until.get(&b.name).copied().unwrap_or(0.0);
            ta.partial_cmp(&tb).unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut wait = soonest
            .map(|p| (st.down_until.get(&p.name).copied().unwrap_or(0.0) - now).max(5.0))
            .unwrap_or(30.0);
        if let Some(p) = soonest {
            if let Some(lw) = st.last_wait.get(&p.name) {
                if *lw > wait {
                    wait = *lw;
                }
            }
        }
        if let Some((sk, who)) = self.stuck_for_good_locked(&st) {
            let reason = if sk == "key" {
                format!(
                    "{who} rejected the API key it is set up with, so nothing here can answer until that key is replaced. This does not clear on its own."
                )
            } else {
                format!(
                    "{who} is out of credit on its account, so nothing here can answer until it is topped up. This does not clear on its own."
                )
            };
            return ProviderError::AllDown {
                retry_after_secs: 0.0,
                provider: soonest.map(|p| p.name.clone()).unwrap_or_default(),
                model: soonest.map(|p| p.model.clone()).unwrap_or_default(),
                reason,
                permanent: true,
                kind: sk.to_string(),
            };
        }
        let (permanent, kind, reason) = match last_err {
            Some(ProviderError::Request { body, .. }) => (true, "rejected", body.clone()),
            Some(ProviderError::Empty { reasoning_only, .. }) => (
                false,
                "empty",
                if *reasoning_only {
                    "The model spent its whole budget thinking and never answered.".to_string()
                } else {
                    "The model answered nothing.".to_string()
                },
            ),
            Some(ProviderError::RateLimited { message, .. }) => (
                false,
                "quota",
                if message.is_empty() {
                    "all usable providers rate limited".to_string()
                } else {
                    message.clone()
                },
            ),
            _ => {
                let any_fault = st.down_kind.values().any(|k| k == "fault");
                let k = if !st.down_kind.is_empty() && !any_fault {
                    "quota"
                } else {
                    "unavailable"
                };
                let summary: Vec<String> = self
                    .providers
                    .iter()
                    .filter_map(|p| st.down_reason.get(&p.name).map(|r| format!("{}: {r}", p.name)))
                    .collect();
                (false, k, summary.join("; "))
            }
        };
        ProviderError::AllDown {
            retry_after_secs: if permanent { 0.0 } else { wait },
            provider: soonest.map(|p| p.name.clone()).unwrap_or_default(),
            model: soonest.map(|p| p.model.clone()).unwrap_or_default(),
            reason,
            permanent,
            kind: kind.to_string(),
        }
    }
}

#[async_trait]
impl Provider for ProviderChain {
    fn name(&self) -> &str {
        "chain"
    }

    fn model(&self) -> &str {
        self.providers
            .first()
            .map(|p| p.model.as_str())
            .unwrap_or("")
    }

    fn cache_ttl_s(&self) -> Option<f64> {
        let name = self.last_served()?;
        let p = self.providers.iter().find(|p| p.name == name)?;
        let host = p
            .base_url
            .trim()
            .trim_start_matches("https://")
            .trim_start_matches("http://")
            .split('/')
            .next()
            .unwrap_or("")
            .to_ascii_lowercase();
        if host == "api.anthropic.com" || host.ends_with(".api.anthropic.com") {
            Some(300.0)
        } else {
            None
        }
    }

    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
        // Nothing secret goes to a provider: this is the last stop before the wire.
        let mut req = scrubbed(req);
        if !self.providers.iter().any(|p| p.vision) {
            blind(&mut req);
        }
        let req = &req;
        // At the daily cap quiet jobs wait for tomorrow; his own messages run.
        if let Some(store) = &self.store {
            let now = self.clock.now_unix();
            if req.background && stick_store::usage::over_budget(store.as_ref(), &self.timezone, now) {
                return Err(ProviderError::AllDown {
                    retry_after_secs: 3600.0,
                    provider: String::new(),
                    model: String::new(),
                    reason: "today's usage budget is reached".to_string(),
                    permanent: false,
                    kind: "budget".to_string(),
                });
            }
        }
        let cap0 = req.max_tokens.map(|m| m.max(REASONING_FLOOR));
        let mut providers = self.available(req.light);
        if providers.is_empty() {
            let now = self.clock.now_unix();
            let shortest_wait = {
                let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                self.providers
                    .iter()
                    .map(|p| (st.down_until.get(&p.name).copied().unwrap_or(0.0) - now).max(5.0))
                    .fold(f64::INFINITY, f64::min)
            };
            if shortest_wait.is_finite() && shortest_wait <= 25.0 {
                self.clock
                    .sleep(Duration::from_secs_f64(shortest_wait.max(0.0)))
                    .await;
                providers = self.available(req.light);
            }
            if providers.is_empty() {
                return Err(self.all_down_error(None));
            }
        }

        // A picture goes only to a model that can see it.
        if req.messages.iter().any(|m| !m.images.is_empty()) {
            providers.retain(|p| p.vision);
            if providers.is_empty() {
                return Err(self.all_down_error(None));
            }
        }

        let mut wire: Vec<Value> = req.messages.iter().map(wire_message).collect();
        stick_core::images::decay_old_tool_images(
            &mut wire,
            stick_core::images::TOOL_IMAGE_DECAY_TRIGGER_BYTES,
            stick_core::images::TOOL_IMAGE_DECAY_KEEP_BYTES,
        );
        let mut image_retried = false;
        let mut size_retried = false;

        let mut last_err: Option<ProviderError> = None;
        let single = providers.len() == 1;

        for p in &providers {
            let mut max_tokens = cap0.unwrap_or(p.max_tokens);
            let mut boosted = false;
            let max_attempts = if req.background { 1 } else { 2 };

            let mut attempt = 0;
            while attempt < max_attempts {
                attempt += 1;
                let started = self.clock.now_unix();
                match self.call_once(p, req, &wire, max_tokens).await {
                    Ok(out) => {
                        self.record_success(p);
                        self.record_usage(p, req, &out);
                        return Ok(out);
                    }
                    Err(e @ ProviderError::ContextTooLong { .. }) => {
                        return Err(e);
                    }
                    Err(ProviderError::RateLimited {
                        retry_after_secs,
                        message,
                        daily,
                        ..
                    }) => {
                        if req.background {
                            last_err = Some(ProviderError::RateLimited {
                                provider: p.name.clone(),
                                retry_after_secs,
                                message,
                                daily,
                            });
                            break;
                        }
                        if attempt == 1 && single && retry_after_secs <= 5.0 {
                            self.clock.sleep(Duration::from_secs(2)).await;
                            continue;
                        }
                        let wait = self.record_failure(p, "429", retry_after_secs, daily);
                        let reason = if daily {
                            "daily cap, back at UTC midnight".to_string()
                        } else if message.is_empty() {
                            format!("429 for {:.0}s", wait)
                        } else {
                            format!("429 for {:.0}s: {message}", wait)
                        };
                        self.state
                            .lock()
                            .unwrap_or_else(|e| e.into_inner())
                            .down_reason
                            .insert(p.name.clone(), reason);
                        last_err = Some(ProviderError::RateLimited {
                            provider: p.name.clone(),
                            retry_after_secs,
                            message,
                            daily,
                        });
                        break;
                    }
                    Err(e @ ProviderError::Billing { .. })
                    | Err(e @ ProviderError::Auth { .. }) => {
                        if !req.background {
                            let is_auth = matches!(e, ProviderError::Auth { .. });
                            let _ = self.record_failure(
                                p,
                                if is_auth { "auth" } else { "billing" },
                                0.0,
                                false,
                            );
                            let msg = if is_auth {
                                "bad API key, disabled"
                            } else {
                                "quota/billing, disabled 4h"
                            };
                            self.state
                                .lock()
                                .unwrap_or_else(|e| e.into_inner())
                                .down_reason
                                .insert(p.name.clone(), msg.to_string());
                        }
                        last_err = Some(e);
                        break;
                    }
                    Err(e @ ProviderError::Request { .. }) => {
                        {
                            if let ProviderError::Request { status, ref body, .. } = e {
                                if !image_retried
                                    && stick_core::images::is_image_rejection_error(body)
                                    && stick_core::images::strip_all_images_in_values(&mut wire) > 0
                                {
                                    image_retried = true;
                                    attempt -= 1;
                                    continue;
                                }
                                if !size_retried
                                    && status == 413
                                    && stick_core::images::emergency_strip_large_images(
                                        &mut wire,
                                        8 * 1024 * 1024,
                                    ) > 0
                                {
                                    size_retried = true;
                                    attempt -= 1;
                                    continue;
                                }
                            }
                        }
                        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                        if let ProviderError::Request { status, ref body, .. } = e {
                            if status == 404 && is_retired_model(body) {
                                st.down_until
                                    .insert(p.name.clone(), self.clock.now_unix() + RETIRED_BENCH_SECS);
                                st.down_reason
                                    .insert(p.name.clone(), "model retired/removed".to_string());
                            } else {
                                st.down_reason.insert(p.name.clone(), body.clone());
                            }
                        }
                        drop(st);
                        last_err = Some(e);
                        break;
                    }
                    Err(e @ ProviderError::Empty { reasoning_only, .. }) => {
                        if !boosted {
                            boosted = true;
                            max_tokens = (max_tokens * 2).min(8192);
                            continue;
                        }
                        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                        st.down_reason.insert(
                            p.name.clone(),
                            if reasoning_only {
                                "empty answer (reasoning only)".to_string()
                            } else {
                                "empty answer".to_string()
                            },
                        );
                        st.empties_seen += 1;
                        let stop = st.empties_seen >= 2;
                        if stop {
                            st.empties_seen = 0;
                        }
                        drop(st);
                        last_err = Some(e);
                        if stop {
                            return Err(self.all_down_error(last_err.as_ref()));
                        }
                        break;
                    }
                    Err(e @ ProviderError::Server { .. })
                    | Err(e @ ProviderError::Transport { .. })
                    | Err(e @ ProviderError::BadResponse { .. }) => {
                        // A malformed <|tool_call|> envelope is the model's formatting
                        // glitch, not a transport/5xx outage; return it cleanly without
                        // benching the provider so the caller can retry with tools.
                        if let ProviderError::BadResponse { ref message, .. } = e {
                            if message.starts_with("tool_token_leak:") {
                                return Err(e);
                            }
                        }
                        if req.background {
                            last_err = Some(e);
                            break;
                        }
                        let elapsed = self.clock.now_unix() - started;
                        if attempt == 1 && !matches!(e, ProviderError::BadResponse { .. }) && elapsed < 20.0 {
                            self.clock.sleep(Duration::from_secs(2)).await;
                            continue;
                        }
                        let server_wait = match &e {
                            ProviderError::Server {
                                retry_after_secs, ..
                            } => *retry_after_secs,
                            _ => 0.0,
                        };
                        let _ = self.record_failure(p, "5xx", server_wait, false);
                        self.state
                            .lock()
                            .unwrap_or_else(|e| e.into_inner())
                            .down_reason
                            .insert(p.name.clone(), e.to_string());
                        last_err = Some(e);
                        break;
                    }
                    Err(e @ ProviderError::AllDown { .. }) => {
                        last_err = Some(e);
                        break;
                    }
                }
            }
        }

        Err(self.all_down_error(last_err.as_ref()))
    }
}

fn parse_openai_completion(p: &ProviderConfig, data: &Value) -> Result<ChatResponse, ProviderError> {
    let choice = data
        .get("choices")
        .and_then(Value::as_array)
        .and_then(|a| a.first())
        .ok_or_else(|| ProviderError::BadResponse {
            provider: p.name.clone(),
            message: format!("malformed: {}", truncate(&data.to_string(), 200)),
        })?;
    let msg = choice
        .get("message")
        .ok_or_else(|| ProviderError::BadResponse {
            provider: p.name.clone(),
            message: "missing message in choice".to_string(),
        })?;
    let content = msg
        .get("content")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let (content, tok_names) = stick_safety::tooltokens::strip(&content);
    let tool_calls = msg
        .get("tool_calls")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(|tc| serde_json::from_value::<ToolCall>(tc.clone()).ok())
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    if !tok_names.is_empty() && tool_calls.is_empty() {
        return Err(ProviderError::BadResponse {
            provider: p.name.clone(),
            message: format!("tool_token_leak: {}", tok_names.join(",")),
        });
    }
    let reasoning = msg
        .get("reasoning_content")
        .or_else(|| msg.get("reasoning"))
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string);
    if content.trim().is_empty() && tool_calls.is_empty() {
        return Err(ProviderError::Empty {
            provider: p.name.clone(),
            reasoning_only: reasoning.is_some(),
        });
    }
    let truncated =
        choice.get("finish_reason").and_then(Value::as_str) == Some("length") && tool_calls.is_empty();
    let usage = parse_usage(data.get("usage"));
    Ok(ChatResponse {
        content,
        tool_calls,
        truncated,
        usage,
        reasoning,
        provider: p.name.clone(),
        model: p.model.clone(),
    })
}

fn parse_sse_completion(p: &ProviderConfig, text: &str) -> Result<ChatResponse, ProviderError> {
    let mut parts = Vec::new();
    let mut thoughts = Vec::new();
    let mut calls: BTreeMap<usize, ToolCall> = BTreeMap::new();
    let mut usage = Usage::default();
    let mut finish = String::new();
    for line in text.lines() {
        let Some(after) = line.strip_prefix("data:") else {
            continue;
        };
        let payload = after.trim();
        if payload.is_empty() || payload == "[DONE]" {
            continue;
        }
        let Ok(ev) = serde_json::from_str::<Value>(payload) else {
            continue;
        };
        if let Some(u) = ev.get("usage") {
            if !u.is_null() {
                usage = parse_usage(Some(u));
            }
        }
        let Some(choice) = ev.get("choices").and_then(Value::as_array).and_then(|a| a.first()) else {
            continue;
        };
        if let Some(delta) = choice.get("delta").and_then(Value::as_object) {
            if let Some(piece) = delta.get("content").and_then(Value::as_str) {
                if !piece.is_empty() {
                    parts.push(piece.to_string());
                }
            }
            if let Some(th) = delta
                .get("reasoning_content")
                .or_else(|| delta.get("reasoning"))
                .and_then(Value::as_str)
            {
                if !th.is_empty() {
                    thoughts.push(th.to_string());
                }
            }
            if let Some(tcs) = delta.get("tool_calls").and_then(Value::as_array) {
                for tc in tcs {
                    let idx = tc.get("index").and_then(Value::as_u64).unwrap_or(0) as usize;
                    let slot = calls.entry(idx).or_insert_with(|| ToolCall {
                        id: String::new(),
                        kind: "function".to_string(),
                        function: ToolCallFunction {
                            name: String::new(),
                            arguments: String::new(),
                        },
                    });
                    if let Some(id) = tc.get("id").and_then(Value::as_str) {
                        slot.id = id.to_string();
                    }
                    if let Some(fn_obj) = tc.get("function").and_then(Value::as_object) {
                        if let Some(name) = fn_obj.get("name").and_then(Value::as_str) {
                            slot.function.name.push_str(name);
                        }
                        if let Some(args) = fn_obj.get("arguments").and_then(Value::as_str) {
                            slot.function.arguments.push_str(args);
                        }
                    }
                }
            }
        }
        if let Some(fr) = choice.get("finish_reason").and_then(Value::as_str) {
            finish = fr.to_string();
        }
    }
    let content = parts.concat();
    let (content, tok_names) = stick_safety::tooltokens::strip(&content);
    let tool_calls: Vec<ToolCall> = calls.into_values().collect();
    if !tok_names.is_empty() && tool_calls.is_empty() {
        return Err(ProviderError::BadResponse {
            provider: p.name.clone(),
            message: format!("tool_token_leak: {}", tok_names.join(",")),
        });
    }
    let reasoning = (!thoughts.is_empty()).then(|| thoughts.concat());
    if content.trim().is_empty() && tool_calls.is_empty() {
        return Err(ProviderError::Empty {
            provider: p.name.clone(),
            reasoning_only: reasoning.is_some(),
        });
    }
    Ok(ChatResponse {
        content,
        truncated: finish == "length" && tool_calls.is_empty(),
        tool_calls,
        usage,
        reasoning,
        provider: p.name.clone(),
        model: p.model.clone(),
    })
}

fn parse_usage(val: Option<&Value>) -> Usage {
    let Some(u) = val.and_then(Value::as_object) else {
        return Usage::default();
    };
    let prompt_tokens = u.get("prompt_tokens").and_then(Value::as_u64).unwrap_or(0);
    let completion_tokens = u.get("completion_tokens").and_then(Value::as_u64).unwrap_or(0);
    let total_tokens = u
        .get("total_tokens")
        .and_then(Value::as_u64)
        .unwrap_or(prompt_tokens + completion_tokens);
    Usage {
        prompt_tokens,
        completion_tokens,
        total_tokens,
    }
}

fn parse_retry_after_headers(headers: &HeaderMap, now: f64) -> f64 {
    if let Some(raw) = headers.get("retry-after").and_then(|v| v.to_str().ok()) {
        if let Ok(secs) = raw.trim().parse::<f64>() {
            if secs.is_finite() {
                return secs.max(0.0);
            }
        }
    }
    for key in ["x-ratelimit-reset-requests", "x-ratelimit-reset"] {
        if let Some(raw) = headers.get(key).and_then(|v| v.to_str().ok()) {
            if let Ok(v) = raw.trim().parse::<f64>() {
                if v.is_finite() {
                    return if v > 1e9 { (v - now).max(0.0) } else { v.max(0.0) };
                }
            }
        }
    }
    0.0
}

fn daily_cap_wait(body: &str, now: f64) -> f64 {
    if !body.contains("free-models-per-day") {
        return 0.0;
    }
    let midnight = ((now as i64).div_euclid(86_400) + 1) * 86_400;
    ((midnight as f64) - now).max(60.0)
}

/// Adapted from `jcode-compaction-core`: distinguish token context overflow
/// from HTTP 413 payload-size errors and 429 rate limits (so "exceeded by 413
/// tokens" is not misread as HTTP 413).
pub fn is_context_limit_error(error: &str) -> bool {
    let low = error.to_ascii_lowercase();
    if has_rate_limit_marker(&low) {
        return false;
    }
    if has_explicit_context_marker(&low) {
        return true;
    }
    if has_payload_size_marker(&low) {
        return false;
    }
    low.contains("token limit")
        || low.contains("too many tokens")
        || low.contains("length limit")
        || low.contains("maximum tokens")
        || (low.contains("exceeded") && low.contains("tokens"))
        || ((low.contains("token") || low.contains("length") || low.contains("window"))
            && (low.contains("exceed")
                || low.contains("reduce")
                || low.contains("too long")
                || low.contains("maximum")
                || low.contains("limit")))
}

/// Adapted from `jcode-compaction-core`: detect serialized body-too-large (413)
/// without tripping on token counts like "413 tokens".
pub fn is_payload_too_large_error(error: &str) -> bool {
    let low = error.to_ascii_lowercase();
    !has_explicit_context_marker(&low)
        && !has_rate_limit_marker(&low)
        && has_payload_size_marker(&low)
}

fn has_explicit_context_marker(low: &str) -> bool {
    low.contains("context length")
        || low.contains("context_length_exceeded")
        || low.contains("prompt_too_large")
        || low.contains("context is too large")
        || low.contains("context window")
        || low.contains("maximum context")
        || low.contains("max context")
        || low.contains("prompt is too long")
        || low.contains("input is too long")
}

fn has_rate_limit_marker(low: &str) -> bool {
    ["rate limit", "rate_limit", "too many requests", "tokens per min", "tokens/min"]
        .iter()
        .any(|m| low.contains(m))
        || has_http_status(low, "429")
}

fn has_payload_size_marker(low: &str) -> bool {
    low.contains("request_too_large")
        || low.contains("request too large")
        || low.contains("payload too large")
        || low.contains("request entity too large")
        || low.contains("request exceeds the maximum size")
        || low.contains("exceeds the maximum size")
        || has_http_status(low, "413")
        || (contains_independent_status_code(low, "413") && !low.contains("tokens"))
}

fn has_http_status(low: &str, code: &str) -> bool {
    low.match_indices(code).any(|(i, _)| {
        let prefix = low[..i].trim_end();
        let suffix = &low[i + code.len()..];
        (prefix.is_empty()
            || ["http", "api error", "api error (", "status", "status:"]
                .iter()
                .any(|p| prefix.ends_with(p)))
            && !suffix.starts_with(|c: char| c.is_ascii_alphanumeric())
    })
}

fn contains_independent_status_code(haystack: &str, code: &str) -> bool {
    let bytes = haystack.as_bytes();
    haystack.match_indices(code).any(|(start, _)| {
        let before_ok = start == 0 || !bytes[start - 1].is_ascii_digit();
        let end = start + code.len();
        let after_ok = end == bytes.len() || !bytes[end].is_ascii_digit();
        before_ok && after_ok
    })
}

fn classify_400(name: &str, body: &str) -> ProviderError {
    let low = body.to_ascii_lowercase();
    if low.contains("content_filter") || low.contains("content policy") {
        return ProviderError::Request {
            provider: name.to_string(),
            status: 400,
            body: format!("content filter: {}", truncate(body, 200)),
        };
    }
    if is_context_limit_error(body) {
        ProviderError::ContextTooLong {
            provider: name.to_string(),
        }
    } else {
        ProviderError::Request {
            provider: name.to_string(),
            status: 400,
            body: truncate(body, 200),
        }
    }
}

fn classify_200_error(name: &str, data: &Value, key: &str, now: f64) -> ProviderError {
    let err = data.get("error").unwrap_or(&Value::Null);
    let (msg_raw, code) = if let Some(s) = err.as_str() {
        (s.to_string(), 0u16)
    } else if let Some(o) = err.as_object() {
        let m = o
            .get("message")
            .or_else(|| o.get("detail"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let c = o.get("code").and_then(Value::as_u64).unwrap_or(0) as u16;
        (m, c)
    } else {
        (String::new(), 0u16)
    };
    let msg = truncate(&redact_with_key(&msg_raw, key), 200);
    let low = msg.to_ascii_lowercase();
    if code == 429 || low.contains("rate limit") || low.contains("rate-limit") || low.contains("too many requests") {
        let dw = daily_cap_wait(&msg, now);
        return ProviderError::RateLimited {
            provider: name.to_string(),
            retry_after_secs: dw,
            message: msg,
            daily: dw > 0.0,
        };
    }
    if code == 401 || code == 403 || low.contains("api key") || low.contains("unauthor") {
        if low.contains("quota") || low.contains("billing") || low.contains("insufficient") {
            return ProviderError::Billing {
                provider: name.to_string(),
                message: msg,
            };
        }
        return ProviderError::Auth {
            provider: name.to_string(),
        };
    }
    if low.contains("quota") || low.contains("billing") || low.contains("insufficient") {
        return ProviderError::Billing {
            provider: name.to_string(),
            message: msg,
        };
    }
    if matches!(code, 400 | 404 | 409 | 413 | 422) {
        return ProviderError::Request {
            provider: name.to_string(),
            status: code,
            body: msg,
        };
    }
    ProviderError::Server {
        provider: name.to_string(),
        status: 200,
        retry_after_secs: 0.0,
        message: msg,
    }
}

fn is_retired_model(body: &str) -> bool {
    let low = body.to_ascii_lowercase();
    (low.contains("model") && low.contains("not found"))
        || low.contains("no such model")
        || low.contains("retired")
        || low.contains("decommissioned")
        || low.contains("no provider serves")
        || low.contains("no longer available")
        || low.contains("no endpoints found")
}

fn err_words(body: &str, key: &str) -> String {
    let Ok(data) = serde_json::from_str::<Value>(body) else {
        return String::new();
    };
    let raw = if let Some(err) = data.get("error") {
        if let Some(s) = err.as_str() {
            s
        } else {
            err.get("message")
                .or_else(|| err.get("detail"))
                .and_then(Value::as_str)
                .unwrap_or("")
        }
    } else {
        data.get("message")
            .or_else(|| data.get("detail"))
            .and_then(Value::as_str)
            .unwrap_or("")
    };
    truncate(&redact_with_key(raw, key), 200)
}

fn truncate(s: &str, max_chars: usize) -> String {
    s.chars().take(max_chars).collect()
}

/// How hard a front turn thinks (Python `_apply_reasoning`). Thinking models
/// default to thinking, which costs seconds on a one-line question; job
/// requests keep the provider's own default.
fn apply_reasoning(p: &ProviderConfig, req: &ChatRequest, front: &str, body: &mut Value) {
    if req.background {
        return;
    }
    let lists = |level: &str| p.reasoning_levels.iter().any(|l| l == level);
    let asked = req.reasoning_level.as_deref().filter(|l| lists(l));
    let level = match asked {
        Some(level) => Some(level),
        None if req.light && lists("none") => Some("none"),
        None if lists(front) => Some(front),
        None => None,
    };
    if let Some(level) = level {
        body["reasoning_effort"] = json!(level);
        if asked.is_some() && p.base_url.contains("openrouter") {
            body["reasoning"] = json!({ "effort": level });
        }
        if level == "none" && p.base_url.contains("integrate.api.nvidia.com") {
            body["chat_template_kwargs"] = json!({ "enable_thinking": false });
        }
    } else if req.light && p.base_url.contains("api.z.ai") {
        body["thinking"] = json!({ "type": "disabled" });
    }
}

/// The request shape of one message: text, or text and pictures.
fn wire_message(m: &stick_core::types::Message) -> Value {
    let mut out = serde_json::to_value(m).unwrap_or(Value::Null);
    if !m.images.is_empty() {
        let mut parts = vec![json!({ "type": "text", "text": m.content })];
        parts.extend(
            m.images
                .iter()
                .map(|url| json!({ "type": "image_url", "image_url": { "url": url } })),
        );
        out["content"] = Value::Array(parts);
    }
    out
}

/// With no configured model that can see, the pictures come out and the model
/// is told so: a turn that could never succeed would otherwise fail for ever.
fn blind(req: &mut ChatRequest) {
    for m in &mut req.messages {
        if !m.images.is_empty() {
            m.images.clear();
            m.content.push_str(
                "\n[A picture was attached, but no configured model can see pictures. Say so plainly; do not guess what is in it.]",
            );
        }
    }
}

/// A copy of the request with credentials taken out of every text field.
/// Pictures are left alone.
fn scrubbed(req: &ChatRequest) -> ChatRequest {
    fn clean(text: &mut String) {
        if text.len() >= 8 {
            *text = stick_safety::redact::redact_egress(text);
        }
    }
    let mut out = req.clone();
    for m in &mut out.messages {
        clean(&mut m.content);
        for call in &mut m.tool_calls {
            clean(&mut call.function.arguments);
        }
    }
    out
}

#[cfg(test)]
mod scrub_tests {
    use super::*;

    #[test]
    fn a_blind_setup_hears_that_there_was_a_picture() {
        let mut msg = stick_core::Message::user("what is this?");
        msg.images = vec!["data:image/png;base64,iVBORw0KGgo=".to_string()];
        let mut req = ChatRequest {
            messages: vec![msg],
            ..Default::default()
        };
        blind(&mut req);
        assert!(req.messages[0].images.is_empty());
        assert!(req.messages[0].content.contains("can see pictures"));
    }

    #[test]
    fn a_pasted_token_never_reaches_a_provider() {
        let token = concat!("gh", "p_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789");
        let mut msg = stick_core::Message::user(format!("use {token} for the repo"));
        msg.images = vec!["data:image/png;base64,iVBORw0KGgo=".to_string()];
        let mut said = stick_core::Message::user("ok then");
        said.tool_calls = vec![stick_core::ToolCall {
            id: "c1".to_string(),
            kind: "function".to_string(),
            function: stick_core::types::ToolCallFunction {
                name: "shell".to_string(),
                arguments: format!("{{\"command\":\"echo {token}\"}}"),
            },
        }];
        let req = ChatRequest {
            messages: vec![msg, said],
            ..Default::default()
        };
        let out = scrubbed(&req);
        assert!(!format!("{:?}", out.messages).contains(token), "{:?}", out.messages);
        assert_eq!(out.messages[0].images, req.messages[0].images);
        assert_eq!(out.messages[1].content, "ok then");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use stick_core::env::MapEnv;
    use stick_core::{FakeClock, Message};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    async fn spawn_fake_openai(
        responses: Vec<(u16, Vec<(&'static str, &'static str)>, String)>,
    ) -> (String, Arc<AtomicUsize>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let hits = Arc::new(AtomicUsize::new(0));
        let hits_c = Arc::clone(&hits);
        let queue = Arc::new(Mutex::new(std::collections::VecDeque::from(responses)));
        tokio::spawn(async move {
            loop {
                let Ok((mut sock, _)) = listener.accept().await else {
                    break;
                };
                let hits_c = Arc::clone(&hits_c);
                let queue = Arc::clone(&queue);
                tokio::spawn(async move {
                    let mut buf = vec![0u8; 65536];
                    let _ = sock.read(&mut buf).await;
                    hits_c.fetch_add(1, Ordering::SeqCst);
                    let (status, hdrs, body) = queue
                        .lock()
                        .unwrap()
                        .pop_front()
                        .unwrap_or((500, vec![], "{\"error\":\"exhausted\"}".to_string()));
                    let mut resp = format!(
                        "HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n",
                        body.len()
                    );
                    for (k, v) in hdrs {
                        resp.push_str(&format!("{k}: {v}\r\n"));
                    }
                    resp.push_str("\r\n");
                    resp.push_str(&body);
                    let _ = sock.write_all(resp.as_bytes()).await;
                });
            }
        });
        (format!("http://{addr}/v1"), hits)
    }

    fn mk_provider(name: &str, url: &str, key_env: &str, model: &str) -> ProviderConfig {
        ProviderConfig {
            name: name.to_string(),
            base_url: url.to_string(),
            api_key_env: key_env.to_string(),
            model: model.to_string(),
            max_tokens: 256,
            vision: false,
            cooldown_429: 60,
            cooldown_5xx: 30,
            timeout: 10,
            first_byte_timeout: 5,
            light: false,
            rpm: 0,
            tpm: 0,
            rpd: 0,
            tpd: 0,
            price_in: 0.0,
            price_out: 0.0,
            price_from_catalog: true,
            keyless: false,
            context: 0,
            max_inflight: 0,
            account: String::new(),
            enabled: true,
            reasoning_levels: vec![],
            catalog: false,
            auth_style: "bearer".to_string(),
            extra_headers: BTreeMap::new(),
            models: vec![],
        }
    }

    #[tokio::test]
    async fn fails_over_on_429_and_skips_cooling_provider_until_expiry() {
        let (u1, h1) = spawn_fake_openai(vec![
            (
                429,
                vec![("Retry-After", "120")],
                r#"{"error":{"message":"slow down"}}"#.to_string(),
            ),
            (
                200,
                vec![],
                r#"{"choices":[{"message":{"content":"from p1 after cooldown"},"finish_reason":"stop"}]}"#.to_string(),
            ),
        ])
        .await;
        let (u2, h2) = spawn_fake_openai(vec![
            (
                200,
                vec![],
                r#"{"choices":[{"message":{"content":"from p2"},"finish_reason":"stop"}]}"#.to_string(),
            ),
            (
                200,
                vec![],
                r#"{"choices":[{"message":{"content":"from p2 again"},"finish_reason":"stop"}]}"#.to_string(),
            ),
        ])
        .await;

        let clock = Arc::new(FakeClock::new(1_700_000_000.0));
        let env = Arc::new(MapEnv::from_pairs([("K1", "key-one-1234"), ("K2", "key-two-5678")]));
        let chain = ProviderChain::new(
            vec![
                mk_provider("p1", &u1, "K1", "m1"),
                mk_provider("p2", &u2, "K2", "m2"),
            ],
            BTreeMap::new(),
            env,
            clock.clone(),
            None,
        )
        .unwrap();

        let req = ChatRequest {
            messages: vec![Message::user("hi")],
            ..Default::default()
        };
        let r1 = chain.chat(&req).await.unwrap();
        assert_eq!(r1.content, "from p2");
        assert_eq!(r1.provider, "p2");
        assert_eq!(h1.load(Ordering::SeqCst), 1);
        assert_eq!(h2.load(Ordering::SeqCst), 1);

        // Within 120s cooldown: p1 must be skipped completely.
        clock.advance(Duration::from_secs(60));
        let r2 = chain.chat(&req).await.unwrap();
        assert_eq!(r2.content, "from p2 again");
        assert_eq!(h1.load(Ordering::SeqCst), 1);
        assert_eq!(h2.load(Ordering::SeqCst), 2);

        // After cooldown expires: p1 is retried and succeeds.
        clock.advance(Duration::from_secs(65));
        let r3 = chain.chat(&req).await.unwrap();
        assert_eq!(r3.content, "from p1 after cooldown");
        assert_eq!(h1.load(Ordering::SeqCst), 2);
    }

    #[test]
    fn parses_sse_body_and_non_finite_retry_after() {
        let p = mk_provider("p1", "http://127.0.0.1/v1", "K", "m1");
        let sse = "data: {\"choices\":[{\"delta\":{\"content\":\"hel\"}}]}\n\n\
                   data: {\"choices\":[{\"delta\":{\"content\":\"lo\"},\"finish_reason\":\"stop\"}]}\n\n\
                   data: [DONE]\n";
        let out = parse_sse_completion(&p, sse).unwrap();
        assert_eq!(out.content, "hello");

        let mut hdrs = HeaderMap::new();
        hdrs.insert("retry-after", HeaderValue::from_static("nan"));
        assert_eq!(parse_retry_after_headers(&hdrs, 100.0), 0.0);
        hdrs.insert("retry-after", HeaderValue::from_static("inf"));
        assert_eq!(parse_retry_after_headers(&hdrs, 100.0), 0.0);
    }

    #[test]
    fn classifies_daily_cap_and_permanent_400() {
        let wait = daily_cap_wait("free-models-per-day exceeded", 86_300.0);
        assert!(wait >= 60.0);
        assert!(matches!(
            classify_400("p", "maximum context length exceeded"),
            ProviderError::ContextTooLong { .. }
        ));
        assert!(matches!(
            classify_400("p", "invalid parameter foo"),
            ProviderError::Request { status: 400, .. }
        ));
        assert!(!is_payload_too_large_error("token limit exceeded by 413 tokens"));
        assert!(is_context_limit_error("token limit exceeded by 413 tokens"));
        assert!(is_payload_too_large_error("HTTP 413 Request Entity Too Large"));
        assert!(!is_context_limit_error("HTTP 429 rate limit: token limit reached"));
    }

    #[tokio::test]
    async fn daily_exhaustion_benches_key_and_emits_single_event_even_as_only_key() {
        let (u1, _h1) = spawn_fake_openai(vec![(
            429,
            vec![],
            r#"{"error":{"message":"free-models-per-day exceeded"}}"#.to_string(),
        )])
        .await;
        let clock = Arc::new(FakeClock::new(1_766_620_800.0));
        let env = Arc::new(MapEnv::from_pairs([("K1", "secret-key-one-1234")]));
        let chain = ProviderChain::new(
            vec![mk_provider("nim", &u1, "K1", "m1")],
            BTreeMap::new(),
            env,
            clock.clone(),
            None,
        )
        .unwrap();
        let req = ChatRequest {
            messages: vec![Message::user("hi")],
            ..Default::default()
        };
        assert!(chain.chat(&req).await.is_err());
        assert!(chain.available_names(false).is_empty());
        let events = chain.drain_key_out_events();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].label, "nim");
        assert!(events[0].fallback.is_none());
        assert!(chain.key_report().contains("nim: 0 of 1 keys usable"));
        // After reset window elapses, key is usable again.
        clock.advance(Duration::from_secs(86_400));
        assert_eq!(chain.available_names(false), vec!["nim".to_string()]);
    }

    #[tokio::test]
    async fn a_refused_picture_is_taken_out_and_the_call_retried() {
        let (url, _h) = spawn_fake_openai(vec![
            (400, vec![], r#"{"error":{"message":"this model does not support image input"}}"#.to_string()),
            (200, vec![], r#"{"choices":[{"message":{"content":"answered without it"}}]}"#.to_string()),
        ])
        .await;
        let env = Arc::new(MapEnv::from_pairs([("KEY", "secret-key-1234")]));
        let mut p = mk_provider("seeing", &url, "KEY", "some-model");
        p.vision = true;
        let chain = ProviderChain::new(
            vec![p],
            BTreeMap::new(),
            env,
            Arc::new(FakeClock::new(1_766_620_800.0)),
            None,
        )
        .unwrap();
        let mut ask = Message::user("what is this?");
        ask.images = vec!["data:image/png;base64,AAAA".to_string()];
        // A background call gets one attempt; taking the picture out is not one.
        let req = ChatRequest {
            messages: vec![ask],
            background: true,
            ..Default::default()
        };
        assert_eq!(chain.chat(&req).await.unwrap().content, "answered without it");
    }

    #[tokio::test]
    async fn free_tier_providers_are_tried_before_paid() {
        let (u1, _h1) = spawn_fake_openai(vec![(
            200,
            vec![],
            r#"{"choices":[{"message":{"content":"paid"}}]}"#.to_string(),
        )])
        .await;
        let (u2, _h2) = spawn_fake_openai(vec![(
            200,
            vec![],
            r#"{"choices":[{"message":{"content":"free"}}]}"#.to_string(),
        )])
        .await;
        let clock = Arc::new(FakeClock::new(1_766_620_800.0));
        let env = Arc::new(MapEnv::from_pairs([
            ("PAID_KEY", "secret-paid-key-1234"),
            ("FREE_KEY", "secret-free-key-5678"),
        ]));
        // Paid key is configured first; free keyless model is configured last.
        let mut paid = mk_provider("paid", &u1, "PAID_KEY", "paid-model");
        paid.price_in = 2.0;
        paid.price_out = 6.0;
        let mut free = mk_provider("free", &u2, "FREE_KEY", "community-model:free");
        free.price_in = 0.0;
        free.price_out = 0.0;
        free.price_from_catalog = false;
        let chain = ProviderChain::new(
            vec![paid, free],
            BTreeMap::new(),
            env,
            clock,
            None,
        )
        .unwrap();
        assert_eq!(
            chain.available_names(false),
            vec!["free".to_string(), "paid".to_string()]
        );
        let req = ChatRequest {
            messages: vec![Message::user("hi")],
            ..Default::default()
        };
        let out = chain.chat(&req).await.unwrap();
        assert_eq!(out.content, "free");
        assert_eq!(out.provider, "free");
    }

    #[tokio::test]
    async fn bad_key_and_billing_report_stuck_for_good_and_tool_tokens_do_not_bench() {
        let (u_auth, _ha) = spawn_fake_openai(vec![(
            401,
            vec![],
            r#"{"error":{"message":"invalid api key"}}"#.to_string(),
        )])
        .await;
        let (u_bill, _hb) = spawn_fake_openai(vec![(
            402,
            vec![],
            r#"{"error":{"message":"insufficient credits"}}"#.to_string(),
        )])
        .await;
        let (u_tok, _ht) = spawn_fake_openai(vec![(
            200,
            vec![],
            r#"{"choices":[{"message":{"content":"<|tool_call|>calendar_list<|tool_call_arg|>day<|tool_call_arg|>today<|tool_call_close|>"}}]}"#.to_string(),
        )])
        .await;
        let env = Arc::new(MapEnv::from_pairs([("K1", "secret-key-one-1234")]));
        let clock = Arc::new(FakeClock::new(1_766_620_800.0));
        let req = ChatRequest {
            messages: vec![Message::user("hi")],
            ..Default::default()
        };

        let c_auth = ProviderChain::new(vec![mk_provider("a", &u_auth, "K1", "m")], BTreeMap::new(), env.clone(), clock.clone(), None).unwrap();
        let e_auth = c_auth.chat(&req).await.unwrap_err();
        assert_eq!(c_auth.stuck_for_good().map(|(k, _)| k), Some("key"));
        assert!(matches!(e_auth, ProviderError::AllDown { permanent: true, ref kind, .. } if kind == "key"));

        let c_bill = ProviderChain::new(vec![mk_provider("b", &u_bill, "K1", "m")], BTreeMap::new(), env.clone(), clock.clone(), None).unwrap();
        let e_bill = c_bill.chat(&req).await.unwrap_err();
        assert_eq!(c_bill.stuck_for_good().map(|(k, _)| k), Some("credit"));
        assert!(matches!(e_bill, ProviderError::AllDown { permanent: true, ref kind, .. } if kind == "credit"));

        let c_tok = ProviderChain::new(vec![mk_provider("t", &u_tok, "K1", "m")], BTreeMap::new(), env, clock, None).unwrap();
        let e_tok = c_tok.chat(&req).await.unwrap_err();
        assert!(e_tok.to_string().contains("tool_token_leak:"), "{e_tok}");
        assert_eq!(c_tok.available_names(false), vec!["t".to_string()]);
    }
}

#[cfg(test)]
mod budget_tests {
    use super::*;

    #[tokio::test]
    async fn quiet_jobs_stop_at_the_daily_cap() {
        let dir = std::env::temp_dir().join(format!("stick-budget-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let store: Arc<dyn Store> = Arc::new(stick_store::SqliteStore::open(&dir).unwrap());
        stick_store::usage::set_budget(store.as_ref(), None, Some(10)).unwrap();
        let chain = ProviderChain::new(
            Vec::new(),
            BTreeMap::new(),
            Arc::new(OsEnv),
            Arc::new(SystemClock),
            Some(Arc::clone(&store)),
        )
        .unwrap();
        let p: ProviderConfig = stick_core::Config::parse_str(
            "providers:\n  - name: a\n    base_url: http://127.0.0.1:1/v1\n    model: m\nservices:\n  app_api: true\n",
            false,
            &OsEnv,
        )
        .unwrap()
        .providers
        .remove(0);
        let out = ChatResponse {
            content: "x".repeat(400),
            ..Default::default()
        };
        chain.record_usage(&p, &ChatRequest::default(), &out);
        let quiet = ChatRequest {
            background: true,
            ..Default::default()
        };
        let err = chain.chat(&quiet).await.expect_err("over the cap");
        assert!(err.to_string().contains("usage budget"), "{err}");
        let asked = chain.chat(&ChatRequest::default()).await.expect_err("no providers");
        assert!(!asked.to_string().contains("usage budget"), "{asked}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
