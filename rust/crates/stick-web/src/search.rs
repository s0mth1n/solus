//! Web search provider chain.
//!
//! Ported from `backend/stick/search.py`, plus the keyless HTML engine layer
//! and the reranking/rescue rules from `backend/stick/tools.py`.
//!
//! Hard constraint: nothing may require an account, signup or API key. The
//! chain is ddgs (keyless, the DuckDuckGo HTML endpoint in Rust - see
//! NOTES.md) plus a self-hosted SearXNG or the keyless Keenable endpoint, and
//! the keyless HTML engines are the final net. The ORDER IS CONFIG, never
//! code: `chain` reorders or drops providers without a deploy.
//!
//! An empty answer is not a failure: it says something about the query, not
//! about the provider, so it never cools that provider.

use crate::egress::{Egress, GetOptions};
use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const DEFAULT_KEENABLE_URL: &str = "https://api.keenable.ai/v1/search/public";
pub const DDG_HTML_URL: &str = "https://html.duckduckgo.com/html/";

/// Where the chain gets its settings.
#[derive(Debug, Clone)]
pub struct SearchConfig {
    pub chain: Vec<String>,
    pub results_max: usize,
    pub budget: Duration,
    pub cooldown: Duration,
    pub ddgs_enabled: bool,
    pub ddgs_backoff: Duration,
    pub ddgs_max_wait: Duration,
    pub ddgs_retry_variants: usize,
    pub keenable_url: String,
    pub searxng_url: String,
}

impl Default for SearchConfig {
    fn default() -> Self {
        Self {
            chain: vec!["ddgs".into(), "keenable".into()],
            results_max: 6,
            budget: Duration::from_secs(9),
            cooldown: Duration::from_secs(300),
            ddgs_enabled: true,
            ddgs_backoff: Duration::from_secs(5),
            ddgs_max_wait: Duration::from_secs(20),
            ddgs_retry_variants: 2,
            keenable_url: DEFAULT_KEENABLE_URL.into(),
            searxng_url: String::new(),
        }
    }
}

/// Every provider failed or was skipped, or the provider answered emptily.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum SearchError {
    /// Every provider in the chain failed or was skipped.
    #[error("{0}")]
    Down(String),
    /// The provider answered, and its answer was empty. Never trips a cooldown.
    #[error("{0}")]
    Empty(String),
}

impl SearchError {
    pub fn is_empty_answer(&self) -> bool {
        matches!(self, SearchError::Empty(_))
    }
}

/// One row a provider returns.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RawResult {
    pub title: String,
    pub url: String,
    pub snippet: String,
}

