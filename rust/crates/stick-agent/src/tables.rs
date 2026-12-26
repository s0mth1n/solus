//! Page-text store, row-contract enforcement, answer guard, and `parse_page_rows`
//! tool wiring `_ref/tables/pageparse.py`, `_ref/tables/rows.py`, and the table
//! half of `_ref/tables/tools.py` into `stick-agent`.

#![deny(unsafe_code)]

use crate::lookup;
use crate::tools_approval::{str_arg, wrap_untrusted};
use crate::AgentShared;
use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::sync::{Arc, OnceLock};
use stick_core::clock::Clock;
use stick_core::{AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::crypto::{hex_encode, sha256};
use stick_web::host_of as raw_host_of;
use stick_web::pageparse::{self, norm_url};
use stick_web::rows::{self, Problem, Row};

const MAX_STORED_PAGE_BYTES: usize = 400_000;
const MAX_FETCHED_URLS: usize = 64;
const MAX_DOC_ROWS: usize = 12;
const MAX_REJECTED: usize = 20;
const PAGE_EXCERPT_CHARS: usize = 900;

const ROW_KEYS: &[&str] = &[
    "dep",
    "arr",
    "flight",
    "airline",
    "fare",
    "fare_source",
    "date",
    "span",
    "source",
    "source_url",
    "source_hash",
    "unattributed",
    "derived",
    "unverified",
    "duration",
    "stops",
];

fn re_url_in() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)https?://[^\s,;\]\)\x22\x27<>]+").unwrap())
}

fn re_stated_rows() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(\d{1,3}(?:,\d{3})+|\d{1,4})\s+(?:flights?|results?|options?|rows?|matches|trains?|buses?)\s+(?:found|available|shown|listed)\b",
        )
        .unwrap()
    })
}

fn re_money_in() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?:₹|\bRs\.?|\bINR|\$)\s?(\d[\d,]*(?:\.\d{1,2})?)").unwrap())
}

fn re_flight_on_line() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?\d{2,4})\b").unwrap())
}

fn re_clock_on_line() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b\d{1,2}:\d{2}\b").unwrap())
}

fn re_num_in_text() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d[\d,]*(?:\.\d{1,2})?").unwrap())
}

fn re_sep_line() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A\s*\|?[\s:-]*(?:\|[\s:-]*)+\|?\s*\z").unwrap())
}

fn re_has_currency() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^(?:₹|Rs\.?|INR|\$)").unwrap())
}

pub fn scope_key(task_id: Option<i64>) -> String {
    task_id
        .map(|id| id.to_string())
        .unwrap_or_else(|| "front".to_string())
}

fn truncate_utf8(s: &str, max_bytes: usize) -> &str {
    if s.len() <= max_bytes {
        return s;
    }
    let mut end = max_bytes;
    while end > 0 && !s.is_char_boundary(end) {
        end -= 1;
    }
    &s[..end]
}

fn short_sha(text: &str) -> String {
    hex_encode(&sha256(text.as_bytes()))[..16].to_string()
}

pub fn url_key(url: &str) -> String {
    short_sha(&norm_url(url))
}

fn host_of(url: &str) -> String {
    let raw = url.trim();
    if raw.is_empty() {
        return String::new();
    }
    let h = if raw.contains("://") {
        raw_host_of(raw)
    } else {
        raw_host_of(&format!("https://{}", raw.trim_start_matches('/')))
    };
    let lower = h.to_ascii_lowercase();
    lower.strip_prefix("www.").unwrap_or(&lower).to_string()
}

fn path_of(url: &str) -> String {
    let raw = norm_url(url);
    let rest = raw
        .split_once("://")
        .map(|(_, r)| r)
        .unwrap_or(raw.as_str());
    let path_q = match rest.find('/') {
        Some(idx) => &rest[idx..],
        None => "/",
    };
    let path = path_q.split('?').next().unwrap_or("/");
    let trimmed = path.trim_end_matches('/');
    if trimmed.is_empty() {
        "/".to_string()
    } else {
        trimmed.to_string()
    }
}

pub fn same_page(a: &str, b: &str) -> bool {
    let na = norm_url(a);
    let nb = norm_url(b);
    if na.is_empty() || nb.is_empty() {
        return false;
    }
    if na == nb {
        return true;
    }
    let ha = host_of(&na);
    if ha.is_empty() || ha != host_of(&nb) {
        return false;
    }
    let pa = path_of(&na);
    let pb = path_of(&nb);
    if pa == pb {
        return true;
    }
    let sa: Vec<&str> = pa.split('/').filter(|s| !s.is_empty()).collect();
    let sb: Vec<&str> = pb.split('/').filter(|s| !s.is_empty()).collect();
    if sa.is_empty() || sb.is_empty() {
        return false;
    }
    if sa.starts_with(&sb) || sb.starts_with(&sa) {
        return true;
    }
    let set_a: BTreeSet<&str> = sa.into_iter().collect();
    let set_b: BTreeSet<&str> = sb.into_iter().collect();
    set_a.is_subset(&set_b) || set_b.is_subset(&set_a)
}

pub fn stated_rows(text: &str) -> Option<i64> {
    re_stated_rows()
        .captures(text)
        .and_then(|c| c[1].replace(',', "").parse::<i64>().ok())
}

pub fn fetched_urls_get(store: &dyn Store, task_id: Option<i64>) -> Vec<String> {
    let key = format!("fetched_urls:{}", scope_key(task_id));
    store
        .kv_get(&key)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str::<Vec<String>>(&s).ok())
        .unwrap_or_default()
}

pub fn fetched_urls_add(store: &dyn Store, task_id: Option<i64>, url: &str) {
    let u = url.trim();
    if u.is_empty() {
        return;
    }
    let mut urls = fetched_urls_get(store, task_id);
    if !urls.iter().any(|existing| existing == u) {
        urls.push(u.to_string());
        if urls.len() > MAX_FETCHED_URLS {
            let drop_n = urls.len() - MAX_FETCHED_URLS;
            urls.drain(0..drop_n);
        }
        let key = format!("fetched_urls:{}", scope_key(task_id));
        if let Ok(raw) = serde_json::to_string(&urls) {
            let _ = store.kv_set(&key, &raw);
        }
    }
}

pub fn mark_unusable(store: &dyn Store, task_id: Option<i64>, url: &str, reason: &str) {
    let n = norm_url(url);
    if n.is_empty() {
        return;
    }
    let low = reason.to_ascii_lowercase();
    let why = if low.contains("wall") || low.contains("challenge") || low.contains("consent") {
        "wall"
    } else {
        "empty"
    };
    let key = format!("unusable_pages:{}", scope_key(task_id));
    let mut items: Vec<Value> = store
        .kv_get(&key)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    if !items
        .iter()
        .any(|v| v.get("url").and_then(Value::as_str) == Some(n.as_str()))
    {
        items.push(json!({"url": n, "why": why}));
        if let Ok(raw) = serde_json::to_string(&items) {
            let _ = store.kv_set(&key, &raw);
        }
    }
}

/// Content-address and store fetched page text (preserving line breaks) plus
/// its flattened copy, metadata, URL hash mapping, and fetch timestamp.
pub fn page_text_put(
    store: &dyn Store,
    task_id: Option<i64>,
    url: &str,
    text: &str,
    route: &str,
    now_unix: f64,
) -> String {
    if text.trim().is_empty() {
        return String::new();
    }
    let sha = short_sha(text);
    let stored = truncate_utf8(text, MAX_STORED_PAGE_BYTES);
    if store.kv_set(&format!("page_text:{sha}"), stored).is_err() {
        return String::new();
    }
    let flat = rows::norm_ws(stored);
    if !flat.is_empty() && flat != stored {
        let _ = store.kv_set(&format!("page_flat:{sha}"), truncate_utf8(&flat, MAX_STORED_PAGE_BYTES));
    }
    let meta = json!({
        "route": route,
        "stated_rows": stated_rows(stored),
        "read_rows": 0,
    });
    let _ = store.kv_set(&format!("page_meta:{sha}"), truncate_utf8(&meta.to_string(), 4000));
    let ukey = url_key(url);
    let _ = store.kv_set(&format!("page_url_sha:{ukey}"), &sha);
    let _ = store.kv_set(&format!("page_read_at:{ukey}"), &now_unix.to_string());
    fetched_urls_add(store, task_id, url);
    sha
}

