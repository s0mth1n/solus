//! Token/cost accounting, daily budget caps, cap-blindness warnings, weekly
//! zero-LLM digest, and exact dated cap reports (VISION V66).
//!
//! Improvements over `backend/stick/usage.py`:
//! - Fixes `report()` calling `today(-1)` (which read tomorrow instead of yesterday).
//! - Uses `stick_core::tz::day_offset` directly instead of process-global `TZ`.
//! - Reports exact reset date/time in owner timezone (VISION V66).

use std::collections::HashMap;
use stick_core::config::ProviderConfig;
use stick_core::tz;
use stick_core::{BudgetCap, Store, StoreError, UsageDayTotal};

pub const KEEP_DAYS: i64 = 90;
pub const MAX_RATE: f64 = 1000.0;

#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Rates {
    pub input: Option<f64>,
    pub output: Option<f64>,
}

impl Rates {
    pub fn is_empty(&self) -> bool {
        self.input.is_none() && self.output.is_none()
    }

    pub fn or(self, fallback: Rates) -> Rates {
        Rates {
            input: self.input.or(fallback.input),
            output: self.output.or(fallback.output),
        }
    }
}

pub fn sane_rate(rate: f64) -> Option<f64> {
    if !rate.is_finite() || rate < 0.0 || rate > MAX_RATE {
        None
    } else {
        Some(rate)
    }
}

fn validate_finite_cap(v: f64, name: &str) -> Result<f64, StoreError> {
    if !v.is_finite() || v < 0.0 || v > 1e12 {
        return Err(StoreError::Sqlite(format!(
            "{name} must be a finite number, 0 or more"
        )));
    }
    Ok(v)
}

/// Resolve per-dimension USD/1M-token rates. Config wins; `price_from_catalog: false`
/// treats 0 as explicit free rather than unknown.
pub fn resolved_rates(
    p: &ProviderConfig,
    catalog: Option<&HashMap<String, Rates>>,
) -> Rates {
    let pin = sane_rate(p.price_in).filter(|&v| v > 0.0);
    let pout = sane_rate(p.price_out).filter(|&v| v > 0.0);
    let cfg = Rates {
        input: pin,
        output: pout,
    };
    if !p.price_from_catalog {
        return Rates {
            input: Some(cfg.input.unwrap_or(0.0)),
            output: Some(cfg.output.unwrap_or(0.0)),
        };
    }
    let cat_hit = catalog.and_then(|c| {
        c.get(&p.model).or_else(|| {
            p.model
                .rsplit_once('/')
                .and_then(|(_, suffix)| c.get(suffix))
        })
    });
    match cat_hit {
        Some(r) => cfg.or(*r),
        None => cfg,
    }
}

pub fn is_priced(p: &ProviderConfig, catalog: Option<&HashMap<String, Rates>>) -> bool {
    !resolved_rates(p, catalog).is_empty()
}

pub fn cost_of(
    p: &ProviderConfig,
    prompt: i64,
    completion: i64,
    catalog: Option<&HashMap<String, Rates>>,
) -> (f64, bool) {
    let r = resolved_rates(p, catalog);
    let cost = (prompt.max(0) as f64 * r.input.unwrap_or(0.0)
        + completion.max(0) as f64 * r.output.unwrap_or(0.0))
        / 1_000_000.0;
    // Per-dimension unpriced tracking: if prompt tokens have no input rate OR
    // completion tokens have no output rate, the spend is partially blind.
    let unpriced = (prompt > 0 && r.input.is_none()) || (completion > 0 && r.output.is_none());
    (cost, unpriced)
}

#[allow(clippy::too_many_arguments)]
pub fn record_call(
    store: &dyn Store,
    provider: &ProviderConfig,
    prompt: i64,
    completion: i64,
    task_id: Option<i64>,
    owner: bool,
    estimated: bool,
    tz_name: &str,
    now: f64,
    catalog: Option<&HashMap<String, Rates>>,
) -> Result<(), StoreError> {
    let day = tz::day_in(tz_name, now).unwrap_or_else(|_| tz::day_in("UTC", now).unwrap());
    let prune_before =
        tz::day_offset(tz_name, now, KEEP_DAYS).unwrap_or_else(|_| tz::day_offset("UTC", now, KEEP_DAYS).unwrap());
    let (cost, unpriced) = cost_of(provider, prompt, completion, catalog);
    store.usage_record(
        &day,
        &provider.name,
        task_id,
        owner,
        prompt,
        completion,
        cost,
        unpriced,
        estimated,
        Some(&prune_before),
    )
}

pub fn get_budget(store: &dyn Store) -> BudgetCap {
    let raw = store.kv_get("usage_budget").ok().flatten().unwrap_or_default();
    if raw.trim().is_empty() {
        return BudgetCap::default();
    }
    serde_json::from_str::<BudgetCap>(&raw).unwrap_or_default()
}