fn collapse(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn cap_chars(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// The provider contract: formatted lines "- title: url - snippet".
pub fn lines(results: &[RawResult]) -> Vec<String> {
    let mut out = Vec::new();
    for r in results {
        let title = cap_chars(&collapse(&r.title), 140);
        let url = r.url.trim();
        let snippet = cap_chars(&collapse(&r.snippet), 300);
        if !title.is_empty() && !url.is_empty() {
            if snippet.is_empty() {
                out.push(format!("- {title}: {url}"));
            } else {
                out.push(format!("- {title}: {url} - {snippet}"));
            }
        }
    }
    out
}

/// Retry diversity: the first retry re-quotes the distinctive terms, the
/// second strips filler down to content words.
pub fn ddgs_variants(query: &str, retry_variants: usize) -> Vec<String> {
    let mut variants = vec![query.to_string()];
    if retry_variants > 0 {
        let words: Vec<&str> = query.split_whitespace().collect();
        if words.len() > 1 {
            let quoted = words
                .iter()
                .take(6)
                .map(|w| {
                    if w.chars().count() > 5 {
                        format!("\"{w}\"")
                    } else {
                        w.to_string()
                    }
                })
                .collect::<Vec<_>>()
                .join(" ");
            variants.push(quoted);
        }
        let content: Vec<&str> = words
            .iter()
            .copied()
            .filter(|w| w.chars().count() > 4)
            .collect();
        if content.len() > 1 && content.len() < words.len() {
            variants.push(content.iter().take(6).copied().collect::<Vec<_>>().join(" "));
        }
    }
    variants.truncate(1 + retry_variants);
    variants
}

#[async_trait]
pub trait SearchProvider: Send + Sync {
    fn name(&self) -> &'static str;
    fn available(&self, cfg: &SearchConfig) -> bool;
    async fn search(&self, query: &str, cfg: &SearchConfig) -> Result<Vec<String>, SearchError>;
}

fn endpoint_host(url: &str) -> Vec<String> {
    let h = crate::host_of(url);
    if h.is_empty() {
        Vec::new()
    } else {
        vec![h]
    }
}

fn get_opts(allowed: Vec<String>, timeout: Duration) -> GetOptions {
    GetOptions {
        allowed,
        timeout,
        headers: vec![("User-Agent".into(), "Stick/1.0".into())],
        ..Default::default()
    }
}

// ---------------------------------------------------------------- ddgs
/// Keyless DuckDuckGo HTML, with pacing of its own: exponential backoff per
/// query key on failure, and two waits never closer than one second.
pub struct DdgProvider {
    egress: Egress,
    endpoint: String,
    pacing: Mutex<Pacing>,
}

#[derive(Default)]
struct Pacing {
    last_call: Option<Instant>,
    backoff: HashMap<String, Instant>,
}

impl DdgProvider {
    pub fn new(egress: Egress) -> Self {
        Self {
            egress,
            endpoint: DDG_HTML_URL.into(),
            pacing: Mutex::new(Pacing::default()),
        }
    }

    pub fn with_endpoint(mut self, endpoint: &str) -> Self {
        self.endpoint = endpoint.to_string();
        self
    }

    fn wait_for(&self, key: &str, cfg: &SearchConfig) -> Duration {
        let now = Instant::now();
        let pacing = self.pacing.lock().unwrap();
        let mut wait = Duration::ZERO;
        if let Some(until) = pacing.backoff.get(key) {
            if *until > now {
                wait = (*until - now).min(cfg.ddgs_max_wait);
            }
        }
        if let Some(last) = pacing.last_call {
            let gap = now.saturating_duration_since(last);
            if gap < Duration::from_secs(1) {
                let spacing = Duration::from_secs(1) - gap;
                if spacing > wait {
                    wait = spacing;
                }
            }
        }
        wait
    }

    fn mark_call(&self) {
        self.pacing.lock().unwrap().last_call = Some(Instant::now());
    }

    fn mark_failure(&self, key: &str, attempt: usize, cfg: &SearchConfig) {
        let factor = 2u32.saturating_pow(attempt as u32);
        let until = Instant::now() + cfg.ddgs_backoff.saturating_mul(factor);
        self.pacing.lock().unwrap().backoff.insert(key.into(), until);
    }
}

#[async_trait]
impl SearchProvider for DdgProvider {
    fn name(&self) -> &'static str {
        "ddgs"
    }

    fn available(&self, cfg: &SearchConfig) -> bool {
        cfg.ddgs_enabled
    }

    async fn search(&self, query: &str, cfg: &SearchConfig) -> Result<Vec<String>, SearchError> {
        let variants = ddgs_variants(query, cfg.ddgs_retry_variants);
        let mut last: Option<SearchError> = None;
        let mut all_empty = true;
        let allowed = endpoint_host(&self.endpoint);
        for (i, variant) in variants.iter().enumerate() {
            let key = variant.to_lowercase();
            let wait = self.wait_for(&key, cfg);
            if !wait.is_zero() {
                tokio::time::sleep(wait).await;
            }
            self.mark_call();
            let mut url = format!("{}?q=", self.endpoint.trim_end_matches('/'));
            url.push_str(&percent_encode(variant));
            let opts = get_opts(allowed.clone(), cfg.budget);
            let fetched = tokio::time::timeout(cfg.budget, self.egress.guarded_get(&url, &opts)).await;
            let resp = match fetched {
                Err(_) => {
                    self.mark_failure(&key, i, cfg);
                    last = Some(SearchError::Down("ddgs: timed out".into()));
                    all_empty = false;
                    continue;
                }
                Ok(Err(e)) => {
                    self.mark_failure(&key, i, cfg);
                    last = Some(SearchError::Down(format!("ddgs: {}", e.why)));
                    all_empty = false;
                    continue;
                }
                Ok(Ok(r)) => r,
            };
            if resp.status == 403 || resp.status == 429 || resp.status >= 500 {
                self.mark_failure(&key, i, cfg);
                last = Some(SearchError::Down(format!("ddgs: {}", resp.status)));
                all_empty = false;
                continue;
            }
            let rows = parse_ddg_rows(&resp.text());
            let got = lines(&rows);
            if !got.is_empty() {
                return Ok(got);
            }
            last = Some(SearchError::Empty("ddgs: empty".into()));
        }
        if all_empty {
            Err(SearchError::Empty(
                last.map(|e| e.to_string())
                    .unwrap_or_else(|| "ddgs: empty".into()),
            ))
        } else {
            Err(last.unwrap_or_else(|| SearchError::Down("ddgs: down".into())))
        }
    }
}

// ------------------------------------------------------------ keenable
/// Keenable keyless public search. `X-Keenable-Title` is required (400
/// missing_app_title without it). 400/402/403 are deterministic: hop, never
/// retry unchanged. 429/5xx raise into the chain's cooldown.
pub struct KeenableProvider {
    egress: Egress,
}

impl KeenableProvider {
    pub fn new(egress: Egress) -> Self {
        Self { egress }
    }
}

#[async_trait]
impl SearchProvider for KeenableProvider {
    fn name(&self) -> &'static str {
        "keenable"
    }

    fn available(&self, cfg: &SearchConfig) -> bool {
        !cfg.keenable_url.is_empty()
    }

    async fn search(&self, query: &str, cfg: &SearchConfig) -> Result<Vec<String>, SearchError> {
        let body = json!({"query": query, "max_results": cfg.results_max}).to_string();
        let mut opts = get_opts(endpoint_host(&cfg.keenable_url), cfg.budget);
        opts.headers.push(("X-Keenable-Title".into(), "Stick".into()));
        let resp = self
            .egress
            .guarded_post_json(&cfg.keenable_url, body.into_bytes(), &opts)
            .await
            .map_err(|e| SearchError::Down(format!("keenable: {}", e.why)))?;
        if matches!(resp.status, 400 | 402 | 403) {
            return Err(SearchError::Down(format!(
                "keenable: deterministic {}",
                resp.status
            )));
        }
        if resp.status == 429 || resp.status >= 500 {
            return Err(SearchError::Down(format!("keenable: {}", resp.status)));
        }
        if resp.status >= 400 {
            return Err(SearchError::Down(format!("keenable: {}", resp.status)));
        }
        let data: Value = serde_json::from_str(&resp.text())
            .map_err(|_| SearchError::Down("keenable: no-json".into()))?;
        // Python calls `.get` on the decoded answer, so JSON that is not an
        // object is a failure (a cooldown), not an empty answer.
        if !data.is_object() {
            return Err(SearchError::Down("keenable: no-json".into()));
        }
        if matches!(data.get("results"), Some(v) if !v.is_array()) {
            return Err(SearchError::Down("keenable: no-json".into()));
        }
        let rows: Vec<RawResult> = data
            .get("results")
            .and_then(|v| v.as_array())
            .map(|a| {
                a.iter()
                    .take(cfg.results_max)
                    .map(|x| RawResult {
                        title: x.get("title").and_then(|v| v.as_str()).unwrap_or("").into(),
                        url: x.get("url").and_then(|v| v.as_str()).unwrap_or("").into(),
                        snippet: x
                            .get("snippet")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .into(),
                    })
                    .collect()
            })
            .unwrap_or_default();
        let got = lines(&rows);
        if got.is_empty() {
            Err(SearchError::Empty("keenable: empty".into()))
        } else {
            Ok(got)
        }
    }
}