fn page_text_exact(store: &dyn Store, url: &str) -> (String, String) {
    let sha = store
        .kv_get(&format!("page_url_sha:{}", url_key(url)))
        .ok()
        .flatten()
        .unwrap_or_default();
    if sha.is_empty() {
        return (String::new(), String::new());
    }
    let text = store
        .kv_get(&format!("page_text:{sha}"))
        .ok()
        .flatten()
        .unwrap_or_default();
    (sha, text)
}

pub fn page_text_get(store: &dyn Store, task_id: Option<i64>, url: &str) -> (String, String) {
    let (sha, text) = page_text_exact(store, url);
    if !sha.is_empty() || !text.is_empty() {
        return (sha, text);
    }
    for u in fetched_urls_get(store, task_id) {
        if u != url && same_page(&u, url) {
            let (s, t) = page_text_exact(store, &u);
            if !s.is_empty() || !t.is_empty() {
                return (s, t);
            }
        }
    }
    (String::new(), String::new())
}

pub fn resolve_cited_page(store: &dyn Store, task_id: Option<i64>, src: &str) -> (String, String) {
    let s = src.trim();
    if s.is_empty() {
        return (String::new(), String::new());
    }
    let got = fetched_urls_get(store, task_id);
    if s.contains("://") {
        let want = norm_url(s);
        for u in &got {
            if norm_url(u) == want {
                return (u.clone(), String::new());
            }
        }
        let hits: Vec<&String> = got.iter().filter(|u| same_page(u, s)).collect();
        if hits.len() == 1 {
            return (hits[0].clone(), String::new());
        }
        if hits.len() > 1 {
            return (
                s.to_string(),
                format!(
                    "the row cites {s} and this run read {} pages that could be that one: cite the full address you read, including https",
                    hits.len()
                ),
            );
        }
        return (s.to_string(), String::new());
    }
    let host = host_of(s);
    if host.is_empty() {
        return (
            String::new(),
            format!("the row cites {s}, which is not a web address: cite the full address you read, including https"),
        );
    }
    let hits: Vec<&String> = got.iter().filter(|u| host_of(u) == host).collect();
    if hits.len() == 1 {
        return (hits[0].clone(), String::new());
    }
    if hits.len() > 1 {
        return (
            String::new(),
            format!(
                "the row cites {s} and this run read {} pages from that site: cite the full address you read, including https",
                hits.len()
            ),
        );
    }
    (
        String::new(),
        format!("the row cites {s} and this run read no page from that site: cite the full address you read, including https"),
    )
}

fn unheld_reason(store: &dyn Store, task_id: Option<i64>, url: &str) -> String {
    let want = norm_url(url);
    let shown = if want.is_empty() { url.trim() } else { &want };
    let key = format!("unusable_pages:{}", scope_key(task_id));
    if let Some(items) = store
        .kv_get(&key)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
    {
        for u in items {
            if u.get("url").and_then(Value::as_str) == Some(want.as_str()) {
                return if u.get("why").and_then(Value::as_str) == Some("wall") {
                    format!("this run fetched {shown} and it came back as a challenge or consent wall, so there is no text to check")
                } else {
                    format!("this run fetched {shown} and it returned nothing usable, so there is no text to check")
                };
            }
        }
    }
    let sha = store
        .kv_get(&format!("page_url_sha:{}", url_key(url)))
        .ok()
        .flatten()
        .unwrap_or_default();
    if !sha.is_empty() {
        return format!("this run fetched {shown} but the text stored for it is empty, so there is no text to check");
    }
    format!(
        "the citation {shown} could not be matched to a page this run read, so there is no text to check it against - cite the address you read, or fetch it again"
    )
}

fn cited_pages(row: &Value) -> Vec<String> {
    let raw = row.get("source").filter(|v| !v.is_null() && v.as_str() != Some(""))
        .or_else(|| row.get("source_url"));
    let Some(raw) = raw else {
        return Vec::new();
    };
    if let Some(arr) = raw.as_array() {
        let mut out = Vec::new();
        for u in arr {
            let t = u.as_str().unwrap_or("").trim();
            if !t.is_empty() && !out.iter().any(|x| x == t) {
                out.push(t.to_string());
            }
        }
        return out;
    }
    let text = raw.as_str().unwrap_or("").trim();
    if text.is_empty() {
        return Vec::new();
    }
    let mut found = Vec::new();
    for m in re_url_in().find_iter(text) {
        let u = m.as_str().trim_end_matches(['.', ',', ';', ':', ')']);
        if !u.is_empty() && !found.iter().any(|x| x == u) {
            found.push(u.to_string());
        }
    }
    if !found.is_empty() {
        return found;
    }
    text.split(|c: char| c.is_whitespace() || c == ',' || c == ';')
        .filter(|p| !p.is_empty())
        .take(6)
        .map(ToString::to_string)
        .collect()
}

pub fn other_prices(txt: &str, span: &str, fare: &str, flight: &str) -> Vec<String> {
    let fl = flight.trim();
    let want = fare.replace(',', "").trim().to_string();
    if txt.is_empty() || fl.is_empty() || want.is_empty() {
        return Vec::new();
    }
    let mut lines: Vec<&str> = txt
        .lines()
        .filter(|ln| ln.contains(fl) && ln.replace(',', "").contains(&want))
        .collect();
    let line = if lines.len() == 1 {
        lines.remove(0)
    } else {
        let sp = span.trim();
        if !sp.is_empty() && txt.contains(sp) && sp.contains(fl) && sp.replace(',', "").contains(&want)
        {
            sp
        } else {
            return Vec::new();
        }
    };
    if re_flight_on_line().find_iter(line).count() > 1 {
        return Vec::new();
    }
    let mut prices: Vec<String> = Vec::new();
    for cap in re_money_in().captures_iter(line) {
        let v = cap[1].trim();
        if !v.is_empty() && !prices.iter().any(|p| p == v) {
            prices.push(v.to_string());
        }
    }
    if prices.len() != 2 {
        return Vec::new();
    }
    prices
        .into_iter()
        .filter(|v| v.replace(',', "") != want)
        .collect()
}

fn flights_on_page(txt: &str) -> Vec<String> {
    let mut out = Vec::new();
    for ln in txt.lines() {
        if !re_clock_on_line().is_match(ln) {
            continue;
        }
        for cap in re_flight_on_line().captures_iter(ln) {
            let v = cap[1].replace(' ', "").to_ascii_uppercase();
            if !out.contains(&v) {
                out.push(v);
            }
        }
    }
    out
}

fn attach_page_prices(acc: &mut [Row], store: &dyn Store, task_id: Option<i64>) -> usize {
    let mut cache: std::collections::HashMap<String, Option<pageparse::ParseResult>> =
        std::collections::HashMap::new();
    let mut touched = 0usize;
    for r in acc.iter_mut() {
        if r.source_url.is_empty() {
            continue;
        }
        let parsed = cache.entry(r.source_url.clone()).or_insert_with(|| {
            let (_sha, txt) = page_text_get(store, task_id, &r.source_url);
            if txt.is_empty() {
                None
            } else {
                Some(pageparse::parse_page(&txt))
            }
        });
        let Some(res) = parsed.as_ref() else { continue };
        let want: String = r
            .flight
            .to_ascii_uppercase()
            .chars()
            .filter(|c| c.is_ascii_alphanumeric())
            .collect();
        if want.is_empty() {
            continue;
        }
        for pr in &res.rows {
            let got: String = pr
                .flight()
                .to_ascii_uppercase()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric())
                .collect();
            if got != want {
                continue;
            }
            let prices: Vec<i64> = pr
                .prices
                .iter()
                .filter_map(|c| rows::paise(&c.text).filter(|&p| p > 0))
                .collect();
            if prices.len() >= 2 && r.fare.is_some_and(|f| prices.contains(&f)) {
                if r.fare != Some(prices[0]) || r.fare_also != prices[1..] {
                    r.fare = Some(prices[0]);
                    r.fare_also = prices[1..].to_vec();
                    touched += 1;
                }
            }
            break;
        }
    }
    touched
}