pub fn set_budget(
    store: &dyn Store,
    usd: Option<f64>,
    tokens: Option<u64>,
) -> Result<BudgetCap, StoreError> {
    let mut b = get_budget(store);
    if let Some(u) = usd {
        b.usd = validate_finite_cap(u, "usd")?;
    }
    if let Some(t) = tokens {
        b.tokens = t;
    }
    let json = serde_json::to_string(&b).map_err(|e| StoreError::Sqlite(e.to_string()))?;
    store.kv_set("usage_budget", &json)?;
    Ok(b)
}

pub fn day_total(store: &dyn Store, tz_name: &str, now: f64, days_back: i64) -> UsageDayTotal {
    let day = tz::day_offset(tz_name, now, days_back)
        .unwrap_or_else(|_| tz::day_offset("UTC", now, days_back).unwrap());
    store.usage_day_total(&day).unwrap_or_default()
}

pub fn over_budget(store: &dyn Store, tz_name: &str, now: f64) -> bool {
    let b = get_budget(store);
    if b.usd <= 0.0 && b.tokens == 0 {
        return false;
    }
    let t = day_total(store, tz_name, now, 0);
    (b.usd > 0.0 && t.cost >= b.usd) || (b.tokens > 0 && (t.tokens.max(0) as u64) >= b.tokens)
}

/// True when background/autonomous work must pause because the daily cap is hit.
/// Owner-initiated work keeps running.
pub fn paused_for(store: &dyn Store, owner: bool, tz_name: &str, now: f64) -> bool {
    !owner && over_budget(store, tz_name, now)
}

pub fn fraction(store: &dyn Store, tz_name: &str, now: f64) -> f64 {
    let b = get_budget(store);
    let t = day_total(store, tz_name, now, 0);
    let mut best = 0.0f64;
    if b.usd > 0.0 {
        best = best.max(t.cost / b.usd);
    }
    if b.tokens > 0 {
        best = best.max(t.tokens.max(0) as f64 / b.tokens as f64);
    }
    best
}

/// Returns `"80"` or `"cap"` once per local day when thresholds are crossed.
/// Emitting `"cap"` suppresses any subsequent `"80"` notice that day.
pub fn pending_notices(store: &dyn Store, tz_name: &str, now: f64) -> Vec<&'static str> {
    let f = fraction(store, tz_name, now);
    let today = tz::day_in(tz_name, now).unwrap_or_else(|_| tz::day_in("UTC", now).unwrap());
    let raw = store.kv_get("usage_notified").ok().flatten().unwrap_or_default();
    let (d, got) = raw.split_once(':').unwrap_or(("", ""));
    let mut sent: Vec<String> = if d == today {
        got.split(',')
            .filter(|s| !s.is_empty())
            .map(ToString::to_string)
            .collect()
    } else {
        Vec::new()
    };
    let mut out = Vec::new();
    if f >= 1.0 && !sent.iter().any(|s| s == "cap") {
        out.push("cap");
        sent.push("cap".to_string());
        if !sent.iter().any(|s| s == "80") {
            sent.push("80".to_string());
        }
    } else if (0.8..1.0).contains(&f) && !sent.iter().any(|s| s == "80") {
        out.push("80");
        sent.push("80".to_string());
    }
    if !out.is_empty() {
        sent.sort();
        let _ = store.kv_set("usage_notified", &format!("{today}:{}", sent.join(",")));
    }
    out
}

pub fn blind_providers(
    providers: &[ProviderConfig],
    catalog: Option<&HashMap<String, Rates>>,
) -> Vec<String> {
    providers
        .iter()
        .filter(|p| p.enabled && !is_priced(p, catalog))
        .map(|p| p.name.clone())
        .collect()
}

pub fn free_by_config(providers: &[ProviderConfig]) -> Vec<String> {
    providers
        .iter()
        .filter(|p| p.enabled && !p.price_from_catalog && p.price_in == 0.0 && p.price_out == 0.0)
        .map(|p| p.name.clone())
        .collect()
}

pub fn blind_warning(
    store: &dyn Store,
    providers: &[ProviderConfig],
    catalog: Option<&HashMap<String, Rates>>,
) -> String {
    if get_budget(store).usd <= 0.0 {
        return String::new();
    }
    let names = blind_providers(providers, catalog);
    if names.is_empty() {
        return String::new();
    }
    format!(
        "Heads up: the USD cap can't see {} (no price set), so that spend isn't counted. Set price_in/price_out for it, or add a token cap.",
        names.join(", ")
    )
}

