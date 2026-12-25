//! Per-model pricing catalog mirroring `backend/stick/pricing.py`.
//!
//! Fetches `https://models.dev/api.json` through `stick_web::egress::Egress`
//! with a strict body cap (`MAX_BODY`), caches on disk for `CACHE_TTL`, keeps
//! the previous snapshot on any failure, and resolves rates per dimension so
//! configured rates (including explicit free via `price_from_catalog: false`)
//! always win over catalog defaults.

#![deny(unsafe_code)]

use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::{Mutex, OnceLock};
use std::time::Duration;
use stick_core::atomicwrite::atomic_write_text;
use stick_core::config::ProviderConfig;
use stick_web::egress::{Egress, GetOptions};

pub const CATALOG_URL: &str = "https://models.dev/api.json";
pub const CACHE_NAME: &str = "pricing-catalog.json";
pub const CACHE_TTL: f64 = 24.0 * 3600.0;
pub const MAX_RATE: f64 = 1000.0;
pub const FETCH_TIMEOUT: f64 = 10.0;
pub const MAX_BODY: usize = 16 * 1024 * 1024;

pub type Catalog = HashMap<String, HashMap<String, Rates>>;

/// USD per 1,000,000 tokens. `None` means unknown, `Some(0.0)` means free.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Rates {
    pub input: Option<f64>,
    pub output: Option<f64>,
    pub cached_input: Option<f64>,
    pub cache_write: Option<f64>,
}

impl Rates {
    pub fn is_empty(&self) -> bool {
        self.input.is_none()
            && self.output.is_none()
            && self.cached_input.is_none()
            && self.cache_write.is_none()
    }

    /// Per-dimension precedence: `self` wins, `fallback` fills gaps.
    pub fn or(self, fallback: Rates) -> Rates {
        Rates {
            input: self.input.or(fallback.input),
            output: self.output.or(fallback.output),
            cached_input: self.cached_input.or(fallback.cached_input),
            cache_write: self.cache_write.or(fallback.cache_write),
        }
    }

    pub fn to_usage_rates(self) -> stick_store::usage::Rates {
        stick_store::usage::Rates {
            input: self.input,
            output: self.output,
        }
    }
}

pub fn sane(rate: f64) -> Option<f64> {
    if !rate.is_finite() || rate < 0.0 || rate > MAX_RATE {
        None
    } else {
        Some(rate)
    }
}

fn sane_json(val: Option<&Value>) -> Option<f64> {
    match val {
        Some(Value::Number(n)) => n.as_f64().and_then(sane),
        _ => None,
    }
}

/// Model-id forms to try, most specific first (verbatim, then path suffix).
pub fn candidates(model: &str) -> Vec<String> {
    let mut out = Vec::new();
    if !model.is_empty() {
        out.push(model.to_string());
    }
    if let Some((_, suffix)) = model.rsplit_once('/') {
        if !suffix.is_empty() && suffix != model {
            out.push(suffix.to_string());
        }
    }
    out
}

#[derive(Default)]
struct Snapshot {
    catalog: Catalog,
    source: String,
}

fn snapshot() -> &'static Mutex<Snapshot> {
    static SNAP: OnceLock<Mutex<Snapshot>> = OnceLock::new();
    SNAP.get_or_init(|| Mutex::new(Snapshot::default()))
}

pub fn current() -> Catalog {
    snapshot()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .catalog
        .clone()
}

pub fn source() -> String {
    snapshot()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .source
        .clone()
}

pub fn set_snapshot(catalog: Catalog, src: &str) {
    let mut g = snapshot().lock().unwrap_or_else(|e| e.into_inner());
    g.catalog = catalog;
    g.source = src.to_string();
}