// ------------------------------------------------------------- searxng
pub struct SearxngProvider {
    egress: Egress,
}

impl SearxngProvider {
    pub fn new(egress: Egress) -> Self {
        Self { egress }
    }
}

#[async_trait]
impl SearchProvider for SearxngProvider {
    fn name(&self) -> &'static str {
        "searxng"
    }

    fn available(&self, cfg: &SearchConfig) -> bool {
        !cfg.searxng_url.is_empty()
    }

    async fn search(&self, query: &str, cfg: &SearchConfig) -> Result<Vec<String>, SearchError> {
        let url = format!(
            "{}/search?format=json&q={}",
            cfg.searxng_url.trim_end_matches('/'),
            percent_encode(query).replace('+', "%20")
        );
        let resp = self
            .egress
            .guarded_get(&url, &get_opts(endpoint_host(&url), cfg.budget))
            .await
            .map_err(|e| SearchError::Down(format!("searxng: {}", e.why)))?;
        if resp.status >= 400 {
            return Err(SearchError::Down(format!("searxng: {}", resp.status)));
        }
        let data: Value = serde_json::from_str(&resp.text())
            .map_err(|_| SearchError::Down("searxng: no-json".into()))?;
        if !data.is_object() || matches!(data.get("results"), Some(v) if !v.is_array()) {
            return Err(SearchError::Down("searxng: no-json".into()));
        }
        let rows: Vec<RawResult> = data
            .get("results")
            .and_then(|v| v.as_array())
            .map(|a| {
                a.iter()
                    .take(cfg.results_max)
                    .map(|x| RawResult {
                        title: x.get("title").and_then(|v| v.as_str()).unwrap_or("").into(),
                        url: x.get("url").and_then(|v| v.as_str()).unwrap_or("").into(),
                        snippet: x.get("content").and_then(|v| v.as_str()).unwrap_or("").into(),
                    })
                    .collect()
            })
            .unwrap_or_default();
        let got = lines(&rows);
        if got.is_empty() {
            Err(SearchError::Empty("searxng: empty".into()))
        } else {
            Ok(got)
        }
    }
}

// ---------------------------------------------------------------- chain
/// The live chain order from config; unknown names are ignored.
pub fn chain_providers(cfg: &SearchConfig) -> Vec<String> {
    let known = ["ddgs", "keenable", "searxng"];
    // An empty list is "unset", as an empty `web_search_chain` is in Python:
    // it falls back to the keyless pair rather than trying nobody.
    let default: Vec<String> = vec!["ddgs".to_string(), "keenable".to_string()];
    let order: &[String] = if cfg.chain.is_empty() {
        &default
    } else {
        &cfg.chain
    };
    order
        .iter()
        .filter(|n| known.contains(&n.as_str()))
        .cloned()
        .collect()
}

/// Walks the configured chain. Returns (lines, provider). `Empty` when every
/// provider answered emptily, `Down` when anything failed.
pub struct SearchChain {
    cfg: SearchConfig,
    providers: Vec<Arc<dyn SearchProvider>>,
    cooldown: Mutex<HashMap<String, Instant>>,
}

impl SearchChain {
    /// The production chain, with the guard shared by every provider.
    pub fn new(cfg: SearchConfig, egress: Egress) -> Self {
        let providers: Vec<Arc<dyn SearchProvider>> = vec![
            Arc::new(DdgProvider::new(egress.clone())),
            Arc::new(KeenableProvider::new(egress.clone())),
            Arc::new(SearxngProvider::new(egress)),
        ];
        Self {
            cfg,
            providers,
            cooldown: Mutex::new(HashMap::new()),
        }
    }