fn held_page_with_row(store: &dyn Store, task_id: Option<i64>, row: &Value, cited: &str) -> String {
    let span = row.get("span").and_then(Value::as_str).unwrap_or("").trim();
    let fl = row.get("flight").and_then(Value::as_str).unwrap_or("").trim();
    let want = row
        .get("fare")
        .map(|v| match v {
            Value::String(s) => s.replace(',', "").trim().to_string(),
            Value::Number(n) => n.to_string(),
            _ => String::new(),
        })
        .unwrap_or_default();
    if span.is_empty() && fl.is_empty() {
        return String::new();
    }
    let skip = cited.trim_end_matches('/').to_ascii_lowercase();
    for url in fetched_urls_get(store, task_id) {
        if url.trim_end_matches('/').to_ascii_lowercase() == skip {
            continue;
        }
        let (_sha, txt) = page_text_get(store, task_id, &url);
        if txt.is_empty() {
            continue;
        }
        if !span.is_empty() && txt.contains(span) {
            return url;
        }
        if !fl.is_empty() && txt.contains(fl) && (want.is_empty() || txt.replace(',', "").contains(&want))
        {
            return url;
        }
    }
    String::new()
}

fn coherent_held_page(store: &dyn Store, task_id: Option<i64>, acc: &[Row]) -> Option<(String, usize)> {
    let cited: BTreeSet<&str> = acc
        .iter()
        .map(|r| r.source_url.trim())
        .filter(|u| !u.is_empty())
        .collect();
    for u in fetched_urls_get(store, task_id) {
        if u.trim().is_empty() || cited.contains(u.trim()) {
            continue;
        }
        let (_sha, txt) = page_text_get(store, task_id, &u);
        if txt.is_empty() {
            continue;
        }
        let parsed = pageparse::parse_page(&txt);
        let got: Vec<Row> = parsed
            .rows
            .iter()
            .take(40)
            .filter_map(|pr| {
                let d = json!({
                    "dep": pr.cells.get("dep").map(|c| c.text.as_str()),
                    "arr": pr.cells.get("arr").map(|c| c.text.as_str()),
                    "flight": pr.flight(),
                    "airline": pr.cells.get("airline").map(|c| c.text.as_str()).unwrap_or(""),
                    "fare": pr.cells.get("fare").map(|c| c.text.as_str()),
                    "span": "",
                });
                rows::accept(&d, None, None, None).0
            })
            .collect();
        if got.len() >= 2 && rows::check_set(&got).is_empty() {
            return Some((u, got.len()));
        }
    }
    None
}

pub fn body_has_table(body: &str) -> bool {
    let lines: Vec<&str> = body.lines().collect();
    for i in 0..lines.len().saturating_sub(1) {
        if lines[i].contains('|') && re_sep_line().is_match(lines[i + 1]) {
            return true;
        }
    }
    false
}

fn count_markdown_table_rows(body: &str) -> usize {
    let lines: Vec<&str> = body.lines().collect();
    let mut i = 0usize;
    let mut total = 0usize;
    while i + 1 < lines.len() {
        if lines[i].contains('|') && re_sep_line().is_match(lines[i + 1]) {
            i += 2;
            while i < lines.len() && lines[i].contains('|') && !lines[i].trim().is_empty() {
                total += 1;
                i += 1;
            }
            continue;
        }
        i += 1;
    }
    total
}

pub fn drawn_columns(body: &str) -> Vec<String> {
    let lines: Vec<&str> = body.lines().collect();
    for i in 0..lines.len().saturating_sub(1) {
        let cur = lines[i].trim();
        let nxt = lines[i + 1].trim();
        if cur.contains('|') && nxt.contains('|') && re_sep_line().is_match(nxt) {
            return cur
                .trim_matches('|')
                .split('|')
                .map(|c| c.trim().to_string())
                .filter(|c| !c.is_empty())
                .take(12)
                .collect();
        }
    }
    Vec::new()
}

fn fare_choice_note(pairs: &[(String, String, Vec<String>)], total: usize) -> String {
    if pairs.is_empty() {
        return String::new();
    }
    let money_in = |v: &str| -> String {
        let t = v.trim();
        if re_has_currency().is_match(t) {
            t.to_string()
        } else {
            format!("Rs {t}")
        }
    };
    let shown: Vec<String> = pairs
        .iter()
        .take(3)
        .map(|(flight, printed, others)| {
            let label = if flight.is_empty() { "a flight" } else { flight.as_str() };
            if others.is_empty() {
                format!("{label} shows {}", money_in(printed))
            } else {
                let extra: Vec<String> = others.iter().map(|o| money_in(o)).collect();
                format!("{label} shows {} and {}", money_in(printed), extra.join(" and "))
            }
        })
        .collect();
    let head = if pairs.len() != total {
        format!("{} of the {total} rows carry two prices on the page", pairs.len())
    } else {
        "Every row carries two prices on the page".to_string()
    };
    format!(
        "{head} ({}). Both are shown in the order the page prints them, and the page does not say which of the two is charged.",
        shown.join("; ")
    )
}

fn missing_flights_note(store: &dyn Store, task_id: Option<i64>, acc: &[Row]) -> String {
    if acc.is_empty() {
        return String::new();
    }
    let shown: BTreeSet<String> = acc
        .iter()
        .map(|r| r.flight.replace(' ', "").to_ascii_uppercase())
        .filter(|s| !s.is_empty())
        .collect();
    let mut missing: Vec<String> = Vec::new();
    let mut pages: Vec<String> = Vec::new();
    let mut unread: Vec<String> = Vec::new();
    for r in acc {
        if r.source_url.is_empty() || pages.contains(&r.source_url) {
            continue;
        }
        pages.push(r.source_url.clone());
        let (_sha, txt) = page_text_get(store, task_id, &r.source_url);
        if txt.trim().is_empty() {
            unread.push(r.source_url.clone());
            continue;
        }
        for f in flights_on_page(&txt) {
            if !shown.contains(&f) && !missing.contains(&f) {
                missing.push(f);
            }
        }
    }
    if missing.is_empty() {
        if !unread.is_empty() {
            let which = if unread.len() == 1 {
                "the page this table was built from".to_string()
            } else {
                format!("{} of the pages this table was built from", unread.len())
            };
            let more = if unread.len() > 4 {
                format!(" and {} more", unread.len() - 4)
            } else {
                String::new()
            };
            let head: Vec<&str> = unread.iter().take(4).map(String::as_str).collect();
            return format!(
                "I could not check {which} for flights it lists and this table does not, because the run does not hold that page's text any more: {}{more}. So this table is not known to carry everything the page offered.",
                head.join(", ")
            );
        }
        return String::new();
    }
    let named: Vec<&str> = missing.iter().take(4).map(String::as_str).collect();
    let more = if missing.len() > 4 {
        format!(" and {} more", missing.len() - 4)
    } else {
        String::new()
    };
    let which = if pages.len() == 1 {
        "The page this table was built from".to_string()
    } else {
        format!("The {} pages this table was built from", pages.len())
    };
    let s = if missing.len() == 1 { "" } else { "s" };
    format!(
        "{which} also lists {} flight{s} not in this table: {}{more}.",
        missing.len(),
        named.join(", ")
    )
}