/// Parse models.dev `api.json`: `provider -> { models: { id -> { cost: ... } } }`.
pub fn parse_catalog(payload: &Value) -> Catalog {
    let mut out: Catalog = HashMap::new();
    let Some(obj) = payload.as_object() else {
        return out;
    };
    for (prov_key, entry) in obj {
        let Some(models) = entry.get("models").and_then(Value::as_object) else {
            continue;
        };
        for (model_id, m) in models {
            let Some(cost) = m.get("cost").and_then(Value::as_object) else {
                continue;
            };
            let rates = Rates {
                input: sane_json(cost.get("input")),
                output: sane_json(cost.get("output")),
                cached_input: sane_json(cost.get("cache_read")),
                cache_write: sane_json(cost.get("cache_write")),
            };
            if rates.is_empty() {
                continue;
            }
            out.entry(prov_key.clone())
                .or_default()
                .insert(model_id.clone(), rates);
        }
    }
    out
}

pub fn lookup(catalog: &Catalog, provider_ref: &str, model: &str) -> Rates {
    if catalog.is_empty() {
        return Rates::default();
    }
    let mut keys = vec![provider_ref];
    if let Some((family, _)) = provider_ref.split_once('.') {
        keys.push(family);
    }
    let cands = candidates(model);
    for key in keys {
        if let Some(models) = catalog.get(key) {
            for cand in &cands {
                if let Some(r) = models.get(cand) {
                    return *r;
                }
            }
        }
    }
    Rates::default()
}

pub fn cached_rates(provider: &ProviderConfig) -> Rates {
    if provider.name.is_empty() || provider.model.is_empty() {
        return Rates::default();
    }
    let g = snapshot().lock().unwrap_or_else(|e| e.into_inner());
    lookup(&g.catalog, &provider.name, &provider.model)
}

pub fn config_rates(provider: &ProviderConfig) -> Rates {
    // 0.0 in config defaults means unset so the catalog can fill it.
    let pin = sane(provider.price_in).filter(|&v| v > 0.0);
    let pout = sane(provider.price_out).filter(|&v| v > 0.0);
    Rates {
        input: pin,
        output: pout,
        ..Default::default()
    }
}

pub fn resolved(provider: &ProviderConfig) -> Rates {
    let cfg = config_rates(provider);
    if !provider.price_from_catalog {
        return Rates {
            input: Some(cfg.input.unwrap_or(0.0)),
            output: Some(cfg.output.unwrap_or(0.0)),
            ..Default::default()
        };
    }
    cfg.or(cached_rates(provider))
}

pub fn priced(provider: &ProviderConfig) -> bool {
    !resolved(provider).is_empty()
}

/// Flatten a catalog for a provider (plus suffix aliases) into `stick_store::usage::Rates`.
pub fn usage_rates_map(catalog: &Catalog) -> HashMap<String, stick_store::usage::Rates> {
    let mut out = HashMap::new();
    for models in catalog.values() {
        for (model_id, rates) in models {
            out.entry(model_id.clone())
                .or_insert_with(|| rates.to_usage_rates());
            if let Some((_, suffix)) = model_id.rsplit_once('/') {
                if !suffix.is_empty() {
                    out.entry(suffix.to_string())
                        .or_insert_with(|| rates.to_usage_rates());
                }
            }
        }
    }
    out
}

fn cache_path(data_dir: &Path) -> std::path::PathBuf {
    data_dir.join(CACHE_NAME)
}

pub fn load(data_dir: &Path, now: f64) -> Catalog {
    let path = cache_path(data_dir);
    let Ok(raw) = fs::read_to_string(&path) else {
        return Catalog::new();
    };
    let Ok(blob) = serde_json::from_str::<Value>(&raw) else {
        return Catalog::new();
    };
    let fetched_at = blob
        .get("fetched_at")
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    if now - fetched_at > CACHE_TTL {
        return Catalog::new();
    }
    let Some(cat_obj) = blob.get("catalog").and_then(Value::as_object) else {
        return Catalog::new();
    };
    let mut catalog: Catalog = HashMap::new();
    for (prov, models_val) in cat_obj {
        let Some(models_obj) = models_val.as_object() else {
            continue;
        };
        for (model, r_val) in models_obj {
            let Some(ro) = r_val.as_object() else {
                continue;
            };
            let r = Rates {
                input: sane_json(ro.get("input")),
                output: sane_json(ro.get("output")),
                cached_input: sane_json(ro.get("cached_input")),
                cache_write: sane_json(ro.get("cache_write")),
            };
            if !r.is_empty() {
                catalog
                    .entry(prov.clone())
                    .or_default()
                    .insert(model.clone(), r);
            }
        }
    }
    let src = path.display().to_string();
    set_snapshot(catalog.clone(), &src);
    catalog
}