    /// A chain of injected providers, for tests and for a caller that owns
    /// its own search backends.
    pub fn with_providers(cfg: SearchConfig, providers: Vec<Arc<dyn SearchProvider>>) -> Self {
        Self {
            cfg,
            providers,
            cooldown: Mutex::new(HashMap::new()),
        }
    }

    pub fn config(&self) -> &SearchConfig {
        &self.cfg
    }

    /// The provider order this chain will try.
    pub fn order(&self) -> Vec<String> {
        let known = chain_providers(&self.cfg);
        known
    }

    fn cooling(&self, name: &str, now: Instant) -> bool {
        self.cooldown
            .lock()
            .unwrap()
            .get(name)
            .map(|until| *until > now)
            .unwrap_or(false)
    }

    fn trip(&self, name: &str) {
        self.cooldown
            .lock()
            .unwrap()
            .insert(name.into(), Instant::now() + self.cfg.cooldown);
    }

    /// Forget every cooldown. A test hook and a boot hook.
    pub fn reset_cooldowns(&self) {
        self.cooldown.lock().unwrap().clear();
    }

    pub async fn search(&self, query: &str) -> Result<(Vec<String>, String), SearchError> {
        let wanted = chain_providers(&self.cfg);
        let mut errors: Vec<String> = Vec::new();
        let mut empty: Vec<String> = Vec::new();
        for name in &wanted {
            // THE ORDER IS CONFIG, NEVER THE PROVIDER VECTOR: walk the names
            // the config asked for and look up each provider by name.
            let Some(provider) = self.providers.iter().find(|p| p.name() == name) else {
                continue;
            };
            if self.cooling(name, Instant::now()) || !provider.available(&self.cfg) {
                continue;
            }
            match provider.search(query, &self.cfg).await {
                Ok(lines) if !lines.is_empty() => {
                    return Ok((lines, name.to_string()));
                }
                Ok(_) => empty.push(name.to_string()),
                Err(SearchError::Empty(_)) => empty.push(name.to_string()),
                Err(SearchError::Down(_)) => {
                    self.trip(name);
                    errors.push(name.to_string());
                }
            }
        }
        if !empty.is_empty() && errors.is_empty() {
            Err(SearchError::Empty(
                empty
                    .iter()
                    .map(|n| format!("{n}: empty"))
                    .collect::<Vec<_>>()
                    .join(", "),
            ))
        } else {
            let mut parts: Vec<String> = errors.iter().map(|n| format!("{n}: down")).collect();
            parts.extend(empty.iter().map(|n| format!("{n}: empty")));
            if parts.is_empty() {
                parts.push("no providers available".into());
            }
            Err(SearchError::Down(parts.join(", ")))
        }
    }
}

// ---------------------------------------------------------------- ranking
const STOP: &[&str] = &[
    "the", "and", "for", "with", "how", "what", "who", "why", "that", "this", "from", "are",
    "you", "can", "best", "new", "use", "get", "about", "into", "your", "was", "has", "have",
    "does", "its", "duckduckgo", "ddg", "google", "bing", "brave", "yahoo", "search", "web",
    "result", "results", "top", "using", "online", "internet", "please", "find", "show", "look",
    "lookup", "tell", "give",
];

const SOFT_ASK: &[&str] = &[
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec", "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday", "mon", "tue", "tues", "wed", "thu", "thur", "thurs", "fri", "sat",
    "sun", "today", "tomorrow", "tonight", "morning", "afternoon", "evening", "night",
    "midnight", "noon", "ist", "gmt", "utc", "am", "pm", "time", "times", "timing", "timings",
    "schedule", "schedules", "price", "prices", "fare", "fares", "cost", "costs", "cheap",
    "cheapest", "flight", "flights", "train", "trains", "bus", "buses", "hotel", "hotels",
    "ticket", "tickets", "book", "booking", "bookings", "available", "availability", "please",
    "need", "want", "any", "some", "many",
];

fn term_list(text: &str) -> Vec<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"[a-z0-9]{3,}").unwrap());
    let mut out: Vec<String> = Vec::new();
    for m in re.find_iter(&text.to_lowercase()) {
        if !STOP.contains(&m.as_str()) && !out.iter().any(|w| w == m.as_str()) {
            out.push(m.as_str().to_string());
        }
    }
    out
}

/// The words that carry an ask, with a weight: places and specific nouns
/// weigh 1; filler, months, weekdays and clock words weigh a quarter.
pub fn ask_weights(text: &str) -> Vec<(String, f64)> {
    let mut out: Vec<(String, f64)> = Vec::new();
    for w in term_list(text) {
        let weight = if SOFT_ASK.contains(&w.as_str()) { 0.25 } else { 1.0 };
        out.push((w, weight));
    }
    out
}

/// How much of the ask the text speaks to, 0..1 on weighted terms.
pub fn ask_cover(text: &str, ask: &str) -> f64 {
    let weights = ask_weights(ask);
    if weights.is_empty() || text.trim().is_empty() {
        return 0.0;
    }
    let low = text.to_lowercase();
    let got: f64 = weights
        .iter()
        .filter(|(w, _)| low.contains(w.as_str()))
        .map(|(_, v)| v)
        .sum();
    let total: f64 = weights.iter().map(|(_, v)| v).sum();
    let cover = got / total;
    // `sum()` of an empty f64 iterator is -0.0 in Rust, and "-0" is not a
    // share of anything.
    if cover == 0.0 {
        0.0
    } else {
        cover
    }
}