fn drop_split(store: &dyn Store, scope: &str, gap: usize) -> (usize, usize) {
    let recs: Vec<Value> = store
        .kv_get(&format!("rows_rejected:{scope}"))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let n = recs
        .iter()
        .filter(|rec| rec.get("field").and_then(Value::as_str) != Some("source"))
        .count()
        .min(gap);
    (n, gap - n)
}

fn page_claim_sentence(store: &dyn Store, task_id: Option<i64>, scope: &str, acc: &[Row]) -> String {
    if acc.is_empty() {
        return String::new();
    }
    let mut seen: Vec<&str> = Vec::new();
    let mut first: Option<(String, pageparse::ParseResult)> = None;
    for r in acc {
        if !r.source_url.is_empty() && !seen.contains(&r.source_url.as_str()) {
            seen.push(r.source_url.as_str());
            let (sha, txt) = page_text_get(store, task_id, &r.source_url);
            if !txt.is_empty() {
                first = Some((sha, pageparse::parse_page(&txt)));
                break;
            }
        }
    }
    let Some((sha, res)) = first else {
        return String::new();
    };
    let read = res.rows.len();
    let giving = acc.len();
    let mut meta: Value = store
        .kv_get(&format!("page_meta:{sha}"))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({}));
    if let Some(obj) = meta.as_object_mut() {
        obj.insert("read_rows".to_string(), json!(read));
    }
    let _ = store.kv_set(&format!("page_meta:{sha}"), truncate_utf8(&meta.to_string(), 4000));

    let mut parts: Vec<String> = Vec::new();
    if meta.get("control_left").and_then(Value::as_bool).unwrap_or(false) {
        let n = meta.get("expansions").and_then(Value::as_i64).unwrap_or(0);
        let s = if n == 1 { "" } else { "s" };
        parts.push(format!(
            "Flights may be missing from this document: the page still offered to load more after {n} load{s}."
        ));
    }
    let mut said = if res.claimed.is_some() && !res.claimed_text.is_empty() {
        format!("The page states \"{}\", and ", res.claimed_text)
    } else {
        String::new()
    };
    let s = if read == 1 { "" } else { "s" };
    said.push_str(&format!("I read {read} flight{s}"));
    let gap = read.saturating_sub(giving);
    if gap == 0 {
        said.push_str(if read == 1 {
            " and the document carries it."
        } else {
            " and the document carries all of them."
        });
    } else {
        let (n_rej, _) = drop_split(store, scope, gap);
        if n_rej >= gap && n_rej > 0 {
            said.push_str(&format!(
                " and the document carries {giving}: {n_rej} refused by the row checks."
            ));
        } else if n_rej > 0 {
            said.push_str(&format!(
                " and the document carries {giving}: {n_rej} refused by the row checks, and I kept the rest."
            ));
        } else {
            said.push_str(&format!(
                " and the document carries {giving} of them, the rows I kept."
            ));
        }
    }
    parts.push(said);
    let out = parts.join(" ");
    if rows::register_ok(&out) {
        out
    } else {
        String::new()
    }
}

pub fn coverage(store: &dyn Store, scope: &str, acc: &[Row]) -> (usize, usize) {
    let shown: BTreeSet<String> = acc
        .iter()
        .map(|r| r.flight.replace(' ', "").to_ascii_uppercase())
        .filter(|s| !s.is_empty())
        .collect();
    if shown.is_empty() {
        return (0, 0);
    }
    let mut read = shown.clone();
    if let Some(recs) = store
        .kv_get(&format!("rows_rejected:{scope}"))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
    {
        for rec in recs {
            if rec.get("field").and_then(Value::as_str) == Some("source") {
                continue;
            }
            let fl = rec
                .get("flight")
                .and_then(Value::as_str)
                .unwrap_or("")
                .replace(' ', "")
                .to_ascii_uppercase();
            if !fl.is_empty() {
                read.insert(fl);
            }
        }
    }
    (shown.len(), read.len().max(shown.len()))
}

fn coverage_sentence(shown: usize, read: usize) -> String {
    if shown == 0 || read <= shown {
        return String::new();
    }
    format!("This document covers {shown} of the {read} flights read from the page.")
}

fn missing_fields_note(store: &dyn Store, task_id: Option<i64>, ask: &str, acc: &[Row]) -> String {
    if acc.is_empty() || ask.trim().is_empty() {
        return String::new();
    }
    let low = ask.to_ascii_lowercase();
    let asked_extra: &[(&str, &str, &[&str])] = &[
        (
            "aircraft",
            "aircraft type",
            &["aircraft", "aircraft type", "plane type", "equipment", "aircraft model"],
        ),
        (
            "stops",
            "number of stops",
            &["number of stops", "stops", "stopover", "non-stop", "nonstop", "direct"],
        ),
    ];
    let mut missing: Vec<(&str, &str)> = asked_extra
        .iter()
        .filter(|&&(_f, _w, words)| words.iter().any(|w| low.contains(w)))
        .map(|&(f, w, _)| (f, w))
        .collect();
    if missing.is_empty() {
        return String::new();
    }
    let mut seen: Vec<&str> = Vec::new();
    let mut combined = String::new();
    for r in acc {
        if !r.source_url.is_empty() && !seen.contains(&r.source_url.as_str()) {
            seen.push(r.source_url.as_str());
            let (_sha, txt) = page_text_get(store, task_id, &r.source_url);
            combined.push_str(&txt);
            combined.push('\n');
        }
    }
    if !combined.trim().is_empty() {
        missing.retain(|&(f, _)| !rows::field_on_page(&combined, f));
    }
    if missing.is_empty() {
        return String::new();
    }
    let names: Vec<&str> = missing.iter().map(|&(_, w)| w).take(3).collect();
    let txt = if names.len() == 1 {
        format!("The {} is not listed on the page this came from.", names[0])
    } else {
        let joined = format!(
            "{} and {}",
            names[..names.len() - 1].join(", "),
            names[names.len() - 1]
        );
        format!("The {joined} are not listed on the page this came from.")
    };
    if rows::register_ok(&txt) {
        txt
    } else {
        String::new()
    }
}

fn check_words(kind: &str) -> (&'static str, &'static str) {
    match kind {
        "structure" => (
            "one page per row",
            "split it so each row cites the single page its values came from, or drop the field that came from the other page",
        ),
        "provenance" => (
            "a page this run fetched",
            "fetch the page this row cites in this run, then quote its text",
        ),
        "evidence" => (
            "every field on the page it cites",
            "read the {field} off the page this row cites, or leave the row out",
        ),
        _ => (
            "the row holds together",
            "make the row say one flight with one fare from one page",
        ),
    }
}