/// The warning, if it has not been said for this cap and these providers. It
/// is owed again once the state has been fixed and breaks again.
pub fn blind_warning_due(
    store: &dyn Store,
    providers: &[ProviderConfig],
    catalog: Option<&HashMap<String, Rates>>,
) -> Option<String> {
    let text = blind_warning(store, providers, catalog);
    let key = if text.is_empty() {
        String::new()
    } else {
        format!("{}|{text}", get_budget(store).usd)
    };
    if store.kv_get("cap_blind_warned").ok().flatten().unwrap_or_default() == key {
        return None;
    }
    let _ = store.kv_set("cap_blind_warned", &key);
    (!text.is_empty()).then_some(text)
}

/// Zero-LLM 7-day vs prior-7-day digest. Empty when both weeks have zero calls.
pub fn weekly_digest(store: &dyn Store, tz_name: &str, now: f64) -> String {
    let today = tz::day_offset(tz_name, now, 0).unwrap_or_else(|_| tz::day_in("UTC", now).unwrap());
    let w1_start =
        tz::day_offset(tz_name, now, 6).unwrap_or_else(|_| tz::day_offset("UTC", now, 6).unwrap());
    let w2_start =
        tz::day_offset(tz_name, now, 13).unwrap_or_else(|_| tz::day_offset("UTC", now, 13).unwrap());
    let w2_end =
        tz::day_offset(tz_name, now, 7).unwrap_or_else(|_| tz::day_offset("UTC", now, 7).unwrap());
    let this = store.usage_span_total(&w1_start, &today).unwrap_or_default();
    let last = store.usage_span_total(&w2_start, &w2_end).unwrap_or_default();
    if this.calls == 0 && last.calls == 0 {
        return String::new();
    }
    let by_prov = store.usage_by_provider(&w1_start).unwrap_or_default();
    let top = if let Some(r) = by_prov.iter().max_by(|a, b| {
        a.cost
            .partial_cmp(&b.cost)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.tokens.cmp(&b.tokens))
    }) {
        if r.cost > 0.0 {
            format!(" Top driver: {} (${:.2}).", r.provider, r.cost)
        } else {
            format!(" Most used: {} ({} tokens).", r.provider, r.tokens)
        }
    } else {
        String::new()
    };
    let note = if this.unpriced > 0 {
        " USD leaves out unpriced providers."
    } else {
        ""
    };
    format!(
        "Weekly spend: {} calls, {} tokens in, {} out, ${:.2} this week vs ${:.2} last week.{top}{note}",
        this.calls, this.prompt, this.completion, this.cost, last.cost
    )
}

/// Exact dated usage and cap report (VISION V66).
/// Fixes Python `usage.py::report()` bug that passed `today(-1)` (tomorrow) instead of yesterday.
pub fn report(
    store: &dyn Store,
    providers: &[ProviderConfig],
    tz_name: &str,
    now: f64,
    catalog: Option<&HashMap<String, Rates>>,
) -> String {
    let today_str = tz::day_in(tz_name, now).unwrap_or_else(|_| tz::day_in("UTC", now).unwrap());
    let tomorrow_str =
        tz::day_offset(tz_name, now, -1).unwrap_or_else(|_| tz::day_offset("UTC", now, -1).unwrap());
    let t = day_total(store, tz_name, now, 0);
    let yesterday = day_total(store, tz_name, now, 1);
    let b = get_budget(store);
    let mut lines = Vec::new();
    let cost_part = if t.cost > 0.0 {
        format!(", ${:.4}", t.cost)
    } else {
        String::new()
    };
    lines.push(format!(
        "Today ({today_str}): {} call(s), {} tokens{cost_part}",
        t.calls, t.tokens
    ));
    if b.usd > 0.0 || b.tokens > 0 {
        let mut caps = Vec::new();
        if b.usd > 0.0 {
            let left = (b.usd - t.cost).max(0.0);
            caps.push(format!("${:.2}/day (${:.4} left)", b.usd, left));
        }
        if b.tokens > 0 {
            let left = (b.tokens as i64 - t.tokens).max(0);
            caps.push(format!("{} tokens/day ({left} left)", b.tokens));
        }
        let pct = (fraction(store, tz_name, now) * 100.0).round() as i64;
        let hit_note = if over_budget(store, tz_name, now) {
            ", hit: background work paused"
        } else {
            ""
        };
        lines.push(format!(
            "Cap: {} ({pct}% used{hit_note}), resets {tomorrow_str} 00:00 {}",
            caps.join(" / "),
            if tz_name.trim().is_empty() { "local" } else { tz_name.trim() }
        ));
    } else {
        lines.push("Cap: none set (nothing pauses on its own)".to_string());
    }
    lines.push(format!(
        "Yesterday: {} call(s), {} tokens",
        yesterday.calls, yesterday.tokens
    ));
    let blind = blind_providers(providers, catalog);
    if !blind.is_empty() {
        lines.push(format!("Unpriced routes: {}", blind.join(", ")));
    }
    let free = free_by_config(providers);
    if !free.is_empty() {
        lines.push(format!(
            "Free by your config: {} (counted at zero, not unknown)",
            free.join(", ")
        ));
    }
    lines.join("\n")
}