fn is_generic_title(line: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(
            r"(?i)^\s*-?\s*(log ?in|sign ?in|sign ?up|register|home|welcome|index|untitled|just a moment|access denied)\s*(page)?\s*[:|-]",
        )
        .unwrap()
    });
    let body = line.strip_prefix("- ").unwrap_or(line);
    re.is_match(body)
}

/// Rerank search lines "- title: url - snippet" by query-term overlap, drop
/// generic titles that match nothing in the query, and return (lines, note).
pub fn rank_results(query: &str, results: Vec<String>) -> (Vec<String>, String) {
    let weights = ask_weights(query);
    if weights.is_empty() {
        return (results, String::new());
    }
    let total: f64 = weights.iter().map(|(_, v)| v).sum();
    let mut scored: Vec<(f64, usize, String, f64)> = Vec::new();
    for (i, line) in results.iter().enumerate() {
        let low = line.to_lowercase();
        let hit: f64 = weights
            .iter()
            .filter(|(w, _)| low.contains(w.as_str()))
            .map(|(_, v)| v)
            .sum();
        if hit == 0.0 && is_generic_title(line) {
            continue;
        }
        scored.push((hit, i, line.clone(), hit));
    }
    // Descending hit, then original order.
    scored.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1.cmp(&b.1))
    });
    let kept: Vec<String> = scored.iter().map(|s| s.2.clone()).collect();
    if kept.is_empty() {
        return (
            results,
            format!(
                "OFF-TOPIC: no result mentions any of the query words ({}). Say you could not find it.",
                weights.iter().map(|(w, _)| w.as_str()).collect::<Vec<_>>().join(", ")
            ),
        );
    }
    let best = scored[0].3;
    let note = if best == 0.0 {
        format!(
            "OFF-TOPIC: no result mentions any of the query words ({}). Say you could not find it.",
            weights.iter().map(|(w, _)| w.as_str()).collect::<Vec<_>>().join(", ")
        )
    } else if best < (2.0 / 3.0) * total {
        let low = kept[0].to_lowercase();
        let missing: Vec<&str> = weights
            .iter()
            .map(|(w, _)| w.as_str())
            .filter(|w| !low.contains(w))
            .take(4)
            .collect();
        format!(
            "WEAK MATCH: the best result lacks: {}. IT IS PROBABLY OFF-TOPIC. Do not state it as the answer; say you could not find it.",
            missing.join(", ")
        )
    } else {
        String::new()
    };
    (kept, note)
}

const QWORDS: &[&str] = &[
    "what", "when", "where", "which", "whose", "whom", "is", "are", "was", "were", "a", "an",
    "of", "in", "on", "at", "to", "do", "did", "there", "any",
];