fn rejection_records(
    store: &dyn Store,
    task_id: Option<i64>,
    rej: &[(usize, Value, Vec<Problem>)],
) -> Vec<Value> {
    let order = |c: &str| match c {
        "structure" => 0,
        "provenance" => 1,
        "evidence" => 2,
        _ => 3,
    };
    let mut out = Vec::new();
    for (pos, raw, why) in rej {
        let mut sorted = why.clone();
        sorted.sort_by_key(|p| (order(&p.check), if p.layer == "page" { 0 } else { 1 }));
        let Some(first) = sorted.first() else { continue };
        let (mut check, mut fix) = check_words(&first.check);
        let field = if first.field.is_empty() {
            "row"
        } else {
            first.field.as_str()
        };
        if first.check == "provenance" && field == "fare" {
            check = "the page the fare came from";
            fix = "cite the page the fare came from in the document's sources, or leave the fare out";
        } else if first.check == "evidence" && field == "source" {
            check = "the row's quote from the page it cites";
            fix = "quote the page's words for this row exactly as they appear, or leave the row out";
        }
        let mut reasons: Vec<String> = vec![first.text.clone()];
        for p in &sorted[1..] {
            if p.text != first.text {
                reasons.push(p.text.clone());
            }
        }
        let mut rec = json!({
            "row": pos,
            "flight": raw.get("flight").and_then(Value::as_str).unwrap_or(""),
            "airline": raw.get("airline").and_then(Value::as_str).unwrap_or(""),
            "dep": raw.get("dep").and_then(Value::as_str).unwrap_or(""),
            "arr": raw.get("arr").and_then(Value::as_str).unwrap_or(""),
            "fare": raw.get("fare").map(|v| match v {
                Value::String(s) => s.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            }).unwrap_or_default(),
            "field": field,
            "check": check,
            "kind": first.check,
            "why": reasons,
            "fix": fix.replace("{field}", field),
        });
        let src = raw
            .get("source_url")
            .or_else(|| raw.get("source"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        if !src.is_empty() {
            if let Some(obj) = rec.as_object_mut() {
                obj.insert("page".to_string(), json!(src));
                let (_sha, txt) = page_text_get(store, task_id, src);
                let flat = rows::norm_ws(&txt);
                if !flat.is_empty() {
                    let excerpt = if flat.chars().count() <= PAGE_EXCERPT_CHARS {
                        flat
                    } else {
                        let head: String = flat.chars().take(675).collect();
                        let tail_chars = PAGE_EXCERPT_CHARS - 675;
                        let total = flat.chars().count();
                        let tail: String = flat.chars().skip(total - tail_chars).collect();
                        format!("{head} ... [{total} characters on the page] ... {tail}")
                    };
                    obj.insert("page_excerpt".to_string(), json!(excerpt));
                }
            }
        }
        out.push(rec);
    }
    out
}

fn why_join(reasons: &[String], limit: usize) -> String {
    let mut out = Vec::new();
    let mut used = 0usize;
    let total = reasons.len();
    for r in reasons {
        let txt = r.trim();
        if txt.is_empty() {
            continue;
        }
        if !out.is_empty() && used + txt.len() + 2 > limit {
            break;
        }
        out.push(txt);
        used += txt.len() + 2;
    }
    let joined = out.join("; ");
    let dropped = total.saturating_sub(out.len());
    if dropped > 0 {
        let s = if dropped == 1 { "" } else { "s" };
        format!("{joined} (+{dropped} more reason{s})")
    } else {
        joined
    }
}

pub fn rejection_note(store: &dyn Store, scope: &str) -> String {
    let recs: Vec<Value> = store
        .kv_get(&format!("rows_rejected:{scope}"))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    if recs.is_empty() {
        return String::new();
    }
    let mut parts = Vec::new();
    for r in recs.iter().take(6) {
        let fl = r.get("flight").and_then(Value::as_str).unwrap_or("");
        let air = r.get("airline").and_then(Value::as_str).unwrap_or("");
        let who = if !fl.is_empty() || !air.is_empty() {
            [fl, air]
                .into_iter()
                .filter(|x| !x.is_empty())
                .collect::<Vec<_>>()
                .join(" ")
        } else {
            let dep = r.get("dep").and_then(Value::as_str).unwrap_or("");
            let arr = r.get("arr").and_then(Value::as_str).unwrap_or("");
            let times = [dep, arr]
                .into_iter()
                .filter(|x| !x.is_empty())
                .collect::<Vec<_>>()
                .join(" ");
            if times.is_empty() {
                "no flight named".to_string()
            } else {
                times
            }
        };
        let why_list: Vec<String> = r
            .get("why")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .take(2)
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect()
            })
            .unwrap_or_default();
        let why = why_join(&why_list, 260);
        let row_n = r.get("row").and_then(Value::as_u64).unwrap_or(0);
        let field = r.get("field").and_then(Value::as_str).unwrap_or("row");
        let check = r.get("check").and_then(Value::as_str).unwrap_or("");
        let fix = r.get("fix").and_then(Value::as_str).unwrap_or("");
        let why_seg = if why.is_empty() {
            String::new()
        } else {
            format!("{why}. ")
        };
        parts.push(format!(
            "row {row_n} ({who}) was rejected on its {field}: {why_seg}it needs {check} - {fix}"
        ));
    }
    let quoted = recs
        .iter()
        .find_map(|r| {
            let ex = r.get("page_excerpt").and_then(Value::as_str)?;
            let page = r.get("page").and_then(Value::as_str).unwrap_or("");
            Some(format!(
                " The page {page} says, in the copy this run stored: \"{ex}\""
            ))
        })
        .unwrap_or_default();
    format!(
        " The document does not hold {} of the rows you sent, and this is why: {}.{quoted} Fix those rows and build it again if you can; anything you cannot fix is left out.",
        recs.len(),
        parts.join("; ")
    )
}

const STATE_KEYS: [&str; 6] = [
    "doc_rows",
    "doc_cite",
    "rows_rejected",
    "rows_contract",
    "doc_cover",
    "doc_scope",
];

pub fn save_state_snapshot(store: &dyn Store, scope: &str) -> Vec<(&'static str, Option<String>)> {
    STATE_KEYS
        .iter()
        .map(|&k| (k, store.kv_get(&format!("{k}:{scope}")).ok().flatten()))
        .collect()
}