pub fn save(data_dir: &Path, catalog: &Catalog, now: f64) {
    let mut cat_map = Map::new();
    for (prov, models) in catalog {
        let mut m_map = Map::new();
        for (model, r) in models {
            m_map.insert(
                model.clone(),
                json!({
                    "input": r.input,
                    "output": r.output,
                    "cached_input": r.cached_input,
                    "cache_write": r.cache_write,
                }),
            );
        }
        cat_map.insert(prov.clone(), Value::Object(m_map));
    }
    let blob = json!({
        "fetched_at": now,
        "catalog": Value::Object(cat_map),
    });
    let _ = atomic_write_text(&cache_path(data_dir), &blob.to_string());
}

/// Apply a fetched HTTP response body; keeps last good snapshot on failure or empty parse.
pub fn apply_response(data_dir: &Path, status: u16, body: &[u8], now: f64) -> Catalog {
    if status != 200 {
        return current();
    }
    if let Ok(payload) = serde_json::from_slice::<Value>(body) {
        let catalog = parse_catalog(&payload);
        if !catalog.is_empty() {
            set_snapshot(catalog.clone(), CATALOG_URL);
            save(data_dir, &catalog, now);
        }
    }
    current()
}

/// Fetch the catalog once through `Egress::guarded_get`. Never errors into a turn.
pub async fn refresh(data_dir: &Path, egress: &Egress, now: f64) -> Catalog {
    let opts = GetOptions {
        timeout: Duration::from_secs_f64(FETCH_TIMEOUT),
        max_bytes: Some(MAX_BODY),
        ..Default::default()
    };
    match egress.guarded_get(CATALOG_URL, &opts).await {
        Ok(resp) => apply_response(data_dir, resp.status, &resp.body, now),
        Err(_) => current(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> std::path::PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-pricing-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn parse_lookup_cache_and_preserve_on_bad_response() {
        let payload = json!({
            "nvidia": {
                "models": {
                    "nemotron-3": { "cost": { "input": 0.2, "output": 0.6, "cache_read": 0.05 } },
                    "insane": { "cost": { "input": 99999, "output": -1 } },
                    "boolrate": { "cost": { "input": true } }
                }
            }
        });
        let cat = parse_catalog(&payload);
        let r = lookup(&cat, "nvidia.fast", "nvidia/nemotron-3");
        assert_eq!(r.input, Some(0.2));
        assert_eq!(r.output, Some(0.6));
        assert_eq!(r.cached_input, Some(0.05));
        assert!(lookup(&cat, "nvidia", "insane").is_empty());
        assert!(lookup(&cat, "nvidia", "boolrate").is_empty());

        let dir = temp_dir("cache");
        save(&dir, &cat, 1000.0);
        set_snapshot(Catalog::new(), "");
        assert!(load(&dir, 1000.0 + CACHE_TTL + 10.0).is_empty());
        let loaded = load(&dir, 1050.0);
        assert_eq!(lookup(&loaded, "nvidia", "nemotron-3").output, Some(0.6));

        // Bad status and invalid JSON must keep the good snapshot.
        let kept = apply_response(&dir, 503, b"{}", 1100.0);
        assert_eq!(lookup(&kept, "nvidia", "nemotron-3").input, Some(0.2));
        let kept2 = apply_response(&dir, 200, b"not-json", 1100.0);
        assert_eq!(lookup(&kept2, "nvidia", "nemotron-3").input, Some(0.2));

        let ur = usage_rates_map(&loaded);
        assert_eq!(ur.get("nemotron-3").unwrap().input, Some(0.2));

        let _ = fs::remove_dir_all(&dir);
    }
}