/// The broader query to try once when every engine came back empty, or "" when
/// there is nothing to broaden.
pub fn rescue_query(query: &str) -> String {
    static OP: OnceLock<Regex> = OnceLock::new();
    static QUOTES: OnceLock<Regex> = OnceLock::new();
    static EXCLUDED: OnceLock<Regex> = OnceLock::new();
    let op = OP.get_or_init(|| {
        Regex::new(r"(?i)(?:^|\s)-?(?:site|filetype|intitle|inurl|before|after):\S+").unwrap()
    });
    let quotes = QUOTES.get_or_init(|| Regex::new(r#"["\u{201c}\u{201d}]"#).unwrap());
    let excluded = EXCLUDED.get_or_init(|| Regex::new(r"(?:^|\s)-\w+").unwrap());
    let mut q = op.replace_all(query, " ").into_owned();
    q = quotes.replace_all(&q, " ").into_owned();
    q = excluded.replace_all(&q, " ").into_owned();
    let mut words: Vec<String> = q
        .split_whitespace()
        .map(|w| w.trim_matches(|c: char| "?,.!;:".contains(c)).to_string())
        .filter(|w| !w.is_empty())
        .collect();
    if words.len() > 4 {
        words = words
            .into_iter()
            .filter(|w| {
                w.chars().count() > 1
                    && !STOP.contains(&w.to_lowercase().as_str())
                    && !QWORDS.contains(&w.to_lowercase().as_str())
            })
            .take(6)
            .collect();
    }
    let broad = words.join(" ");
    if broad.is_empty() || broad.to_lowercase() == collapse(query).to_lowercase() {
        return String::new();
    }
    broad
}

// ---------------------------------------------------------------- engines
/// One keyless HTML engine: a name, a URL template and a parser.
#[derive(Debug, Clone)]
pub struct Engine {
    pub name: String,
    pub url_template: String,
    /// `None` means the engine answered, but not in the shape its parser
    /// reads (SearXNG with the JSON API switched off). That is a dead engine,
    /// not an empty answer; Python holds it for an hour.
    pub parser: fn(&str) -> Option<Vec<String>>,
}

/// name, url template, parser. All free, no key.
pub fn keyless_engines() -> Vec<Engine> {
    let mut engines = vec![Engine {
        name: "bing".into(),
        url_template: "https://www.bing.com/search?q={q}".into(),
        parser: |t| Some(parse_bing(t)),
    }];
    for host in [
        "searx.be",
        "search.inetol.net",
        "priv.au",
        "paulgo.io",
        "searx.tiekoetter.com",
    ] {
        engines.push(Engine {
            name: format!("searx:{host}"),
            url_template: format!("https://{host}/search?format=json&q={{q}}"),
            parser: |t| try_parse_searx_json(t),
        });
    }
    engines.push(Engine {
        name: "wikipedia".into(),
        url_template:
            "https://en.wikipedia.org/w/api.php?action=query&list=search&srlimit=6&format=json&srsearch={q}"
                .into(),
        parser: |t| try_parse_wiki(t),
    });
    engines.push(Engine {
        name: "ddg".into(),
        url_template: "https://html.duckduckgo.com/html/?q={q}".into(),
        parser: |t| Some(parse_ddg(t)),
    });
    engines.push(Engine {
        name: "ddg-lite".into(),
        url_template: "https://lite.duckduckgo.com/lite/?q={q}".into(),
        parser: |t| Some(parse_ddg_lite(t)),
    });
    engines
}

/// Engine cooldowns and the one budget a single search may spend.
#[derive(Debug, Default)]
pub struct EngineState {
    down: Mutex<HashMap<String, Instant>>,
}

impl EngineState {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn reset(&self) {
        self.down.lock().unwrap().clear();
    }

    fn is_down(&self, name: &str) -> bool {
        self.down
            .lock()
            .unwrap()
            .get(name)
            .map(|until| *until > Instant::now())
            .unwrap_or(false)
    }

    fn hold(&self, name: &str, secs: u64) {
        self.down
            .lock()
            .unwrap()
            .insert(name.into(), Instant::now() + Duration::from_secs(secs));
    }
}

/// One pass over the keyless HTML engines. Returns (lines, errors, empty).
/// The configured chain is tried by the caller first; this is the final net.
pub async fn search_engines(
    egress: &Egress,
    engines: &[Engine],
    state: &EngineState,
    query: &str,
    allowed: &[String],
) -> (Option<Vec<String>>, Vec<String>, bool) {
    let q = percent_encode(query);
    let mut errors: Vec<String> = Vec::new();
    let mut empty = false;
    let start = Instant::now();
    for engine in engines {
        if state.is_down(&engine.name) {
            continue;
        }
        if start.elapsed() > Duration::from_secs(9) {
            errors.push("time budget spent".into());
            break;
        }
        let url = engine.url_template.replace("{q}", &q);
        let opts = GetOptions {
            allowed: if allowed.is_empty() {
                endpoint_host(&url)
            } else {
                allowed.to_vec()
            },
            timeout: Duration::from_secs(10),
            headers: vec![("User-Agent".into(), crate::webread::UA.into())],
            ..Default::default()
        };
        let resp = match egress.guarded_get(&url, &opts).await {
            Ok(r) => r,
            Err(e) => {
                state.hold(&engine.name, 300);
                // The refusal's own sentence names the address it judged, so
                // the error list says why the engine was not used.
                errors.push(format!("{}:refused ({})", engine.name, e.text));
                continue;
            }
        };
        if resp.status == 403 || resp.status == 429 || resp.status >= 500 {
            state.hold(&engine.name, 60);
            errors.push(format!("{}:{}", engine.name, resp.status));
            continue;
        }
        let Some(parsed) = (engine.parser)(&resp.text()) else {
            state.hold(&engine.name, 3600);
            errors.push(format!("{}:no-json", engine.name));
            continue;
        };
        let results: Vec<String> = parsed.into_iter().take(6).collect();
        if results.is_empty() {
            empty = true;
            continue;
        }
        return (Some(results), errors, empty);
    }
    (None, errors, empty)
}

/// Rows from the DuckDuckGo HTML result page, with the snippet when the page
/// carries one.
pub fn parse_ddg_rows(text: &str) -> Vec<RawResult> {
    static RE: OnceLock<Regex> = OnceLock::new();
    static SNIP: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r#"(?s)<a[^>]*class=['"]result__a['"][^>]*href="([^"]+)"[^>]*>(.*?)</a>"#)
            .unwrap()
    });
    let snip = SNIP.get_or_init(|| {
        Regex::new(r#"(?s)<a[^>]*class=['"]result__snippet['"][^>]*>(.*?)</a>"#).unwrap()
    });
    let snippets: Vec<String> = snip
        .captures_iter(text)
        .map(|c| crate::webread::unescape_html(&strip_tags(&c[1])).trim().to_string())
        .collect();
    let mut out = Vec::new();
    for (i, c) in re.captures_iter(text).enumerate() {
        let mut link = crate::webread::unescape_html(&c[1]);
        if let Some(m) = Regex::new(r"uddg=([^&]+)").unwrap().captures(&link) {
            link = percent_decode(&m[1]);
        }
        out.push(RawResult {
            title: crate::webread::unescape_html(&strip_tags(&c[2])).trim().to_string(),
            url: link,
            snippet: snippets.get(i).cloned().unwrap_or_default(),
        });
    }
    out
}

pub fn parse_ddg(text: &str) -> Vec<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r#"(?s)<a[^>]*class=['"]result__a['"][^>]*href="([^"]+)"[^>]*>(.*?)</a>"#)
            .unwrap()
    });
    let mut out = Vec::new();
    for c in re.captures_iter(text) {
        let mut link = crate::webread::unescape_html(&c[1]);
        if let Some(m) = Regex::new(r"uddg=([^&]+)").unwrap().captures(&link) {
            link = percent_decode(&m[1]);
        }
        let title = strip_tags(&c[2]);
        out.push(format!("- {}: {}", crate::webread::unescape_html(&title).trim(), link));
    }
    out
}