pub fn restore_state_snapshot(store: &dyn Store, scope: &str, snap: &[(&'static str, Option<String>)]) {
    for (k, val) in snap {
        let key = format!("{k}:{scope}");
        match val {
            Some(v) => {
                let _ = store.kv_set(&key, v);
            }
            None => {
                let _ = store.kv_del(&key);
            }
        }
    }
}

pub enum DocRowsOutcome {
    Body(String),
    AllRejected { rejected_note: String },
    SetRefused { message: String },
}

/// Validate worker-supplied `rows` against stored page text, update the task's
/// row state in `store`, and return the rendered markdown table (or the
/// untouched prose `body` when `rows` is `None`).
///
/// A markdown pipe table written in `body` without `rows` is never read back
/// as rows: it is counted under `rows_prose_table:n` and `rows_contract:<scope>`.
#[allow(clippy::too_many_arguments)]
pub fn doc_rows_state(
    store: &dyn Store,
    task_id: Option<i64>,
    body: &str,
    sources: &[String],
    date: &str,
    rows_arg: Option<&[Value]>,
    ask_title: &str,
    ask_brief: &str,
) -> DocRowsOutcome {
    let scope = scope_key(task_id);
    let Some(proposed) = rows_arg.filter(|r| !r.is_empty()) else {
        let n_parsed = count_markdown_table_rows(body);
        if n_parsed > 0 {
            let prev_n = store
                .kv_get("rows_prose_table:n")
                .ok()
                .flatten()
                .and_then(|s| s.parse::<usize>().ok())
                .unwrap_or(0);
            let _ = store.kv_set("rows_prose_table:n", &(prev_n + 1).to_string());
            let _ = store.kv_set(&format!("rows_contract:{scope}"), &format!("prose-table:{n_parsed}"));
        } else {
            let _ = store.kv_set(&format!("rows_contract:{scope}"), "no-table");
        }
        let _ = store.kv_set(&format!("doc_rows:{scope}"), "[]");
        let _ = store.kv_set(&format!("doc_cite:{scope}"), "[]");
        return DocRowsOutcome::Body(body.to_string());
    };

    let codes = rows::load_codes(Some(store.data_dir()));
    let mut acc: Vec<Row> = Vec::new();
    let mut rej: Vec<(usize, Value, Vec<Problem>)> = Vec::new();
    let mut fare_notes: Vec<(String, String, Vec<String>)> = Vec::new();

    for (idx, raw) in proposed.iter().enumerate() {
        let pos = idx + 1;
        let Some(obj) = raw.as_object() else {
            rej.push((pos, raw.clone(), vec![Problem::shape("not a row", "row")]));
            continue;
        };
        let span = obj.get("span").and_then(Value::as_str).unwrap_or("").trim();
        if span.is_empty() {
            rej.push((
                pos,
                raw.clone(),
                vec![Problem::new(
                    "the row carries no source text, so no value in it can be traced",
                    "evidence",
                    "source",
                    "",
                )],
            ));
            continue;
        }
        let pages = cited_pages(raw);
        if pages.len() > 1 {
            let shown: Vec<&str> = pages.iter().take(3).map(String::as_str).collect();
            rej.push((
                pos,
                raw.clone(),
                vec![Problem::new(
                    format!(
                        "this row cites {} pages ({}): a row comes from one page, so split it into one row per page or drop the field that came from the other one",
                        pages.len(),
                        shown.join(", ")
                    ),
                    "structure",
                    "source",
                    "",
                )],
            ));
            continue;
        }
        let Some(first_src) = pages.first() else {
            let held = fetched_urls_get(store, task_id);
            let mut say = "the row names no page it came from".to_string();
            if let Some(first) = held.first() {
                if held.len() == 1 {
                    say.push_str(&format!("; this run read {first}, so put that address in the row's source field"));
                } else {
                    say.push_str(&format!(
                        "; this run read {} pages, starting with {first}, so put that address in the row's source field",
                        held.len()
                    ));
                }
            }
            rej.push((pos, raw.clone(), vec![Problem::new(say, "provenance", "source", "")]));
            continue;
        };
        let (resolved_url, resolve_why) = resolve_cited_page(store, task_id, first_src);
        let (sha, txt) = if resolved_url.is_empty() {
            (String::new(), String::new())
        } else {
            page_text_get(store, task_id, &resolved_url)
        };
        if txt.is_empty() {
            let why = if resolve_why.is_empty() {
                unheld_reason(store, task_id, &resolved_url)
            } else {
                resolve_why
            };
            rej.push((pos, raw.clone(), vec![Problem::new(why, "provenance", "source", "")]));
            continue;
        }

        let mut stripped = serde_json::Map::new();
        for (k, v) in obj {
            if ROW_KEYS.contains(&k.as_str()) {
                continue;
            }
            let s = match v {
                Value::String(s) => s.trim().to_string(),
                Value::Number(n) => n.to_string(),
                _ => continue,
            };
            if !s.is_empty() && !rows::on_page(&txt, k, &s) {
                stripped.insert(k.clone(), json!(rows::CARRIED_NO_BASIS));
            }
        }
        let fare_s = obj
            .get("fare")
            .map(|v| match v {
                Value::String(s) => s.clone(),
                Value::Number(n) => n.to_string(),
                _ => String::new(),
            })
            .unwrap_or_default();
        let fl_s = obj.get("flight").and_then(Value::as_str).unwrap_or("");
        let alt = other_prices(&txt, span, &fare_s, fl_s);
        if !alt.is_empty() {
            fare_notes.push((fl_s.to_string(), fare_s.clone(), alt));
        }

        let row_date = obj
            .get("date")
            .and_then(Value::as_str)
            .filter(|d| !d.trim().is_empty())
            .unwrap_or(date);
        let candidate = json!({
            "dep": obj.get("dep"),
            "arr": obj.get("arr"),
            "flight": obj.get("flight"),
            "airline": obj.get("airline"),
            "fare": obj.get("fare"),
            "duration": obj.get("duration"),
            "stops": obj.get("stops"),
            "stripped": stripped,
            "fare_source": obj.get("fare_source").and_then(Value::as_str).unwrap_or(""),
            "date": row_date,
            "span": span,
            "source_url": resolved_url,
            "source_hash": sha,
        });
        let (one, why) = rows::accept(&candidate, Some(sources), Some(&codes), Some(&txt));
        match one {
            Some(row) => acc.push(row),
            None => {
                let needs_hint = why
                    .iter()
                    .any(|p| p.check == "evidence" || p.check == "provenance");
                let alt_url = if needs_hint {
                    held_page_with_row(store, task_id, &candidate, &resolved_url)
                } else {
                    String::new()
                };
                let patched = if alt_url.is_empty() {
                    why
                } else {
                    why.into_iter()
                        .map(|p| {
                            Problem::new(
                                format!(
                                    "{}. Cite {alt_url} instead: this row's line is on that page, which this run already read.",
                                    p.text
                                ),
                                &p.check,
                                &p.field,
                                &p.layer,
                            )
                        })
                        .collect()
                };
                rej.push((pos, raw.clone(), patched));
            }
        }
    }

    let mut rej_recs = rejection_records(store, task_id, &rej);
    for rec in &mut rej_recs {
        let has_recite = rec
            .get("why")
            .and_then(Value::as_array)
            .is_some_and(|arr| arr.iter().any(|w| w.as_str().is_some_and(|s| s.contains(" Cite http"))));
        if has_recite {
            if let Some(obj) = rec.as_object_mut() {
                let f = obj.get("fix").and_then(Value::as_str).unwrap_or("").trim();
                if !f.contains("re-cite") {
                    let add = "or re-cite this row to the page named in the reason, which this run already read";
                    let updated = if f.is_empty() {
                        "Or re-cite this row to the page named in the reason, which this run already read".to_string()
                    } else {
                        format!("{f}, {add}")
                    };
                    obj.insert("fix".to_string(), json!(updated));
                }
            }
        }
    }
    let rej_save: Vec<Value> = rej_recs.iter().take(MAX_REJECTED).cloned().collect();
    if let Ok(raw) = serde_json::to_string(&rej_save) {
        let _ = store.kv_set(&format!("rows_rejected:{scope}"), &raw);
    }

    let mut keep_cite: Vec<String> = Vec::new();
    for r in &acc {
        if !r.source_url.is_empty() && !keep_cite.contains(&r.source_url) {
            keep_cite.push(r.source_url.clone());
        }
    }
    let cite_save: Vec<String> = keep_cite.into_iter().take(8).collect();
    if let Ok(raw) = serde_json::to_string(&cite_save) {
        let _ = store.kv_set(&format!("doc_cite:{scope}"), &raw);
    }

    if !acc.is_empty() {
        let set_probs = rows::check_set(&acc);
        if !set_probs.is_empty() {
            let msgs: Vec<String> = set_probs.iter().take(6).map(|p| p.text.clone()).collect();
            if let Ok(raw) = serde_json::to_string(&msgs) {
                let _ = store.kv_set(&format!("rows_set:{scope}"), &raw);
            }
            let said = msgs.iter().take(2).cloned().collect::<Vec<_>>().join(" ");
            let alt_hint = coherent_held_page(store, task_id, &acc)
                .map(|(u, n)| {
                    format!(
                        " This run also read {u}, which lists {n} flights for this route and does not contradict itself: build from that page instead."
                    )
                })
                .unwrap_or_default();
            return DocRowsOutcome::SetRefused {
                message: format!(
                    "error: the rows from this page contradict each other, so nothing was built from it. {said}.{alt_hint} Read a page that agrees with itself for this route, or report that the page contradicts itself and what it says."
                ),
            };
        }
    }

    if !acc.is_empty() {
        attach_page_prices(&mut acc, store, task_id);
        let mut out = rows::render_body(&acc, &[]);
        let ask_combined = format!("{ask_title} {ask_brief}");
        let mut covers: Vec<String> = [
            rows::strip_note(&acc),
            missing_fields_note(store, task_id, &ask_combined, &acc),
            rows::checked_close(&acc, true),
            fare_choice_note(&fare_notes, acc.len()),
            missing_flights_note(store, task_id, &acc),
            page_claim_sentence(store, task_id, &scope, &acc),
        ]
        .into_iter()
        .filter(|s| !s.trim().is_empty())
        .collect();
        let (shown, read) = coverage(store, &scope, &acc);
        let cov_say = coverage_sentence(shown, read);
        if !cov_say.is_empty() && !covers.iter().any(|n| n.contains("I read ")) {
            covers.push(cov_say);
        }
        let _ = store.kv_set(
            &format!("doc_cover:{scope}"),
            &json!({
                "shown": shown,
                "read": read,
                "basis": "rows the parse found in the page's own lines",
            })
            .to_string(),
        );
        for note in &covers {
            out.push_str("\n\n");
            out.push_str(note);
        }
        let held: Vec<Value> = acc.iter().take(MAX_DOC_ROWS).map(Row::to_dict).collect();
        if let Ok(raw) = serde_json::to_string(&held) {
            let _ = store.kv_set(&format!("doc_rows:{scope}"), &raw);
        }
        let scope_air = if let Some(first_url) = acc.first().map(|r| r.source_url.as_str()).filter(|u| !u.is_empty()) {
            let (_sha, pt) = page_text_get(store, task_id, first_url);
            let (air, _sig) = rows::page_scope(&pt);
            if !air.is_empty() {
                out.push_str(&format!(
                    "\n\nThe page this came from covers {air} only, so other airlines' flights on this route are not covered here."
                ));
            }
            air
        } else {
            String::new()
        };
        let _ = store.kv_set(&format!("doc_scope:{scope}"), &scope_air);
        let contract = if rej.is_empty() {
            format!("worker:rows:{}", acc.len())
        } else {
            format!("worker:rows:{}/dropped:{}", acc.len(), rej.len())
        };
        let _ = store.kv_set(&format!("rows_contract:{scope}"), &contract);
        return DocRowsOutcome::Body(out);
    }

    let _ = store.kv_set(&format!("doc_rows:{scope}"), "[]");
    let contract = if rej.is_empty() {
        "no-table".to_string()
    } else {
        format!("rejected:{}", rej.len())
    };
    let _ = store.kv_set(&format!("rows_contract:{scope}"), &contract);
    DocRowsOutcome::AllRejected {
        rejected_note: rejection_note(store, &scope),
    }
}

/// Remove unbacked parenthetical numbers from a title when they match no row
/// count, flight count, fare, clock time, or caller-supplied parse count.
pub fn title_figures_backed(title: &str, rows: &[Value], extra: &[i64]) -> (String, usize) {
    if title.is_empty() {
        return (String::new(), 0);
    }
    let mut known: BTreeSet<String> = BTreeSet::new();
    let mut flights: BTreeSet<String> = BTreeSet::new();
    for r in rows {
        let fl = r
            .get("flight")
            .and_then(Value::as_str)
            .unwrap_or("")
            .replace(' ', "")
            .to_ascii_uppercase();
        if !fl.is_empty() {
            flights.insert(fl);
        }
        if let Some(fare) = r.get("fare").and_then(Value::as_i64) {
            let full = rows::money(fare);
            let bare = full.strip_prefix("Rs ").unwrap_or(&full);
            known.insert(bare.to_string());
            known.insert(bare.replace(',', ""));
        }
        for k in ["dep", "arr"] {
            if let Some(v) = r.get(k).and_then(Value::as_i64) {
                known.insert(rows::hhm(v));
            }
        }
        if let Some(v) = r.get("duration").and_then(Value::as_i64) {
            known.insert(v.to_string());
        }
    }
    known.insert(rows.len().to_string());
    known.insert(flights.len().to_string());
    for &x in extra {
        known.insert(x.to_string());
    }
    static PAREN: OnceLock<Regex> = OnceLock::new();
    static MULTI_SPACE: OnceLock<Regex> = OnceLock::new();
    let paren = PAREN.get_or_init(|| Regex::new(r"\([^()]*\)").unwrap());
    let spaces = MULTI_SPACE.get_or_init(|| Regex::new(r"\s{2,}").unwrap());
    let mut out = title.to_string();
    let mut dropped = 0usize;
    let matches: Vec<String> = paren.find_iter(title).map(|m| m.as_str().to_string()).collect();
    for whole in matches {
        let inner = &whole[1..whole.len() - 1];
        let bad = re_num_in_text().find_iter(inner).any(|m| {
            let tok = m.as_str();
            !known.contains(tok) && !known.contains(&tok.replace(',', ""))
        });
        if bad {
            out = out.replace(&whole, "");
            dropped += 1;
        }
    }
    (spaces.replace_all(&out, " ").trim().to_string(), dropped)
}

/// Annotate the departure cell (never the fare cell) when a table row departs
/// outside every requested clock time by more than 90 minutes.
pub fn rows_outside_window(body: &str, asks: &[String]) -> (String, usize) {
    let mut targets: Vec<i64> = Vec::new();
    for a in asks {
        if let Some(m) = rows::clock_minutes(a) {
            targets.push(m);
        } else {
            for (_s, _e, m) in rows::clock_spans(a) {
                targets.push(m);
            }
        }
    }
    if targets.is_empty() {
        return (body.to_string(), 0);
    }
    let lines: Vec<&str> = body.lines().collect();
    let mut out: Vec<String> = Vec::with_capacity(lines.len());
    let mut dep_col: Option<usize> = None;
    let mut in_table = false;
    let mut marked = 0usize;

    for (i, &ln) in lines.iter().enumerate() {
        let trimmed = ln.trim();
        if !in_table && trimmed.contains('|') && lines.get(i + 1).is_some_and(|n| re_sep_line().is_match(n)) {
            let headers: Vec<String> = trimmed
                .trim_matches('|')
                .split('|')
                .map(|c| c.trim().to_ascii_lowercase())
                .collect();
            dep_col = headers
                .iter()
                .position(|h| h.starts_with("dep"));
            in_table = true;
            out.push(ln.to_string());
            continue;
        }
        if in_table && re_sep_line().is_match(trimmed) {
            out.push(ln.to_string());
            continue;
        }
        if in_table && (!trimmed.contains('|') || trimmed.is_empty()) {
            in_table = false;
            dep_col = None;
            out.push(ln.to_string());
            continue;
        }
        if in_table {
            let mut cells: Vec<String> = trimmed
                .trim_matches('|')
                .split('|')
                .map(|c| c.trim().to_string())
                .collect();
            if let Some(idx) = dep_col.filter(|&k| k < cells.len()) {
                if let Some(dep_m) = rows::clock_minutes(&cells[idx]) {
                    let near = targets.iter().any(|&t| {
                        (((dep_m - t + 720).rem_euclid(1440)) - 720).abs() <= 90
                    });
                    if !near && !cells[idx].contains("outside the hour asked for") {
                        cells[idx].push_str(" (outside the hour asked for)");
                        marked += 1;
                    }
                }
            }
            out.push(format!("| {} |", cells.join(" | ")));
        } else {
            out.push(ln.to_string());
        }
    }
    (out.join("\n"), marked)
}

/// Guard a follow-up reply against the most recently delivered task's stored
/// `doc_rows:<id>`: drop sentences citing unbacked flights/fares and prepend
/// the gathering date when answering from an earlier day in the owner's zone.
pub fn task_rows_guard(
    store: &dyn Store,
    tz_name: &str,
    now_unix: f64,
    text: &str,
) -> (String, Vec<String>) {
    if text.trim().is_empty() {
        return (text.to_string(), Vec::new());
    }
    let mut delivered = store
        .recent_tasks(20)
        .unwrap_or_default()
        .into_iter()
        .filter(|t| t.delivered)
        .collect::<Vec<_>>();
    delivered.sort_by(|a, b| {
        let fa = a.finished.unwrap_or(0.0);
        let fb = b.finished.unwrap_or(0.0);
        fb.partial_cmp(&fa)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.id.cmp(&a.id))
    });
    let Some(task) = delivered.first() else {
        return (text.to_string(), Vec::new());
    };
    let rows_val: Vec<Value> = store
        .kv_get(&format!("doc_rows:{}", task.id))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    if rows_val.is_empty() {
        return (text.to_string(), Vec::new());
    }
    let today = stick_core::tz::day_in(tz_name, now_unix).unwrap_or_default();
    let today_opt = if today.is_empty() {
        None
    } else {
        Some(today.as_str())
    };
    let issues = rows::answer_check(text, &rows_val, today_opt);
    if issues.is_empty() {
        return (text.to_string(), Vec::new());
    }
    let mut stale_day: Option<String> = None;
    let mut bad_tokens: Vec<String> = Vec::new();
    for iss in issues {
        if let Some(day) = iss.strip_prefix("rows from ") {
            stale_day = Some(day.to_string());
        } else {
            bad_tokens.push(iss);
        }
    }
    let mut kept = Vec::new();
    let mut dropped = Vec::new();
    if bad_tokens.is_empty() {
        kept.push((text.to_string(), String::new()));
    } else {
        for (sent, sep) in lookup::split_sentences_with_seps(text) {
            if !sent.trim().is_empty() && bad_tokens.iter().any(|tok| sent.contains(tok.as_str())) {
                dropped.push(sent);
            } else {
                kept.push((sent, sep));
            }
        }
    }
    let mut out = kept
        .into_iter()
        .map(|(s, sp)| format!("{s}{sp}"))
        .collect::<String>()
        .trim()
        .to_string();
    if let Some(day) = stale_day {
        if out.is_empty() {
            out = format!("From the rows gathered on {day}.");
        } else {
            out = format!("From the rows gathered on {day}: {out}");
        }
    }
    (out, dropped)
}

/// Convert validated `Row` JSON dicts from `doc_rows:<scope>` into spreadsheet
/// rows (`header` + one row per accepted entry).
pub fn spreadsheet_rows_from_doc_rows(store: &dyn Store, scope: &str) -> Vec<Vec<String>> {
    let stored: Vec<Value> = store
        .kv_get(&format!("doc_rows:{scope}"))
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    if stored.is_empty() {
        return Vec::new();
    }
    let mut out = vec![vec![
        "Flight".to_string(),
        "Airline".to_string(),
        "Departs".to_string(),
        "Arrives".to_string(),
        "Duration".to_string(),
        "Fare".to_string(),
    ]];
    for v in &stored {
        let r = Row::from_dict(v);
        let vals = rows::cell_values(&r);
        out.push(
            rows::FIELDS
                .iter()
                .map(|f| vals.get(f).cloned().unwrap_or_else(|| rows::NOT_STATED.to_string()))
                .collect(),
        );
    }
    out
}

/// Read-only tool that parses a fetched page cell by cell with byte offsets
/// and returns only the rows verified by `locate`, `re_extract`, and duration
/// arithmetic, ready to hand straight into `pdf(kind="table", rows=...)`.
pub struct ParsePageRowsTool {
    store: Arc<dyn Store>,
    _clock: Arc<dyn Clock>,
}

impl ParsePageRowsTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, _clock: clock }
    }
}