pub fn parse_ddg_lite(text: &str) -> Vec<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(
            r#"(?s)<a[^>]*rel=['"]nofollow['"][^>]*href=['"]([^'"]+)['"][^>]*class=['"]result-link['"][^>]*>(.*?)</a>|<a[^>]*class=['"]result-link['"][^>]*href=['"]([^'"]+)['"][^>]*>(.*?)</a>"#,
        )
        .unwrap()
    });
    let mut out = Vec::new();
    for c in re.captures_iter(text) {
        let mut link = crate::webread::unescape_html(c.get(1).or_else(|| c.get(3)).map(|m| m.as_str()).unwrap_or(""));
        if let Some(m) = Regex::new(r"uddg=([^&]+)").unwrap().captures(&link) {
            link = percent_decode(&m[1]);
        }
        let title = strip_tags(c.get(2).or_else(|| c.get(4)).map(|m| m.as_str()).unwrap_or(""));
        out.push(format!(
            "- {}: {}",
            crate::webread::unescape_html(&title).trim(),
            link
        ));
    }
    out
}

/// Bing wraps results in /ck/a?...&u=a1<base64url>: unwrap to the real URL.
pub fn bing_target(link: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"[?&]u=a1([A-Za-z0-9_-]+)").unwrap());
    match re.captures(link) {
        Some(c) => base64url_decode(&c[1])
            .map(|b| String::from_utf8_lossy(&b).into_owned())
            .unwrap_or_else(|| link.to_string()),
        None => link.to_string(),
    }
}

pub fn parse_bing(text: &str) -> Vec<String> {
    static HEAD: OnceLock<Regex> = OnceLock::new();
    static LINK: OnceLock<Regex> = OnceLock::new();
    let head = HEAD.get_or_init(|| Regex::new(r"(?s)<h2[^>]*>(.*?)</h2>").unwrap());
    let link_re = LINK.get_or_init(|| Regex::new(r#"<a[^>]*href="(https?://[^"]+)""#).unwrap());
    let mut out = Vec::new();
    for block in text.split("<li class=\"b_algo").skip(1) {
        let Some(h) = head.captures(block) else {
            continue;
        };
        let hstart = h.get(0).map(|m| m.start()).unwrap_or(0);
        let mut links: Vec<String> = link_re
            .captures_iter(&block[..hstart])
            .map(|c| c[1].to_string())
            .collect();
        if links.is_empty() {
            links = link_re
                .captures_iter(block)
                .map(|c| c[1].to_string())
                .collect();
        }
        if links.is_empty() {
            continue;
        }
        let title = crate::webread::unescape_html(&strip_tags(&h[1]))
            .trim()
            .to_string();
        let last = links.last().map(|s| s.as_str()).unwrap_or("");
        out.push(format!(
            "- {}: {}",
            title,
            bing_target(&crate::webread::unescape_html(last))
        ));
    }
    out
}

fn try_parse_wiki(text: &str) -> Option<Vec<String>> {
    // Python's `_parse_wiki` catches its own read errors and returns [], so a
    // Wikipedia answer that is not the shape it reads is an EMPTY answer, not
    // a dead engine. It is not held for an hour.
    Some(parse_wiki(text))
}

fn try_parse_searx_json(text: &str) -> Option<Vec<String>> {
    // Python raises for valid JSON that is not an object with a list under
    // "results" (a list, a string, a null), and that raise holds the instance
    // for an hour. A JSON object with no "results" is an empty answer.
    let data: Value = serde_json::from_str(text).ok()?;
    let Value::Object(map) = &data else {
        return None;
    };
    match map.get("results") {
        None => {}
        Some(Value::Array(_)) => {}
        Some(_) => return None,
    }
    Some(parse_searx_json(text))
}

pub fn parse_wiki(text: &str) -> Vec<String> {
    let Ok(data) = serde_json::from_str::<Value>(text) else {
        return Vec::new();
    };
    let Some(hits) = data
        .get("query")
        .and_then(|q| q.get("search"))
        .and_then(|s| s.as_array())
    else {
        return Vec::new();
    };
    hits.iter()
        .take(6)
        .map(|h| {
            let title = h.get("title").and_then(|v| v.as_str()).unwrap_or("");
            let snippet = h.get("snippet").and_then(|v| v.as_str()).unwrap_or("");
            format!(
                "- {}: https://en.wikipedia.org/wiki/{} - {}",
                title,
                percent_encode(&title.replace(' ', "_")),
                strip_tags(&crate::webread::unescape_html(snippet))
            )
        })
        .collect()
}

pub fn parse_searx_json(text: &str) -> Vec<String> {
    let Ok(data) = serde_json::from_str::<Value>(text) else {
        return Vec::new();
    };
    data.get("results")
        .and_then(|v| v.as_array())
        .map(|rows| {
            rows.iter()
                .take(6)
                .filter_map(|h| {
                    let url = h.get("url").and_then(|v| v.as_str())?;
                    let title = h.get("title").and_then(|v| v.as_str()).unwrap_or("").trim();
                    Some(format!("- {title}: {url}"))
                })
                .collect()
        })
        .unwrap_or_default()
}

/// The first result url in a reranked search block.
pub fn top_result_url(text: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"https?://\S+").unwrap());
    re.find(text)
        .map(|m| {
            m.as_str()
                .trim_end_matches(|c: char| ".,;)'\"".contains(c))
                .to_string()
        })
        .unwrap_or_default()
}

fn strip_tags(s: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"<[^>]+>").unwrap());
    re.replace_all(s, "").into_owned()
}

fn percent_encode(s: &str) -> String {
    url::form_urlencoded::byte_serialize(s.as_bytes()).collect()
}

fn percent_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        match bytes[i] {
            b'%' if i + 2 < bytes.len() => {
                let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).unwrap_or("");
                match u8::from_str_radix(hex, 16) {
                    Ok(b) => {
                        out.push(b);
                        i += 3;
                    }
                    Err(_) => {
                        out.push(bytes[i]);
                        i += 1;
                    }
                }
            }
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn base64url_decode(s: &str) -> Option<Vec<u8>> {
    fn val(c: u8) -> Option<u8> {
        match c {
            b'A'..=b'Z' => Some(c - b'A'),
            b'a'..=b'z' => Some(c - b'a' + 26),
            b'0'..=b'9' => Some(c - b'0' + 52),
            b'-' => Some(62),
            b'_' => Some(63),
            _ => None,
        }
    }
    let mut out = Vec::new();
    let mut buf = 0u32;
    let mut bits = 0u32;
    for c in s.bytes() {
        if c == b'=' {
            break;
        }
        let v = val(c)?;
        buf = (buf << 6) | v as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
            buf &= (1 << bits) - 1;
        }
    }
    Some(out)
}

// ---------------------------------------------------------------- cache
/// A small in-memory query cache with single-flight gates. The store-backed
/// layer and the untrusted wrapper stay in the tool layer (see NOTES.md).
pub struct SearchCache {
    ttl: Duration,
    max: usize,
    map: Mutex<HashMap<String, (Instant, String)>>,
    gates: Mutex<HashMap<String, Arc<tokio::sync::Mutex<()>>>>,
}

impl SearchCache {
    pub fn new(ttl: Duration, max: usize) -> Self {
        Self {
            ttl,
            max,
            map: Mutex::new(HashMap::new()),
            gates: Mutex::new(HashMap::new()),
        }
    }

    pub fn get(&self, key: &str) -> Option<String> {
        let map = self.map.lock().unwrap();
        match map.get(key) {
            Some((at, body)) if at.elapsed() < self.ttl => Some(body.clone()),
            _ => None,
        }
    }

    pub fn put(&self, key: &str, body: &str) {
        let mut map = self.map.lock().unwrap();
        if map.len() >= self.max && !map.contains_key(key) {
            if let Some(first) = map.keys().next().cloned() {
                map.remove(&first);
            }
        }
        map.insert(key.into(), (Instant::now(), body.into()));
    }

    pub fn clear(&self) {
        self.map.lock().unwrap().clear();
    }

    /// The gate for one query: two concurrent identical searches take it in
    /// turn, so the second sees the first one's answer instead of a second
    /// request.
    pub fn gate(&self, key: &str) -> Arc<tokio::sync::Mutex<()>> {
        let mut gates = self.gates.lock().unwrap();
        gates
            .entry(key.into())
            .or_insert_with(|| Arc::new(tokio::sync::Mutex::new(())))
            .clone()
    }
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_parser_that_cannot_read_the_shape_says_so() {
        // Wikipedia's parser catches its own errors and answers emptily, so a
        // page that is not its JSON is an empty answer, not a dead engine.
        assert!(try_parse_wiki("<html>blocked</html>").is_some());
        // SearXNG raises for JSON that is not an object with a list under
        // "results"; that is a dead instance, held for an hour.
        assert!(try_parse_searx_json("<html>").is_none());
        assert!(try_parse_searx_json("[\"not an object\"]").is_none());
        assert!(try_parse_searx_json("{\"results\": 5}").is_none());
        // A JSON object with no results at all is an empty answer.
        assert_eq!(try_parse_searx_json("{}"), Some(Vec::new()));
        assert_eq!(try_parse_searx_json("{\"results\": []}"), Some(Vec::new()));
    }

    #[test]
    fn an_empty_chain_falls_back_to_the_keyless_pair() {
        let cfg = SearchConfig {
            chain: Vec::new(),
            ..Default::default()
        };
        assert_eq!(chain_providers(&cfg), vec!["ddgs", "keenable"]);
        let cfg = SearchConfig {
            chain: vec!["nope".into(), "searxng".into()],
            ..Default::default()
        };
        assert_eq!(chain_providers(&cfg), vec!["searxng"]);
    }

    #[test]
    fn a_share_of_nothing_is_not_negative_zero() {
        assert!(ask_cover("Mumbai hotels", "pune weather").is_sign_positive());
        assert_eq!(ask_cover("Mumbai hotels", "pune weather"), 0.0);
    }
}