#[async_trait]
impl Tool for ParsePageRowsTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "parse_page_rows".to_string(),
            description: "Parse a fetched flight/price page cell by cell from its stored text (byte offsets + independent re-extraction + duration arithmetic) and return verified rows ready to pass into pdf(kind='table', rows=...) or spreadsheet. Never invent row values — always fetch the page first with web_fetch, then pass its URL here.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Exact URL already read by web_fetch in this run."
                    }
                },
                "required": ["url"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let url = str_arg(&args, "url");
        if url.is_empty() {
            return Err(ToolError::InvalidArgs("url is required".to_string()));
        }
        let (resolved, resolve_why) = resolve_cited_page(self.store.as_ref(), ctx.task_id, url);
        let (sha, text) = if resolved.is_empty() {
            (String::new(), String::new())
        } else {
            page_text_get(self.store.as_ref(), ctx.task_id, &resolved)
        };
        if text.trim().is_empty() {
            let why = if resolve_why.is_empty() {
                unheld_reason(self.store.as_ref(), ctx.task_id, if resolved.is_empty() { url } else { &resolved })
            } else {
                resolve_why
            };
            return Ok(ToolOutput::err(format!(
                "Could not parse rows for {url}: {why}. Fetch the page with web_fetch first."
            )));
        }

        let res = pageparse::parse_page(&text);
        let mut verified = Vec::new();
        let mut rejected = Vec::new();
        let mut all_problems: Vec<String> = Vec::new();

        for row in &res.rows {
            let probs = pageparse::check_row(row, &text);
            if !probs.is_empty() {
                all_problems.extend(probs.iter().cloned());
                rejected.push(json!({
                    "flight": row.flight(),
                    "problems": probs,
                }));
                continue;
            }
            let span = if row.line_start <= row.line_end
                && row.line_end <= text.len()
                && text.is_char_boundary(row.line_start)
                && text.is_char_boundary(row.line_end)
            {
                text[row.line_start..row.line_end].to_string()
            } else {
                String::new()
            };
            let fare = if row.prices.len() == 2 {
                json!(format!("Rs {} (Rs {})", row.prices[0].text, row.prices[1].text))
            } else if let Some(c) = row.cells.get("fare") {
                json!(c.text)
            } else {
                Value::Null
            };
            let stops_val = match row.cells.get("stops").map(|c| c.text.as_str()) {
                Some(s) => {
                    let low = s.to_ascii_lowercase();
                    if low.contains("non") || low.contains("direct") {
                        json!(0)
                    } else if low.starts_with("1 ") || low.starts_with("one ") {
                        json!(1)
                    } else if low.starts_with("2 ") {
                        json!(2)
                    } else {
                        json!(s)
                    }
                }
                None => Value::Null,
            };
            verified.push(json!({
                "flight": row.cells.get("flight").map(|c| c.text.as_str()).unwrap_or(""),
                "airline": row.cells.get("airline").map(|c| c.text.as_str()).unwrap_or(""),
                "dep": row.cells.get("dep").map(|c| c.text.as_str()).unwrap_or(""),
                "arr": row.cells.get("arr").map(|c| c.text.as_str()).unwrap_or(""),
                "duration": row.cells.get("duration").map(|c| c.text.as_str()).unwrap_or(""),
                "stops": stops_val,
                "fare": fare,
                "fare_source": resolved,
                "span": span,
                "source": resolved,
                "source_hash": sha,
            }));
        }

        let mut meta: Value = self
            .store
            .kv_get(&format!("page_meta:{sha}"))
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_else(|| json!({}));
        if let Some(obj) = meta.as_object_mut() {
            obj.insert("read_rows".to_string(), json!(res.rows.len()));
        }
        let _ = self
            .store
            .kv_set(&format!("page_meta:{sha}"), truncate_utf8(&meta.to_string(), 4000));

        let sentence = pageparse::reader_sentence(&res, Some(verified.len()), &all_problems);
        let payload = json!({
            "version": res.version,
            "url": resolved,
            "source_hash": sha,
            "rows": verified,
            "rejected": rejected,
            "unread": res.unread.iter().map(|(l, r)| json!({"line": l, "reason": r})).collect::<Vec<_>>(),
            "ambiguous": res.ambiguous.iter().map(|(l, f, r)| json!({"line": l, "flight": f, "reason": r})).collect::<Vec<_>>(),
            "loose_count": res.loose.len(),
            "repeats_count": res.repeats.len(),
            "claimed": res.claimed,
            "claimed_text": res.claimed_text,
            "reader_sentence": sentence,
        });
        let rendered = serde_json::to_string_pretty(&payload).unwrap_or_else(|_| payload.to_string());
        Ok(ToolOutput::ok(wrap_untrusted("PAGE ROWS", &rendered)))
    }
}

/// Register table parsing tool on both `worker_tools` and `front_tools`.
pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(ParsePageRowsTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
    ));
    shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(Arc::clone(&tool));
    shared
        .worker_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(tool);
}
