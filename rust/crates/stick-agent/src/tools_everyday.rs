//! Group 1 everyday tools:
//! `date_math`, `convert`, `weather`, `maps`, `day_view`, `schedule_task`,
//! `manage_schedule`, `set_setting`, `agent_settings`, `react`.

#![deny(unsafe_code)]

use crate::cron::{cadence_words, cron_next, parse_cron_checked};
use crate::settings;
use crate::tools::ApprovalBroker;
use crate::tools_approval::{
    clip_str, format_ymd, is_worker_ctx, parse_local_day, percent_encode, str_arg, wrap_untrusted,
    ApprovalNonces,
};
use crate::web_tools::WebRuntime;
use async_trait::async_trait;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;
use stick_core::clock::Clock;
use stick_core::dates::{civil_from_days, days_from_civil, days_in_month, parse_when_simple, weekday_sun0, ParsedWhen};
use stick_core::{
    tz, AccessMode, Channel, Config, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec,
};
use stick_integrations::google::{auth::GoogleAuth, gcal};
use stick_web::egress::GetOptions;
use stick_web::world;

const MAX_ACTIVE_SCHEDULES: usize = 20;
const PAUSED_SCHEDULES_KV: &str = "paused_schedules";
const INVISIBLE_CHARS: &[char] = &['\u{200b}', '\u{200c}', '\u{200d}', '\u{2060}', '\u{feff}', '\u{00ad}'];

/// Shared bridge so `set_setting` and `agent_settings` mutate the live
/// `Config` snapshot without creating an `Arc` cycle or exposing `AgentShared`.
pub(crate) trait ConfigAccess: Send + Sync {
    fn get_config(&self) -> Option<Config>;
    fn set_config(&self, cfg: Config);
}

#[derive(Default)]
pub(crate) struct MutexConfigAccess(pub(crate) Mutex<Option<Config>>);

impl ConfigAccess for MutexConfigAccess {
    fn get_config(&self) -> Option<Config> {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn set_config(&self, cfg: Config) {
        *self.0.lock().unwrap_or_else(|e| e.into_inner()) = Some(cfg);
    }
}

// ---------------- date_math ----------------

fn month_number(name: &str) -> Option<u32> {
    const FULL: [&str; 12] = [
        "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    ];
    const ABBR: [&str; 12] = [
        "jan", "feb", "mar", "apr", "may", "jun",
        "jul", "aug", "sep", "oct", "nov", "dec",
    ];
    let low = name.to_ascii_lowercase();
    FULL.iter()
        .position(|m| *m == low)
        .or_else(|| ABBR.iter().position(|m| *m == low))
        .map(|i| i as u32 + 1)
}

fn valid_ymd(y: i64, m: u32, d: u32) -> Option<(i64, u32, u32)> {
    if (1..=12).contains(&m) && d >= 1 && d <= days_in_month(y, m) {
        Some((y, m, d))
    } else {
        None
    }
}

fn parse_world_date(text: &str) -> Result<(i64, u32, u32), String> {
    static DASH_YMD: OnceLock<Regex> = OnceLock::new();
    static DASH_DMY: OnceLock<Regex> = OnceLock::new();
    static SLASH_DMY: OnceLock<Regex> = OnceLock::new();
    static SLASH_YMD: OnceLock<Regex> = OnceLock::new();
    static D_MON_Y: OnceLock<Regex> = OnceLock::new();
    static MON_D_Y: OnceLock<Regex> = OnceLock::new();
    let s = text.trim();
    let ymd = DASH_YMD.get_or_init(|| Regex::new(r"^(\d{4})-(\d{1,2})-(\d{1,2})$").unwrap());
    let dmy = DASH_DMY.get_or_init(|| Regex::new(r"^(\d{1,2})-(\d{1,2})-(\d{4})$").unwrap());
    let sdmy = SLASH_DMY.get_or_init(|| Regex::new(r"^(\d{1,2})/(\d{1,2})/(\d{4})$").unwrap());
    let symd = SLASH_YMD.get_or_init(|| Regex::new(r"^(\d{4})/(\d{1,2})/(\d{1,2})$").unwrap());
    let dmon = D_MON_Y.get_or_init(|| Regex::new(r"(?i)^(\d{1,2})\s+([a-z]+)\s+(\d{4})$").unwrap());
    let mond = MON_D_Y.get_or_init(|| Regex::new(r"(?i)^([a-z]+)\s+(\d{1,2})\s+(\d{4})$").unwrap());
    let bad = || {
        format!(
            "error: '{text}' is not a date I can read. Give it as 2027-02-03, or 3 February 2027."
        )
    };
    if let Some(c) = ymd.captures(s) {
        return valid_ymd(c[1].parse().unwrap_or(0), c[2].parse().unwrap_or(0), c[3].parse().unwrap_or(0)).ok_or_else(bad);
    }
    for re in [dmy, sdmy] {
        if let Some(c) = re.captures(s) {
            return valid_ymd(c[3].parse().unwrap_or(0), c[2].parse().unwrap_or(0), c[1].parse().unwrap_or(0)).ok_or_else(bad);
        }
    }
    if let Some(c) = symd.captures(s) {
        return valid_ymd(c[1].parse().unwrap_or(0), c[2].parse().unwrap_or(0), c[3].parse().unwrap_or(0)).ok_or_else(bad);
    }
    if let Some(c) = dmon.captures(s) {
        let mon = month_number(&c[2]).unwrap_or(0);
        return valid_ymd(c[3].parse().unwrap_or(0), mon, c[1].parse().unwrap_or(0)).ok_or_else(bad);
    }
    if let Some(c) = mond.captures(s) {
        let mon = month_number(&c[1]).unwrap_or(0);
        return valid_ymd(c[3].parse().unwrap_or(0), mon, c[2].parse().unwrap_or(0)).ok_or_else(bad);
    }
    Err(bad())
}

fn weekday_name_long(y: i64, m: u32, d: u32) -> &'static str {
    const NAMES: [&str; 7] = [
        "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
    ];
    NAMES[weekday_sun0(y, m, d) as usize % 7]
}

fn date_math_str(op: &str, date: &str, date2: &str, days: i64, today_days: i64) -> String {
    let op_l = op.trim().to_ascii_lowercase();
    match op_l.as_str() {
        "" | "weekday" | "day" => {
            if date.trim().is_empty() {
                return "error: which date? Give one as 2027-02-03.".to_string();
            }
            let (y, m, d) = match parse_world_date(date) {
                Ok(v) => v,
                Err(e) => return e,
            };
            let rel = days_from_civil(y, m, d) - today_days;
            let rel_s = match rel {
                0 => "today".to_string(),
                1 => "tomorrow".to_string(),
                -1 => "yesterday".to_string(),
                n if n > 0 => format!("in {n} days"),
                n => format!("{} days ago", -n),
            };
            format!("{} is a {} ({rel_s}).", format_ymd(y, m, d), weekday_name_long(y, m, d))
        }
        "between" | "diff" | "days_between" => {
            let (ay, am, ad) = match parse_world_date(date) {
                Ok(v) => v,
                Err(e) => return e,
            };
            let (by, bm, bd) = match parse_world_date(date2) {
                Ok(v) => v,
                Err(e) => return e,
            };
            let n = days_from_civil(by, bm, bd) - days_from_civil(ay, am, ad);
            if n == 0 {
                format!("{} and {} are the same day.", format_ymd(ay, am, ad), format_ymd(by, bm, bd))
            } else {
                let abs = n.abs();
                format!(
                    "{} to {} is {abs} day{}.",
                    format_ymd(ay, am, ad),
                    format_ymd(by, bm, bd),
                    if abs == 1 { "" } else { "s" }
                )
            }
        }
        "add" | "shift" | "plus" | "minus" => {
            let (y, m, d) = match parse_world_date(date) {
                Ok(v) => v,
                Err(e) => return e,
            };
            let shift = if op_l == "minus" && days > 0 { -days } else { days };
            let target = match days_from_civil(y, m, d).checked_add(shift) {
                Some(v) => v,
                None => return "error: that shift leaves the calendar.".to_string(),
            };
            let (oy, om, od) = civil_from_days(target);
            format!(
                "{} plus {shift} days is {}, a {}.",
                format_ymd(y, m, d),
                format_ymd(oy, om, od),
                weekday_name_long(oy, om, od)
            )
        }
        _ => format!(
            "error: I know three date operations: weekday, between and add. '{op_l}' is not one of them."
        ),
    }
}

pub struct DateMathTool {
    clock: Arc<dyn Clock>,
    tz: String,
}

impl DateMathTool {
    pub fn new(clock: Arc<dyn Clock>, tz: String) -> Self {
        Self { clock, tz }
    }
}

#[async_trait]
impl Tool for DateMathTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "date_math".to_string(),
            description: "Date arithmetic, never in your head: a date's weekday, days between two dates, or a date shifted by days. Use it for 'what day is the 3rd' or 'how many days until'.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {
                        "type": "string",
                        "enum": ["weekday", "day", "between", "diff", "days_between", "add", "shift", "plus", "minus"],
                        "description": "which calculation"
                    },
                    "date": {"type": "string", "description": "2027-02-03"},
                    "date2": {"type": "string", "description": "for between"},
                    "days": {"type": "integer", "description": "for add"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let op = str_arg(&args, "op");
        let date = str_arg(&args, "date");
        let date2 = str_arg(&args, "date2");
        let days = args.get("days").and_then(Value::as_i64).unwrap_or(0);
        let zone = tz::resolve_zone(&self.tz).unwrap_or_else(|_| tz::Zone::system_or_utc());
        let ldt = zone.local_datetime(self.clock.now_unix());
        let today_days = days_from_civil(ldt.year, ldt.month, ldt.day);
        let line = date_math_str(op, date, date2, days, today_days);
        if line.starts_with("error:") {
            Ok(ToolOutput::err(line))
        } else {
            Ok(ToolOutput::ok(line))
        }
    }
}

// ---------------- convert ----------------

pub struct ConvertTool {
    web: Arc<WebRuntime>,
}

impl ConvertTool {
    pub fn new(web: Arc<WebRuntime>) -> Self {
        Self { web }
    }
}

#[async_trait]
impl Tool for ConvertTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "convert".to_string(),
            description: "Convert between units or currencies: '12 km to miles', '30 C in F', '20 usd to inr'. Currency uses a published rate and says its date.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "value": {"type": "number"},
                    "from": {"type": "string", "description": "km, lb, C, usd ..."},
                    "to": {"type": "string", "description": "mi, kg, F, inr ..."}
                },
                "required": ["value", "from", "to"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let value = args
            .get("value")
            .and_then(Value::as_f64)
            .ok_or_else(|| ToolError::InvalidArgs("value must be a number".to_string()))?;
        if !value.is_finite() {
            return Err(ToolError::InvalidArgs("value must be finite".to_string()));
        }
        let frm = str_arg(&args, "from");
        let to = str_arg(&args, "to");
        let offline = world::convert(value, frm, to);
        if !offline.starts_with("error:") {
            return Ok(ToolOutput::ok(offline));
        }
        if world::is_currency(frm) && world::is_currency(to) {
            let base = frm.to_ascii_uppercase();
            let target = to.to_ascii_uppercase();
            if base == target {
                return Ok(ToolOutput::ok(world::convert_with_rate(value, &base, &target, 1.0, "")));
            }
            let url = format!("https://open.er-api.com/v6/latest/{}", percent_encode(&base));
            let opts = GetOptions {
                allowed: vec!["open.er-api.com".to_string()],
                timeout: Duration::from_secs(10),
                headers: vec![("User-Agent".to_string(), "stick-assistant/1.0".to_string())],
                max_hops: 3,
                max_bytes: Some(256 * 1024),
            };
            let resp = self
                .web
                .egress
                .guarded_get(&url, &opts)
                .await
                .map_err(|e| ToolError::Failed(format!("could not read exchange rates: {e}")))?;
            if resp.status >= 400 {
                return Ok(ToolOutput::err(format!(
                    "error: the exchange rate service returned HTTP {}. Nothing was converted.",
                    resp.status
                )));
            }
            let payload: Value = serde_json::from_slice(&resp.body)
                .map_err(|_| ToolError::Failed("the exchange rate service sent unreadable data".to_string()))?;
            let Some(rate) = payload
                .get("rates")
                .and_then(|r| r.get(&target))
                .and_then(Value::as_f64)
            else {
                return Ok(ToolOutput::err(format!(
                    "error: no published exchange rate found for {base} to {target}."
                )));
            };
            let as_of = payload
                .get("time_last_update_utc")
                .and_then(Value::as_str)
                .unwrap_or("");
            let short_date: String = as_of.split_whitespace().take(4).collect::<Vec<_>>().join(" ");
            return Ok(ToolOutput::ok(world::convert_with_rate(
                value,
                &base,
                &target,
                rate,
                &short_date,
            )));
        }
        Ok(ToolOutput::err(offline))
    }
}

// ---------------- weather ----------------

pub struct WeatherTool {
    web: Arc<WebRuntime>,
}

impl WeatherTool {
    pub fn new(web: Arc<WebRuntime>) -> Self {
        Self { web }
    }
}

#[async_trait]
impl Tool for WeatherTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "weather".to_string(),
            description: "The forecast for a place, now and up to 7 days: give a place name, or lat and lon. Use this instead of answering weather from memory.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "place": {"type": "string"},
                    "days": {"type": "integer", "description": "1 to 7, default 1"},
                    "lat": {"type": "number"},
                    "lon": {"type": "number"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let days = args.get("days").and_then(Value::as_u64).unwrap_or(1).clamp(1, 7) as usize;
        let place_in = str_arg(&args, "place");
        let lat_opt = args.get("lat").and_then(Value::as_f64);
        let lon_opt = args.get("lon").and_then(Value::as_f64);

        let (lat, lon, label) = match (lat_opt, lon_opt) {
            (Some(la), Some(lo)) if la.is_finite() && lo.is_finite() => {
                let lbl = if place_in.is_empty() {
                    format!("{la:.2}, {lo:.2}")
                } else {
                    place_in.to_string()
                };
                (la, lo, lbl)
            }
            _ => {
                if place_in.is_empty() {
                    return Err(ToolError::InvalidArgs(
                        "give a place name, or both lat and lon".to_string(),
                    ));
                }
                let geo_url = format!(
                    "https://geocoding-api.open-meteo.com/v1/search?name={}&count=1&language=en&format=json",
                    percent_encode(place_in)
                );
                let geo_opts = GetOptions {
                    allowed: vec!["geocoding-api.open-meteo.com".to_string()],
                    timeout: Duration::from_secs(10),
                    headers: vec![("User-Agent".to_string(), "stick-assistant/1.0".to_string())],
                    max_hops: 3,
                    max_bytes: Some(256 * 1024),
                };
                let resp = self
                    .web
                    .egress
                    .guarded_get(&geo_url, &geo_opts)
                    .await
                    .map_err(|e| ToolError::Failed(format!("could not look up '{place_in}': {e}")))?;
                if resp.status >= 400 {
                    return Ok(ToolOutput::err(format!(
                        "error: geocoding returned HTTP {} for '{place_in}'.",
                        resp.status
                    )));
                }
                let geo: Value = serde_json::from_slice(&resp.body)
                    .map_err(|_| ToolError::Failed("geocoding returned unreadable data".to_string()))?;
                let results = geo.get("results").and_then(Value::as_array).cloned().unwrap_or_default();
                let Some(top) = results.first() else {
                    return Ok(ToolOutput::err(format!(
                        "error: I could not find a place called '{place_in}'."
                    )));
                };
                let (Some(la), Some(lo)) = (
                    top.get("latitude").and_then(Value::as_f64),
                    top.get("longitude").and_then(Value::as_f64),
                ) else {
                    return Ok(ToolOutput::err(format!(
                        "error: '{place_in}' had no coordinates in the response."
                    )));
                };
                (la, lo, world::place_line(&results, place_in))
            }
        };

        let fc_url = format!(
            "https://api.open-meteo.com/v1/forecast?latitude={lat:.4}&longitude={lon:.4}&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max&forecast_days={days}&timezone=auto"
        );
        let fc_opts = GetOptions {
            allowed: vec!["api.open-meteo.com".to_string()],
            timeout: Duration::from_secs(10),
            headers: vec![("User-Agent".to_string(), "stick-assistant/1.0".to_string())],
            max_hops: 3,
            max_bytes: Some(256 * 1024),
        };
        let resp = self
            .web
            .egress
            .guarded_get(&fc_url, &fc_opts)
            .await
            .map_err(|e| ToolError::Failed(format!("could not fetch the weather: {e}")))?;
        if resp.status >= 400 {
            return Ok(ToolOutput::err(format!(
                "error: the weather service returned HTTP {}.",
                resp.status
            )));
        }
        let payload: Value = serde_json::from_slice(&resp.body)
            .map_err(|_| ToolError::Failed("the weather service sent unreadable data".to_string()))?;
        let line = world::weather_line(&label, &payload, days);
        if line.starts_with("error:") {
            Ok(ToolOutput::err(line))
        } else {
            Ok(ToolOutput::ok(wrap_untrusted("WEATHER FORECAST", &line)))
        }
    }
}

// ---------------- maps ----------------

pub struct MapsTool {
    web: Arc<WebRuntime>,
}

impl MapsTool {
    pub fn new(web: Arc<WebRuntime>) -> Self {
        Self { web }
    }

    async fn geocode(&self, query: &str) -> Result<(f64, f64, String), String> {
        let url = format!(
            "https://nominatim.openstreetmap.org/search?q={}&format=jsonv2&limit=1",
            percent_encode(query)
        );
        let opts = GetOptions {
            allowed: vec!["nominatim.openstreetmap.org".to_string()],
            timeout: Duration::from_secs(10),
            headers: vec![("User-Agent".to_string(), "stick-assistant/1.0".to_string())],
            max_hops: 3,
            max_bytes: Some(256 * 1024),
        };
        let resp = self
            .web
            .egress
            .guarded_get(&url, &opts)
            .await
            .map_err(|e| format!("could not look up '{query}': {e}"))?;
        if resp.status >= 400 {
            return Err(format!("map lookup returned HTTP {} for '{query}'", resp.status));
        }
        let val: Value = serde_json::from_slice(&resp.body)
            .map_err(|_| format!("map lookup returned unreadable data for '{query}'"))?;
        let Some(top) = val.as_array().and_then(|a| a.first()) else {
            return Err(format!("no place found matching '{query}'"));
        };
        let parse_coord = |k: &str| {
            top.get(k).and_then(|v| {
                v.as_f64()
                    .or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok()))
            })
        };
        let (Some(lat), Some(lon)) = (parse_coord("lat"), parse_coord("lon")) else {
            return Err(format!("'{query}' came back without coordinates"));
        };
        Ok((lat, lon, world::place_label(top, query)))
    }
}

#[async_trait]
impl Tool for MapsTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "maps".to_string(),
            description: "Where a place is, and how far two places are: 'where is Koregaon Park', 'how far is Pune from Mumbai'. Keyless; the road figure is driving distance and says so when it could not be read.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["geocode", "distance"]},
                    "place": {"type": "string"},
                    "from": {"type": "string"},
                    "to": {"type": "string"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw_op = str_arg(&args, "op").to_ascii_lowercase();
        let from = str_arg(&args, "from");
        let to = str_arg(&args, "to");
        let place = str_arg(&args, "place");
        let op = if !raw_op.is_empty() {
            raw_op
        } else if !from.is_empty() && !to.is_empty() {
            "distance".to_string()
        } else {
            "geocode".to_string()
        };
        match op.as_str() {
            "geocode" => {
                if place.is_empty() {
                    return Err(ToolError::InvalidArgs("place is required for geocode".to_string()));
                }
                let (_lat, _lon, label) = self.geocode(place).await.map_err(ToolError::Failed)?;
                Ok(ToolOutput::ok(wrap_untrusted("MAP RESULT", &label)))
            }
            "distance" => {
                if from.is_empty() || to.is_empty() {
                    return Err(ToolError::InvalidArgs("from and to are required for distance".to_string()));
                }
                let (la1, lo1, lbl1) = self.geocode(from).await.map_err(ToolError::Failed)?;
                let (la2, lo2, lbl2) = self.geocode(to).await.map_err(ToolError::Failed)?;
                let straight = world::haversine_km(la1, lo1, la2, lo2);
                let osrm_url = format!(
                    "https://router.project-osrm.org/route/v1/driving/{lo1:.6},{la1:.6};{lo2:.6},{la2:.6}?overview=false"
                );
                let opts = GetOptions {
                    allowed: vec!["router.project-osrm.org".to_string()],
                    timeout: Duration::from_secs(10),
                    headers: vec![("User-Agent".to_string(), "stick-assistant/1.0".to_string())],
                    max_hops: 2,
                    max_bytes: Some(256 * 1024),
                };
                let route_val = match self.web.egress.guarded_get(&osrm_url, &opts).await {
                    Ok(resp) if resp.status < 400 => serde_json::from_slice::<Value>(&resp.body)
                        .ok()
                        .and_then(|v| v.get("routes").and_then(Value::as_array).and_then(|a| a.first().cloned())),
                    _ => None,
                };
                let line = world::distance_line(&lbl1, &lbl2, straight, route_val.as_ref());
                Ok(ToolOutput::ok(wrap_untrusted("MAP RESULT", &line)))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "op must be geocode or distance, got '{other}'"
            ))),
        }
    }
}

// ---------------- day_view ----------------

fn format_offset_rfc3339(offset_secs: i32) -> String {
    if offset_secs == 0 {
        return "Z".to_string();
    }
    let sign = if offset_secs < 0 { '-' } else { '+' };
    let abs = offset_secs.unsigned_abs();
    format!("{sign}{:02}:{:02}", abs / 3600, (abs % 3600) / 60)
}

pub struct DayViewTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
    google: Option<GoogleAuth>,
}

impl DayViewTool {
    pub fn new(
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        tz: String,
        google: Option<GoogleAuth>,
    ) -> Self {
        Self { store, clock, tz, google }
    }
}

#[async_trait]
impl Tool for DayViewTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "day_view".to_string(),
            description: "What is on a day, from his calendar, reminders, jobs, commitments and todos, each labelled. For any what's-on, agenda or meetings question.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "day": {"type": "string", "description": "today, tomorrow, a weekday or YYYY-MM-DD"}
                },
                "required": ["day"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let day_arg = str_arg(&args, "day");
        let now = self.clock.now_unix();
        let Some((y, m, d)) = parse_local_day(day_arg, &self.tz, now) else {
            return Ok(ToolOutput::err(format!(
                "error: \"{day_arg}\" is not a day I can read. Give today, tomorrow, a weekday or a date as YYYY-MM-DD."
            )));
        };
        let zone = tz::resolve_zone(&self.tz).unwrap_or_else(|_| tz::Zone::system_or_utc());
        let now_ldt = zone.local_datetime(now);
        let today_ord = days_from_civil(now_ldt.year, now_ldt.month, now_ldt.day);
        let day_ord = days_from_civil(y, m, d);
        let t0 = zone.to_unix(y, m, d, 0, 0, 0);
        let (ny, nm, nd) = civil_from_days(day_ord + 1);
        let t1 = zone.to_unix(ny, nm, nd, 0, 0, 0);
        let off0 = format_offset_rfc3339(zone.offset_at(t0 as i64));
        let off1 = format_offset_rfc3339(zone.offset_at(t1 as i64));

        let name = if day_ord == today_ord {
            "today".to_string()
        } else if day_ord == today_ord + 1 {
            "tomorrow".to_string()
        } else {
            format!("{} {d}", weekday_name_long(y, m, d))
        };

        let mut blocks: Vec<String> = Vec::new();
        let mut unreadable: Vec<&str> = Vec::new();
        let mut read: Vec<&str> = Vec::new();
        let cal_connected = self.google.is_some();

        if let Some(ref auth) = self.google {
            let tmin = format!("{}{}", format!("{}T00:00:00", format_ymd(y, m, d)), off0);
            let tmax = format!("{}{}", format!("{}T00:00:00", format_ymd(ny, nm, nd)), off1);
            match gcal::calendar_list(auth, gcal::DEFAULT_BASE_URL, &tmin, &tmax, 25).await {
                Ok(text) => {
                    read.push("calendar");
                    if !text.starts_with("No calendar events") {
                        blocks.push(format!("Calendar:\n{}", wrap_untrusted("CALENDAR", &text)));
                    }
                }
                Err(_) => unreadable.push("your calendar"),
            }
        }

        match self.store.reminders_upcoming(200) {
            Ok(rems) => {
                read.push("reminders");
                let mut lines = Vec::new();
                for r in rems {
                    if r.due >= t0 && r.due < t1 {
                        let hm = tz::fmt_in(&self.tz, r.due, "%H:%M").unwrap_or_default();
                        lines.push(format!("- {hm}: {}", clip_str(&r.text, 80)));
                    }
                }
                if !lines.is_empty() {
                    blocks.push(format!("Reminders:\n{}", lines.join("\n")));
                }
            }
            Err(_) => unreadable.push("your reminders"),
        }

        match self.store.schedules_active() {
            Ok(jobs) => {
                read.push("scheduled jobs");
                let mut lines = Vec::new();
                for j in jobs {
                    let fires_at = if j.next_due >= t0 && j.next_due < t1 {
                        Some(j.next_due)
                    } else if let Some(ref expr) = j.cron {
                        cron_next(expr, t0 - 1.0, &self.tz)
                            .ok()
                            .filter(|&ts| ts >= t0 && ts < t1)
                    } else {
                        None
                    };
                    if let Some(ts) = fires_at {
                        let hm = tz::fmt_in(&self.tz, ts, "%H:%M").unwrap_or_default();
                        let cad = cadence_words(j.every_seconds, j.cron.as_deref());
                        lines.push(format!("- {hm}, {cad}: {}", clip_str(&j.text, 80)));
                    }
                }
                if !lines.is_empty() {
                    blocks.push(format!("Scheduled jobs:\n{}", lines.join("\n")));
                }
            }
            Err(_) => unreadable.push("your scheduled jobs"),
        }

        match self.store.commitments_list("open") {
            Ok(rows) => {
                read.push("commitments");
                let mut lines = Vec::new();
                for c in rows {
                    if let Some(due) = c.due {
                        if due >= t0 && due < t1 {
                            let hm = tz::fmt_in(&self.tz, due, "%H:%M").unwrap_or_default();
                            lines.push(format!("- {hm}: {}", clip_str(&c.text, 80)));
                        }
                    }
                }
                if !lines.is_empty() {
                    blocks.push(format!("Things you said you would do:\n{}", lines.join("\n")));
                }
            }
            Err(_) => unreadable.push("your commitments"),
        }

        match self.store.todos_open() {
            Ok(todos) => {
                read.push("todos");
                if !todos.is_empty() {
                    let more = todos.len().saturating_sub(8);
                    let mut lines: Vec<String> = todos
                        .iter()
                        .take(8)
                        .map(|t| format!("- {}", clip_str(&t.text, 80)))
                        .collect();
                    if more > 0 {
                        lines.push(format!("- and {more} more"));
                    }
                    blocks.push(format!("Open todos (no dates on these):\n{}", lines.join("\n")));
                }
            }
            Err(_) => unreadable.push("your todo list"),
        }

        let head = format!(
            "{} ({})",
            cap_first(&name),
            tz::fmt_in(&self.tz, t0, "%a %d %b %Y").unwrap_or_else(|_| format_ymd(y, m, d))
        );
        let mut out = vec![head];
        out.extend(blocks.iter().cloned());
        if blocks.is_empty() {
            let where_s: Vec<&str> = read.into_iter().filter(|r| *r != "todos").collect();
            let label = if where_s.is_empty() {
                "nothing".to_string()
            } else {
                where_s.join(", ")
            };
            out.push(format!("Nothing on {name} in what I read ({label})."));
        }
        if !cal_connected {
            out.push("No calendar is connected, so calendar events are not included.".to_string());
        }
        for u in unreadable {
            out.push(format!("I couldn't read {u} just now."));
        }
        Ok(ToolOutput::ok(out.join("\n\n")))
    }
}

fn cap_first(s: &str) -> String {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) => format!("{}{}", c.to_ascii_uppercase(), chars.as_str()),
        None => String::new(),
    }
}

// ---------------- schedule_task & manage_schedule ----------------

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PausedScheduleMeta {
    id: i64,
    text: String,
    every_seconds: Option<i64>,
    cron: Option<String>,
    next_due: f64,
    delete_after_run: bool,
}

fn load_paused(store: &dyn Store) -> Vec<PausedScheduleMeta> {
    store
        .kv_get(PAUSED_SCHEDULES_KV)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_paused(store: &dyn Store, rows: &[PausedScheduleMeta]) {
    if let Ok(json) = serde_json::to_string(rows) {
        let _ = store.kv_set(PAUSED_SCHEDULES_KV, &json);
    }
}

fn parse_schedule_when(when: &str, now: f64, tz_name: &str) -> Result<(Option<i64>, Option<String>, f64, bool), String> {
    let w = when.trim();
    if w.is_empty() {
        return Err("when is required".to_string());
    }
    if parse_cron_checked(w) {
        let nxt = cron_next(w, now, tz_name)?;
        return Ok((None, Some(w.to_string()), nxt, false));
    }
    match parse_when_simple(w, now, tz_name) {
        Some(ParsedWhen::Cron(expr)) => {
            let nxt = cron_next(&expr, now, tz_name)?;
            Ok((None, Some(expr), nxt, false))
        }
        Some(ParsedWhen::Every(secs)) => {
            if secs < 60 {
                return Err("repeat interval must be at least 60 seconds".to_string());
            }
            Ok((Some(secs as i64), None, now + secs as f64, false))
        }
        Some(ParsedWhen::Once(ts)) => Ok((None, None, ts, true)),
        None => Err(format!("could not read schedule time '{w}'")),
    }
}

pub struct ScheduleTaskTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl ScheduleTaskTool {
    pub(crate) fn new(
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        tz: String,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self { store, clock, tz, nonces, broker }
    }
}

#[async_trait]
impl Tool for ScheduleTaskTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "schedule_task".to_string(),
            description: "Schedule work: 'in 30 minutes', 'every 6 hours', 'daily 08:00'. The text is the task brief when it fires.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "when": {"type": "string"},
                    "text": {"type": "string"}
                },
                "required": ["when", "text"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let approved_clean = self.nonces.consume_if_valid("schedule_task", &args);
        let (_, clean_args) = ApprovalNonces::strip_nonce(&args);
        let when = str_arg(&clean_args, "when");
        let text = str_arg(&clean_args, "text");
        if text.is_empty() {
            return Err(ToolError::InvalidArgs("text is required".to_string()));
        }
        let now = self.clock.now_unix();
        let (every_secs, cron_expr, next_due, delete_after_run) =
            parse_schedule_when(when, now, &self.tz).map_err(ToolError::InvalidArgs)?;
        let active_n = self.store.schedules_active().map(|v| v.len()).unwrap_or(0);
        if active_n >= MAX_ACTIVE_SCHEDULES {
            return Ok(ToolOutput::err(format!(
                "refused: you already have {active_n} active scheduled jobs (limit {MAX_ACTIVE_SCHEDULES}). Pause or delete one first."
            )));
        }
        if is_worker_ctx(ctx) && approved_clean.is_none() {
            let cad = if delete_after_run {
                "once".to_string()
            } else {
                cadence_words(every_secs, cron_expr.as_deref())
            };
            let summary = format!("schedule \"{}\" ({cad})", clip_str(text, 80));
            return self
                .nonces
                .ask_card(
                    self.broker.as_deref(),
                    ctx,
                    "schedule_task",
                    clean_args,
                    summary,
                    String::new(),
                )
                .await;
        }
        let from_worker = approved_clean.is_some();
        self.store
            .schedule_add(
                every_secs,
                next_due,
                text,
                cron_expr.as_deref(),
                delete_after_run,
                if from_worker { "model" } else { "owner" },
                if from_worker { "model" } else { "owner" },
                false,
            )
            .map_err(|e| ToolError::Failed(e.to_string()))?;
        let cad = if delete_after_run {
            "once".to_string()
        } else {
            cadence_words(every_secs, cron_expr.as_deref())
        };
        let next_s = tz::fmt_in(&self.tz, next_due, "%a %Y-%m-%d %H:%M %Z")
            .unwrap_or_else(|_| tz::fmt_in("UTC", next_due, "%a %Y-%m-%d %H:%M UTC").unwrap_or_default());
        Ok(ToolOutput::ok(format!("Scheduled \"{text}\" ({cad}); next run {next_s}.")))
    }
}

/// "7pm", "18:00": a time he names one by.
fn named_clock(word: &str) -> Option<(u32, u32)> {
    let w = word.trim_matches(|c: char| !c.is_ascii_alphanumeric());
    (w.ends_with("am") || w.ends_with("pm") || w.contains(':'))
        .then(|| stick_core::dates::parse_clock_hm(w))
        .flatten()
}

/// Whether the words name a time of day, not only a day.
pub(crate) fn says_a_time(when: &str) -> bool {
    let low = when.to_lowercase();
    low.starts_with("in ")
        || low.split_whitespace().any(|w| {
            named_clock(w).is_some()
                || matches!(w, "at" | "am" | "pm" | "noon" | "midday" | "midnight" | "morning" | "afternoon" | "evening" | "night" | "tonight")
        })
}

fn sched_matches(text: &str, next_due: f64, tz_name: &str, query: &str) -> bool {
    let mut q_low = query.to_ascii_lowercase();
    let mut times = Vec::new();
    q_low = q_low
        .split_whitespace()
        .filter(|w| match named_clock(w) {
            Some(hm) => {
                times.push(hm);
                false
            }
            None => true,
        })
        .collect::<Vec<_>>()
        .join(" ");
    if !times.is_empty() {
        let at = tz::fmt_in(tz_name, next_due, "%H:%M").unwrap_or_default();
        if !times.iter().all(|(h, m)| at == format!("{h:02}:{m:02}")) {
            return false;
        }
    }
    let stop: HashSet<&str> = [
        "the", "one", "job", "schedule", "scheduled", "task", "check", "my",
        "for", "and", "pause", "stop", "resume", "delete", "remove", "cancel",
        "move", "change", "done", "reminder", "reminders", "alarm", "nudge", "ping",
    ]
    .into_iter()
    .collect();
    let words: Vec<String> = q_low
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|w| w.len() >= 2 && !stop.contains(w))
        .map(ToString::to_string)
        .collect();
    if words.is_empty() {
        return !times.is_empty();
    }
    let hay = text.to_ascii_lowercase();
    let hour = tz::hour_in(tz_name, next_due).unwrap_or(12);
    words.iter().all(|w| {
        if w == "morning" {
            (5..12).contains(&hour) || hay.contains("morning")
        } else if w == "afternoon" {
            (12..17).contains(&hour) || hay.contains("afternoon")
        } else if w == "evening" {
            (17..21).contains(&hour) || hay.contains("evening")
        } else if w == "night" {
            !(5..21).contains(&hour) || hay.contains("night")
        } else {
            hay.contains(w.as_str())
        }
    })
}

pub struct ManageScheduleTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl ManageScheduleTool {
    pub(crate) fn new(
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        tz: String,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self { store, clock, tz, nonces, broker }
    }
}

/// Work he wants come back to until he says stop (VISION V63).
fn keep_going(store: &dyn Store, action: &str, query: &str, now: f64) -> ToolOutput {
    let active: Vec<_> = store
        .goals_list(50)
        .unwrap_or_default()
        .into_iter()
        .filter(|g| g.status == "active")
        .collect();
    if action == "goals" {
        if active.is_empty() {
            return ToolOutput::ok("Nothing is being kept at.");
        }
        let lines: Vec<String> = active.iter().map(|g| format!("- {}", g.text)).collect();
        return ToolOutput::ok(lines.join("\n"));
    }
    if action == "keep_going" {
        let added = crate::goals::add_goal(
            store,
            query,
            None,
            None,
            false,
            crate::goals::DEFAULT_STEPS as usize,
            crate::goals::DEFAULT_MINUTES as u64,
            true,
            now,
        );
        return match added {
            Ok(_) => ToolOutput::ok(format!(
                "Noted. I will keep coming back to this until it is done or he says to stop: {query}"
            )),
            Err(e) => ToolOutput::err(format!("error: {e}")),
        };
    }
    let wanted = query.to_lowercase();
    let hits: Vec<_> = active
        .iter()
        .filter(|g| {
            wanted
                .split_whitespace()
                .filter(|w| w.len() > 3)
                .any(|w| g.text.to_lowercase().contains(w))
                || active.len() == 1
        })
        .collect();
    match hits.as_slice() {
        [g] => {
            let _ = store.goal_update(g.id, "stopped", g.steps_left, g.secs_left, None, None, g.note.as_deref(), now);
            ToolOutput::ok(format!("Stopped keeping at: {}", g.text))
        }
        [] => ToolOutput::err("error: nothing like that is being kept at"),
        many => ToolOutput::ok(format!(
            "Ask him which one: {}",
            many.iter().map(|g| g.text.as_str()).collect::<Vec<_>>().join("; ")
        )),
    }
}

#[async_trait]
impl Tool for ManageScheduleTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "manage_schedule".to_string(),
            description: "A reminder or scheduled job already set: cancel it (action delete), move it to a new time, or change how often it repeats. Name it in his words in 'query', never an id; give the new time in 'when' for move ('7am', 'tomorrow 9am') and the new repeat in 'when' for change ('every 3 hours', 'every day at 8am'). Changing the repeat keeps the job, its history and its paused state - it is not a second schedule_task and not a resume. An ambiguous name comes back to ask about; nothing changes then. When he asks you to keep working at something until he says stop: action keep_going with the work in query; goals lists those, stop_goal ends one.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "pause", "resume", "delete", "done", "move", "change", "keep_going", "goals", "stop_goal"]
                    },
                    "query": {"type": "string"},
                    "when": {"type": "string"}
                },
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "refused: only the owner's chat can manage scheduled jobs; a background task cannot pause, resume, move or delete them.",
            ));
        }
        let approved_clean = self.nonces.consume_if_valid("manage_schedule", &args);
        let (_, clean_args) = ApprovalNonces::strip_nonce(&args);
        let action = str_arg(&clean_args, "action").to_ascii_lowercase();
        let query = str_arg(&clean_args, "query");
        let when = str_arg(&clean_args, "when");
        let now = self.clock.now_unix();

        if matches!(action.as_str(), "keep_going" | "goals" | "stop_goal") {
            return Ok(keep_going(self.store.as_ref(), &action, query, now));
        }

        if action == "list" {
            let active = self.store.schedules_active().map_err(|e| ToolError::Failed(e.to_string()))?;
            let paused = load_paused(self.store.as_ref());
            let reminders = self.store.reminders_upcoming(20).map_err(|e| ToolError::Failed(e.to_string()))?;
            if active.is_empty() && paused.is_empty() && reminders.is_empty() {
                return Ok(ToolOutput::ok("No scheduled jobs."));
            }
            let mut lines = Vec::new();
            for s in active {
                let cad = cadence_words(s.every_seconds, s.cron.as_deref());
                let next_s = tz::fmt_in(&self.tz, s.next_due, "%a %H:%M").unwrap_or_default();
                lines.push(format!("- \"{}\" ({cad}, next {next_s}) [active]", s.text));
            }
            for p in paused {
                let cad = cadence_words(p.every_seconds, p.cron.as_deref());
                lines.push(format!("- \"{}\" ({cad}) [paused]", p.text));
            }
            for r in reminders {
                let due_s = tz::fmt_in(&self.tz, r.due, "%a %H:%M").unwrap_or_default();
                lines.push(format!("- \"{}\" (one reminder, {due_s})", r.text));
            }
            return Ok(ToolOutput::ok(lines.join("\n")));
        }

        if query.is_empty() {
            return Err(ToolError::InvalidArgs("query is required".to_string()));
        }

        if action == "resume" {
            let mut paused = load_paused(self.store.as_ref());
            let hits: Vec<PausedScheduleMeta> = paused
                .iter()
                .filter(|p| sched_matches(&p.text, p.next_due, &self.tz, query))
                .cloned()
                .collect();
            if hits.is_empty() {
                return Ok(ToolOutput::err(format!(
                    "no paused scheduled job matched '{query}'."
                )));
            }
            if hits.len() > 1 {
                let names: Vec<String> = hits.iter().map(|h| format!("\"{}\"", h.text)).collect();
                return Ok(ToolOutput::err(format!(
                    "more than one paused job matched '{query}': {}. Say which one; nothing changed.",
                    names.join(", ")
                )));
            }
            let target = &hits[0];
            if target.delete_after_run && target.next_due < now {
                return Ok(ToolOutput::err(format!(
                    "refused: \"{}\" was a one-time job whose time has already passed. Schedule a new one instead.",
                    target.text
                )));
            }
            let active_n = self.store.schedules_active().map(|v| v.len()).unwrap_or(0);
            if active_n >= MAX_ACTIVE_SCHEDULES {
                return Ok(ToolOutput::err(format!(
                    "refused: already at the limit of {MAX_ACTIVE_SCHEDULES} active jobs. Pause or delete one first."
                )));
            }
            if approved_clean.is_none() {
                return self
                    .nonces
                    .ask_card(
                        self.broker.as_deref(),
                        ctx,
                        "manage_schedule",
                        clean_args,
                        format!("resume scheduled job \"{}\"", clip_str(&target.text, 80)),
                        String::new(),
                    )
                    .await;
            }
            let ok = self
                .store
                .schedule_set_active(target.id, true)
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            if !ok {
                return Ok(ToolOutput::err(format!(
                    "could not resume \"{}\" (it may have been deleted).",
                    target.text
                )));
            }
            paused.retain(|p| p.id != target.id);
            save_paused(self.store.as_ref(), &paused);
            return Ok(ToolOutput::ok(format!("Resumed \"{}\".", target.text)));
        }

        let active = self.store.schedules_active().map_err(|e| ToolError::Failed(e.to_string()))?;
        let hits: Vec<_> = active
            .iter()
            .filter(|s| sched_matches(&s.text, s.next_due, &self.tz, query))
            .collect();

        // One-off reminders live in their own table; to him they are the same
        // thing, so the same words reach them.
        let reminders = self.store.reminders_upcoming(50).map_err(|e| ToolError::Failed(e.to_string()))?;
        let rem_hits: Vec<_> = reminders
            .iter()
            .filter(|r| sched_matches(&r.text, r.due, &self.tz, query))
            .collect();
        let at = |ts: f64| tz::fmt_in(&self.tz, ts, "%a %H:%M").unwrap_or_default();
        if action != "change" && !rem_hits.is_empty() && hits.len() + rem_hits.len() > 1 {
            let names: Vec<String> = hits
                .iter()
                .map(|s| format!("\"{}\" ({})", s.text, at(s.next_due)))
                .chain(rem_hits.iter().map(|r| format!("\"{}\" ({})", r.text, at(r.due))))
                .collect();
            return Ok(ToolOutput::err(format!(
                "more than one matched '{query}': {}. Ask him which, then name it with its time in 'query'; nothing changed.",
                names.join(", ")
            )));
        }
        if let (true, [r]) = (hits.is_empty(), rem_hits.as_slice()) {
            match action.as_str() {
                "delete" | "done" => {
                    if approved_clean.is_none() {
                        let summary = format!("cancel the reminder \"{}\" ({})", clip_str(&r.text, 80), at(r.due));
                        return self
                            .nonces
                            .ask_card(self.broker.as_deref(), ctx, "manage_schedule", clean_args, summary, String::new())
                            .await;
                    }
                    let gone = self.store.reminder_delete(r.id).map_err(|e| ToolError::Failed(e.to_string()))?;
                    return Ok(if gone {
                        ToolOutput::ok(format!("Cancelled the reminder \"{}\" ({}).", r.text, at(r.due)))
                    } else {
                        ToolOutput::err("could not cancel that reminder.")
                    });
                }
                "move" => {
                    // A bare clock time keeps the day it was set for.
                    let bare = when.trim().trim_start_matches("at ").trim();
                    let new_ts = match stick_core::dates::parse_clock_hm(bare) {
                        Some((h, m)) if named_clock(bare).is_some() || bare.ends_with('m') => {
                            stick_core::tz::resolve_zone(&self.tz).ok().map(|z| {
                                let d = z.local_datetime(r.due);
                                z.to_unix(d.year, d.month, d.day, h, m, 0)
                            })
                        }
                        _ => {
                            // "move it to friday" keeps the time it had
                            let kept = (!says_a_time(when))
                                .then(|| stick_core::tz::resolve_zone(&self.tz).ok())
                                .flatten()
                                .and_then(|z| {
                                    let d = z.local_datetime(r.due);
                                    let with = format!("{when} at {}:{:02}", d.hour, d.minute);
                                    parse_when_simple(&with, now, &self.tz)
                                });
                            match kept.or_else(|| parse_when_simple(when, now, &self.tz)) {
                                Some(ParsedWhen::Once(ts)) => Some(ts),
                                _ => None,
                            }
                        }
                    };
                    let Some(new_ts) = new_ts.filter(|ts| *ts > now) else {
                        return Ok(ToolOutput::err(format!(
                            "error: '{when}' is not a single time still ahead. Say it like 'tomorrow 9am' or '7pm'."
                        )));
                    };
                    let moved = self.store.reminder_move(r.id, new_ts).map_err(|e| ToolError::Failed(e.to_string()))?;
                    return Ok(if moved {
                        ToolOutput::ok(format!("Moved the reminder \"{}\" to {}.", r.text, at(new_ts)))
                    } else {
                        ToolOutput::err("could not move that reminder.")
                    });
                }
                _ => {
                    return Ok(ToolOutput::err(format!(
                        "\"{}\" is a one-off reminder: it can be moved or cancelled, not {action}d. Nothing changed.",
                        r.text
                    )));
                }
            }
        }

        if action == "change" {
            let paused = load_paused(self.store.as_ref());
            let mut named: Vec<(i64, String)> = hits.iter().map(|s| (s.id, s.text.clone())).collect();
            named.extend(
                paused
                    .iter()
                    .filter(|p| sched_matches(&p.text, p.next_due, &self.tz, query))
                    .map(|p| (p.id, p.text.clone())),
            );
            let [(id, text)] = named.as_slice() else {
                return Ok(ToolOutput::err(format!(
                    "{} scheduled jobs matched '{query}'; nothing changed.",
                    named.len()
                )));
            };
            let (every, cron, next_due, once) =
                parse_schedule_when(when, now, &self.tz).map_err(ToolError::InvalidArgs)?;
            if once {
                return Ok(ToolOutput::err("error: change takes a repeat like 'every day at 8am'; use move for a single time."));
            }
            let changed = self
                .store
                .schedule_set_cadence(*id, every, cron.as_deref(), next_due)
                .map_err(|e| ToolError::Failed(e.to_string()))?;
            if !changed {
                return Ok(ToolOutput::err("could not change that job."));
            }
            let mut paused = paused;
            for p in paused.iter_mut().filter(|p| p.id == *id) {
                (p.every_seconds, p.cron, p.next_due) = (every, cron.clone(), next_due);
            }
            save_paused(self.store.as_ref(), &paused);
            return Ok(ToolOutput::ok(format!(
                "\"{text}\" now runs {}; next {}.",
                cadence_words(every, cron.as_deref()),
                at(next_due)
            )));
        }

        if hits.is_empty() {
            // Allow deleting a paused job recorded in KV.
            if action == "delete" {
                let mut paused = load_paused(self.store.as_ref());
                let p_hits: Vec<_> = paused
                    .iter()
                    .filter(|p| sched_matches(&p.text, p.next_due, &self.tz, query))
                    .cloned()
                    .collect();
                if p_hits.len() == 1 {
                    let target = &p_hits[0];
                    if approved_clean.is_none() {
                        return self
                            .nonces
                            .ask_card(
                                self.broker.as_deref(),
                                ctx,
                                "manage_schedule",
                                clean_args,
                                format!("delete paused scheduled job \"{}\"", clip_str(&target.text, 80)),
                                String::new(),
                            )
                            .await;
                    }
                    let ok = self
                        .store
                        .schedule_delete(target.id)
                        .map_err(|e| ToolError::Failed(e.to_string()))?;
                    paused.retain(|p| p.id != target.id);
                    save_paused(self.store.as_ref(), &paused);
                    return if ok {
                        Ok(ToolOutput::ok(format!("Deleted \"{}\".", target.text)))
                    } else {
                        Ok(ToolOutput::err(format!("could not delete \"{}\".", target.text)))
                    };
                }
            }
            return Ok(ToolOutput::err(format!(
                "no active scheduled job matched '{query}'."
            )));
        }
        if hits.len() > 1 {
            let names: Vec<String> = hits.iter().map(|h| format!("\"{}\"", h.text)).collect();
            return Ok(ToolOutput::err(format!(
                "more than one scheduled job matched '{query}': {}. Say which one; nothing changed.",
                names.join(", ")
            )));
        }
        let target = hits[0];

        match action.as_str() {
            "pause" => {
                let ok = self
                    .store
                    .schedule_set_active(target.id, false)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                if !ok {
                    return Ok(ToolOutput::err("could not pause that job."));
                }
                let mut paused = load_paused(self.store.as_ref());
                paused.retain(|p| p.id != target.id);
                paused.push(PausedScheduleMeta {
                    id: target.id,
                    text: target.text.clone(),
                    every_seconds: target.every_seconds,
                    cron: target.cron.clone(),
                    next_due: target.next_due,
                    delete_after_run: target.delete_after_run,
                });
                save_paused(self.store.as_ref(), &paused);
                Ok(ToolOutput::ok(format!("Paused \"{}\".", target.text)))
            }
            "delete" => {
                if approved_clean.is_none() {
                    return self
                        .nonces
                        .ask_card(
                            self.broker.as_deref(),
                            ctx,
                            "manage_schedule",
                            clean_args,
                            format!("delete scheduled job \"{}\"", clip_str(&target.text, 80)),
                            String::new(),
                        )
                        .await;
                }
                let ok = self
                    .store
                    .schedule_delete(target.id)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                if ok {
                    Ok(ToolOutput::ok(format!("Deleted \"{}\".", target.text)))
                } else {
                    Ok(ToolOutput::err("could not delete that job."))
                }
            }
            "done" => {
                if approved_clean.is_none() {
                    return self
                        .nonces
                        .ask_card(
                            self.broker.as_deref(),
                            ctx,
                            "manage_schedule",
                            clean_args,
                            format!("mark scheduled job \"{}\" as done", clip_str(&target.text, 80)),
                            String::new(),
                        )
                        .await;
                }
                self.store
                    .schedule_deactivate(target.id, "done", now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!("Marked \"{}\" as done.", target.text)))
            }
            "move" => {
                if when.is_empty() {
                    return Err(ToolError::InvalidArgs("when is required for move".to_string()));
                }
                let new_ts = match parse_when_simple(when, now, &self.tz) {
                    Some(ParsedWhen::Once(ts)) => ts,
                    Some(_) => {
                        return Ok(ToolOutput::err(
                            "error: move takes a single time like 'tomorrow 9am' or '7am'; use change to alter a repeat cadence.",
                        ));
                    }
                    None => {
                        return Ok(ToolOutput::err(format!(
                            "error: could not read '{when}' as a time."
                        )));
                    }
                };
                self.store
                    .schedule_advance(
                        target.id,
                        new_ts,
                        target.last_run_at.unwrap_or(0.0),
                        target.last_status.as_deref().unwrap_or(""),
                        target.fired_pending,
                    )
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let next_s = tz::fmt_in(&self.tz, new_ts, "%a %Y-%m-%d %H:%M %Z")
                    .unwrap_or_else(|_| tz::fmt_in("UTC", new_ts, "%a %Y-%m-%d %H:%M UTC").unwrap_or_default());
                Ok(ToolOutput::ok(format!(
                    "Moved \"{}\" to {next_s}.",
                    target.text
                )))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "unknown action '{other}' (expected list, pause, resume, delete, done, move or change)"
            ))),
        }
    }
}

// ---------------- set_setting ----------------

/// The card undoing the last change needs, if it turns something back on.
fn undo_card(cfg: &Config, store: &dyn Store) -> Option<String> {
    let last: Value = serde_json::from_str(&store.kv_get("last_setting_change").ok()??).ok()?;
    let key = last.get("key")?.as_str()?;
    let old = last.get("old")?;
    settings::card_for(key, &settings::current(cfg, store, key), old)
}

pub struct SetSettingTool {
    store: Arc<dyn Store>,
    cfg_access: Arc<dyn ConfigAccess>,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl SetSettingTool {
    pub(crate) fn new(
        store: Arc<dyn Store>,
        cfg_access: Arc<dyn ConfigAccess>,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self { store, cfg_access, nonces, broker }
    }
}

#[async_trait]
impl Tool for SetSettingTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "set_setting".to_string(),
            description: "Change a setting in one sentence: quiet_hours, voice, brief, model, cap, shell, browser, whatsapp, whatsapp_numbers, allowlist (Telegram ids), unprompted (how many messages you may start in a day, 0 for no ceiling). undo reverts the last one. brief takes on, off, or a time like 07:30.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["set", "undo", "list"]},
                    "key": {"type": "string"},
                    "value": {"type": "string"}
                },
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "refused: only the owner's chat can change settings.",
            ));
        }
        let approved_clean = self.nonces.consume_if_valid("set_setting", &args);
        let (_, clean_args) = ApprovalNonces::strip_nonce(&args);
        let action = str_arg(&clean_args, "action").to_ascii_lowercase();
        let Some(mut cfg) = self.cfg_access.get_config() else {
            return Ok(ToolOutput::err(
                "error: no configuration is loaded on this instance, so settings cannot be changed.",
            ));
        };
        match action.as_str() {
            "list" => Ok(ToolOutput::ok(settings::describe(&cfg, self.store.as_ref()))),
            "undo" => {
                // Putting access back is granting it, so it asks like granting.
                if approved_clean.is_none() {
                    if let Some(card_text) = undo_card(&cfg, self.store.as_ref()) {
                        return self
                            .nonces
                            .ask_card(
                                self.broker.as_deref(),
                                ctx,
                                "set_setting",
                                clean_args,
                                card_text,
                                String::new(),
                            )
                            .await;
                    }
                }
                let res = settings::undo(&mut cfg, self.store.as_ref()).map_err(ToolError::Failed)?;
                self.cfg_access.set_config(cfg);
                Ok(ToolOutput::ok(
                    res.get("line").and_then(Value::as_str).unwrap_or("Undone.").to_string(),
                ))
            }
            "set" => {
                let key = str_arg(&clean_args, "key");
                let raw_val = str_arg(&clean_args, "value");
                if key.is_empty() || settings::find_spec(key).is_none() {
                    let names: Vec<&str> = settings::SPECS.iter().map(|s| s.key).collect();
                    return Ok(ToolOutput::err(format!(
                        "error: unknown setting '{key}'; I can change: {}.",
                        names.join(", ")
                    )));
                }
                let before = settings::current(&cfg, self.store.as_ref(), key);
                let parsed = settings::parse(&cfg, key, raw_val).map_err(ToolError::InvalidArgs)?;
                if approved_clean.is_none() {
                    if let Some(card_text) = settings::card_for(key, &before, &parsed) {
                        return self
                            .nonces
                            .ask_card(
                                self.broker.as_deref(),
                                ctx,
                                "set_setting",
                                clean_args,
                                card_text,
                                String::new(),
                            )
                            .await;
                    }
                }
                let res = settings::apply(&mut cfg, self.store.as_ref(), key, raw_val)
                    .map_err(ToolError::Failed)?;
                self.cfg_access.set_config(cfg);
                Ok(ToolOutput::ok(
                    res.get("line").and_then(Value::as_str).unwrap_or("Updated.").to_string(),
                ))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "action must be set, undo or list, got '{other}'"
            ))),
        }
    }
}

// ---------------- agent_settings ----------------

pub struct AgentSettingsTool {
    store: Arc<dyn Store>,
    cfg_access: Arc<dyn ConfigAccess>,
}

impl AgentSettingsTool {
    pub(crate) fn new(store: Arc<dyn Store>, cfg_access: Arc<dyn ConfigAccess>) -> Self {
        Self { store, cfg_access }
    }
}

#[async_trait]
impl Tool for AgentSettingsTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "agent_settings".to_string(),
            description: "Show or change the agent's own settings: model (a provider name, or empty for automatic), reasoning_level, fast (true/false), quiet_start and quiet_end (hours 0-23; give both the same hour to turn quiet hours off). action get lists them; set changes only the fields given.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["get", "set"]},
                    "model": {"type": "string"},
                    "reasoning_level": {"type": "string"},
                    "fast": {"type": "boolean"},
                    "quiet_start": {"type": "integer"},
                    "quiet_end": {"type": "integer"}
                },
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "refused: only the owner's chat can change agent settings.",
            ));
        }
        let action = str_arg(&args, "action").to_ascii_lowercase();
        let mut chat_obj = self
            .store
            .kv_get("chat_settings")
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();
        let cfg_opt = self.cfg_access.get_config();
        let providers: Vec<String> = cfg_opt
            .as_ref()
            .map(|c| c.providers.iter().map(|p| p.name.clone()).collect())
            .unwrap_or_default();
        let (mut qs, mut qe) = cfg_opt
            .as_ref()
            .map(|c| (c.quiet_start, c.quiet_end))
            .unwrap_or((23, 7));
        if let Some(qh) = self
            .store
            .kv_get("quiet_hours")
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .and_then(|v| v.as_array().cloned())
        {
            if qh.len() == 2 {
                qs = qh[0].as_u64().unwrap_or(qs as u64) as u8;
                qe = qh[1].as_u64().unwrap_or(qe as u64) as u8;
            }
        }

        match action.as_str() {
            "get" => {
                let model = chat_obj.get("model").and_then(Value::as_str).unwrap_or("auto");
                let reasoning = chat_obj.get("reasoning_level").and_then(Value::as_str).unwrap_or("default");
                let fast = chat_obj.get("fast").and_then(Value::as_bool).unwrap_or(false);
                let provs = if providers.is_empty() {
                    "(none configured)".to_string()
                } else {
                    providers.join(", ")
                };
                Ok(ToolOutput::ok(format!(
                    "model: {model}\nreasoning_level: {reasoning}\nfast: {fast}\nquiet_hours: {qs:02}:00 to {qe:02}:00\nproviders: {provs}"
                )))
            }
            "set" => {
                let mut changed: Vec<String> = Vec::new();
                if let Some(m_val) = args.get("model") {
                    let m = m_val.as_str().unwrap_or("").trim();
                    if !m.is_empty() && !providers.is_empty() && !providers.iter().any(|p| p == m) {
                        return Ok(ToolOutput::err(format!(
                            "error: '{m}' is not a configured provider entry; available: {}.",
                            providers.join(", ")
                        )));
                    }
                    if m.is_empty() {
                        chat_obj.remove("model");
                        changed.push("model=auto".to_string());
                    } else {
                        chat_obj.insert("model".to_string(), json!(m));
                        changed.push(format!("model={m}"));
                    }
                }
                if let Some(r_val) = args.get("reasoning_level") {
                    let r = r_val.as_str().unwrap_or("").trim();
                    if r.is_empty() {
                        chat_obj.remove("reasoning_level");
                        changed.push("reasoning_level=default".to_string());
                    } else {
                        chat_obj.insert("reasoning_level".to_string(), json!(r));
                        changed.push(format!("reasoning_level={r}"));
                    }
                }
                if let Some(f_val) = args.get("fast").and_then(Value::as_bool) {
                    chat_obj.insert("fast".to_string(), json!(f_val));
                    changed.push(format!("fast={f_val}"));
                }
                let qs_in = args.get("quiet_start").and_then(Value::as_i64);
                let qe_in = args.get("quiet_end").and_then(Value::as_i64);
                if qs_in.is_some() || qe_in.is_some() {
                    let nqs = qs_in.unwrap_or(qs as i64);
                    let nqe = qe_in.unwrap_or(qe as i64);
                    if !(0..=23).contains(&nqs) || !(0..=23).contains(&nqe) {
                        return Err(ToolError::InvalidArgs(
                            "quiet_start and quiet_end must be whole hours 0-23".to_string(),
                        ));
                    }
                    if let Some(mut cfg) = cfg_opt {
                        if cfg.loaded_from.is_some() {
                            if let Err(e) = settings::apply(
                                &mut cfg,
                                self.store.as_ref(),
                                "quiet_hours",
                                &format!("{nqs}-{nqe}"),
                            ) {
                                return Ok(ToolOutput::err(format!("error: {e}")));
                            }
                        } else {
                            cfg.quiet_start = nqs as u8;
                            cfg.quiet_end = nqe as u8;
                            let _ = self.store.kv_set("quiet_hours", &json!([nqs, nqe]).to_string());
                        }
                        self.cfg_access.set_config(cfg);
                    } else {
                        let _ = self.store.kv_set("quiet_hours", &json!([nqs, nqe]).to_string());
                    }
                    changed.push(format!("quiet_hours={nqs:02}:00-{nqe:02}:00"));
                }
                if changed.is_empty() {
                    return Ok(ToolOutput::ok("No fields supplied; nothing changed."));
                }
                self.store
                    .kv_set("chat_settings", &Value::Object(chat_obj).to_string())
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!("Updated: {}.", changed.join(", "))))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "action must be get or set, got '{other}'"
            ))),
        }
    }
}

// ---------------- goal ----------------

pub struct GoalTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl GoalTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for GoalTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "goal".to_string(),
            description: "A standing goal to keep working on by yourself between his messages. action 'add' takes it in 'text'; 'stop' takes words from it in 'query'. his_things kind 'goal' lists them.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "stop"]},
                    "text": {"type": "string"},
                    "query": {"type": "string"}
                },
                "required": ["action"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "error: a goal is his to set or stop, from the chat. Say in your result that he may want one.",
            ));
        }
        if ctx.chat_id < 0 {
            return Ok(ToolOutput::err(
                "refused: standing goals are private to the owner's own chat.",
            ));
        }
        let action = str_arg(&args, "action").to_ascii_lowercase();
        let now = self.clock.now_unix();
        match action.as_str() {
            "add" => {
                let text = str_arg(&args, "text");
                match crate::goals::add_goal(
                    self.store.as_ref(),
                    text,
                    None,
                    None,
                    false,
                    crate::goals::DEFAULT_STEPS as usize,
                    crate::goals::DEFAULT_MINUTES as u64,
                    true,
                    now,
                ) {
                    Ok(v) => {
                        let shown = v
                            .get("goal")
                            .and_then(|g| g.get("text"))
                            .and_then(Value::as_str)
                            .unwrap_or(text);
                        let mut line = format!(
                            "Goal noted: {shown}. I'll keep coming back to it until you tell me to stop."
                        );
                        if let Some(warn) = v
                            .get("goal")
                            .and_then(|g| g.get("warning"))
                            .and_then(Value::as_str)
                        {
                            if !warn.is_empty() {
                                line.push(' ');
                                line.push_str(&cap_first(warn));
                                line.push('.');
                            }
                        }
                        Ok(ToolOutput::ok(line))
                    }
                    Err(e) => Ok(ToolOutput::err(format!("error: I can't set that as a goal: {e}."))),
                }
            }
            "stop" => {
                let live: Vec<_> = self
                    .store
                    .goals_list(50)
                    .unwrap_or_default()
                    .into_iter()
                    .filter(|g| g.status == "active")
                    .collect();
                if live.is_empty() {
                    return Ok(ToolOutput::ok("You have no active goal, so there is nothing to stop."));
                }
                let said = {
                    let q = str_arg(&args, "query");
                    if !q.is_empty() { q } else { str_arg(&args, "text") }
                };
                let stop: &[&str] = &[
                    "goal", "goals", "the", "my", "a", "that", "this", "one", "stop", "drop",
                    "about", "to", "on", "of",
                ];
                let words: Vec<String> = said
                    .to_ascii_lowercase()
                    .split(|c: char| !c.is_ascii_alphanumeric())
                    .filter(|w| !w.is_empty() && !stop.contains(w))
                    .map(ToString::to_string)
                    .collect();
                let hits: Vec<_> = live
                    .iter()
                    .filter(|g| {
                        let gl = g.text.to_ascii_lowercase();
                        words.iter().all(|w| gl.contains(w.as_str()))
                    })
                    .collect();
                if hits.len() != 1 {
                    let names: Vec<String> = if hits.is_empty() {
                        live.iter().take(6).map(|g| clip_str(&g.text, 60)).collect()
                    } else {
                        hits.iter().take(6).map(|g| clip_str(&g.text, 60)).collect()
                    };
                    return Ok(ToolOutput::ok(format!(
                        "Which one do you mean? Active goals: {}. Nothing was stopped.",
                        names.join("; ")
                    )));
                }
                let target = hits[0];
                let _ = self.store.goal_update(
                    target.id,
                    "stopped",
                    target.steps_left,
                    target.secs_left,
                    None,
                    None,
                    target.note.as_deref(),
                    now,
                );
                Ok(ToolOutput::ok(format!("Stopped the goal: {}.", target.text)))
            }
            _ => Ok(ToolOutput::err("error: goal action is add or stop")),
        }
    }
}

// ---------------- react ----------------

pub(crate) fn reaction_refusal(emoji: &str) -> Option<String> {
    if emoji.is_empty() {
        return Some(
            "error: react needs one emoji; an empty one removes a reaction, which is a different act"
                .to_string(),
        );
    }
    if emoji.chars().count() > 8 {
        return Some(format!(
            "refused: '{}' is words, not a reaction. One emoji, or say it in a message instead",
            clip_str(emoji, 12)
        ));
    }
    if emoji
        .chars()
        .all(|c| c.is_ascii() && (c.is_ascii_alphanumeric() || c == ' ' || c == '\t'))
    {
        return Some(format!(
            "refused: '{emoji}' is text, not an emoji. A reaction is a single emoji; words belong in a message"
        ));
    }
    if !emoji
        .chars()
        .any(|c| !c.is_whitespace() && !INVISIBLE_CHARS.contains(&c))
    {
        return Some(
            "refused: that is not a visible emoji, so nothing would show. Send the emoji itself"
                .to_string(),
        );
    }
    None
}

pub struct ReactTool {
    channel: Arc<dyn Channel>,
}

impl ReactTool {
    pub fn new(channel: Arc<dyn Channel>) -> Self {
        Self { channel }
    }
}

#[async_trait]
impl Tool for ReactTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "react".to_string(),
            description: "Put one emoji reaction on a message the owner can see. Use it for acknowledgement, never for an answer.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "message_id": {"type": "string"},
                    "emoji": {"type": "string"}
                },
                "required": ["message_id", "emoji"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let emoji = str_arg(&args, "emoji");
        if let Some(why) = reaction_refusal(emoji) {
            return Ok(ToolOutput::err(why));
        }
        let msg_raw = str_arg(&args, "message_id");
        let msg_id: i64 = msg_raw
            .parse()
            .map_err(|_| ToolError::InvalidArgs(format!("message_id '{msg_raw}' is not a numeric message id")))?;
        if ctx.chat_id == 0 {
            return Ok(ToolOutput::err("error: no active chat to react in."));
        }
        match self.channel.react(ctx.chat_id, msg_id, emoji).await {
            Ok(true) => Ok(ToolOutput::ok(format!("Reacted with {emoji} on message {msg_id}."))),
            Ok(false) => Ok(ToolOutput::err(format!(
                "the channel declined the reaction {emoji} on message {msg_id}."
            ))),
            Err(e) => Ok(ToolOutput::err(format!("error: could not react: {e}"))),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_core::clock::FakeClock;
    use stick_core::{
        ChannelError, InboundEvent, OutboundMessage, SendReceipt,
    };
    use stick_store::SqliteStore;
    use std::path::PathBuf;

    struct FakeChan {
        ok: bool,
    }

    #[async_trait]
    impl Channel for FakeChan {
        async fn setup(&self) -> Result<(), ChannelError> { Ok(()) }
        async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> { Ok(vec![]) }
        async fn send(&self, _m: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
            Ok(SendReceipt {
                message_id: Some(1),
                ambiguous: false,
                chunks_sent: 1,
                queued_tail: false,
            })
        }
        async fn react(&self, _chat: i64, _msg: i64, _emoji: &str) -> Result<bool, ChannelError> {
            Ok(self.ok)
        }
        async fn answer_callback(&self, _id: &str, _t: &str) -> Result<(), ChannelError> { Ok(()) }
        async fn edit_message(&self, _c: i64, _m: i64, _t: &str, _v: bool) -> Result<bool, ChannelError> { Ok(true) }
        fn commit_offset(&self) {}
        fn rollback_offset(&self) {}
        fn allowed_users(&self) -> Vec<i64> { vec![1] }
        fn owner_id(&self) -> Option<i64> { Some(1) }
    }

    #[test]
    fn date_math_computes_weekday_between_and_shift() {
        let today = days_from_civil(2026, 12, 18);
        assert_eq!(date_math_str("weekday", "2026-12-18", "", 0, today), "2026-12-18 is a Friday (today).");
        assert_eq!(date_math_str("between", "2026-12-18", "2026-12-25", 0, today), "2026-12-18 to 2026-12-25 is 7 days.");
        assert_eq!(date_math_str("add", "2026-12-18", "", 3, today), "2026-12-18 plus 3 days is 2026-12-21, a Monday.");
        assert_eq!(date_math_str("minus", "2026-12-18", "", 2, today), "2026-12-18 plus -2 days is 2026-12-16, a Wednesday.");
    }

    #[test]
    fn reaction_refusal_blocks_empty_text_long_and_invisible() {
        assert!(reaction_refusal("").is_some());
        assert!(reaction_refusal("ok").is_some());
        assert!(reaction_refusal("\u{200b}\u{feff}").is_some());
        assert!(reaction_refusal("a very long phrase").is_some());
        assert!(reaction_refusal("👍").is_none());
    }

    #[tokio::test]
    async fn manage_schedule_refuses_workers_and_cards_delete() {
        let tmp = std::env::temp_dir().join(format!("stick-ev-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&tmp);
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(1_766_000_000.0));
        let nonces = Arc::new(ApprovalNonces::new());
        let _ = store.schedule_add(Some(3600), 1_766_003_600.0, "morning inbox check", None, false, "owner", "owner", false);

        let tool = ManageScheduleTool::new(Arc::clone(&store), Arc::clone(&clock), "UTC".to_string(), Arc::clone(&nonces), None);
        let wctx = ToolContext::worker(tmp.clone(), tmp.join("out"), 1, None, 1, None, false);
        let out = tool.call(json!({"action": "delete", "query": "inbox"}), &wctx).await.unwrap();
        assert!(!out.ok);
        assert!(out.text.contains("refused"));

        // Front delete without broker denies instead of deleting silently.
        let fctx = ToolContext::front(tmp.clone(), 1, None, None);
        let res = tool.call(json!({"action": "delete", "query": "inbox"}), &fctx).await;
        assert!(res.is_err());
        assert_eq!(store.schedules_active().unwrap().len(), 1);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn manage_schedule_moves_and_cancels_one_off_reminders() {
        let tmp = std::env::temp_dir().join(format!("stick-rem-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&tmp);
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let now = days_from_civil(2026, 12, 26) as f64 * 86_400.0 + 10.0 * 3600.0;
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(now));
        let tomorrow_6pm = now + 32.0 * 3600.0;
        store.reminder_add(tomorrow_6pm, "call mom", None).unwrap();
        store.reminder_add(now + 1200.0, "laundry", None).unwrap();
        store.schedule_add(None, now + 3600.0, "stretch", Some("0 9 * * *"), false, "owner", "owner", false).unwrap();
        let tool = ManageScheduleTool::new(Arc::clone(&store), clock, "UTC".to_string(), Arc::new(ApprovalNonces::new()), None);
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);

        let out = tool.call(json!({"action": "list"}), &ctx).await.unwrap();
        assert!(out.text.contains("call mom") && out.text.contains("laundry"), "{}", out.text);

        // A bare clock time keeps the day the reminder was set for.
        let out = tool.call(json!({"action": "move", "query": "the mom reminder", "when": "7pm"}), &ctx).await.unwrap();
        assert!(out.ok, "{}", out.text);
        let rows = store.reminders_upcoming(10).unwrap();
        assert_eq!(rows.iter().find(|r| r.text == "call mom").unwrap().due, tomorrow_6pm + 3600.0);

        // A day with no time keeps the time it had.
        let out = tool.call(json!({"action": "move", "query": "mom", "when": "friday"}), &ctx).await.unwrap();
        assert!(out.ok, "{}", out.text);
        let rows = store.reminders_upcoming(10).unwrap();
        let friday_7pm = days_from_civil(2027, 1, 1) as f64 * 86_400.0 + 19.0 * 3600.0;
        assert_eq!(rows.iter().find(|r| r.text == "call mom").unwrap().due, friday_7pm);
        store.reminder_move(rows.iter().find(|r| r.text == "call mom").unwrap().id, tomorrow_6pm + 3600.0).unwrap();

        // A date with no hour is set for that morning, not refused.
        let morning = crate::tools::SetReminderTool::new(Arc::clone(&store), Arc::new(FakeClock::new(now)), "UTC".to_string());
        for when in ["15 January 2027", "2027-01-15"] {
            let out = morning.call(json!({"text": format!("service {when}"), "when": when}), &ctx).await.unwrap();
            assert!(out.text.contains("2027-01-15 09:00"), "{}", out.text);
        }
        for r in store.reminders_upcoming(10).unwrap().iter().filter(|r| r.text.starts_with("service")) {
            store.reminder_delete(r.id).unwrap();
        }

        // set_reminder sets and nothing else: no copy from a cancel or a repeat.
        let setter = crate::tools::SetReminderTool::new(Arc::clone(&store), Arc::new(FakeClock::new(now)), "UTC".to_string());
        let res = setter.call(json!({"op": "cancel", "text": "laundry", "when": "in 20 minutes"}), &ctx).await;
        assert!(res.unwrap_err().to_string().contains("manage_schedule"));
        let out = setter.call(json!({"text": "Laundry", "when": "in 20 minutes"}), &ctx).await.unwrap();
        assert!(out.text.contains("already set"), "{}", out.text);
        assert_eq!(store.reminders_upcoming(10).unwrap().len(), 2);

        // Cancelling asks him first; with nobody to ask, it stays.
        let res = tool.call(json!({"action": "delete", "query": "laundry reminder"}), &ctx).await;
        assert!(res.is_err(), "{res:?}");
        assert_eq!(store.reminders_upcoming(10).unwrap().len(), 2);

        store.reminder_add(now + 7200.0, "call mom", None).unwrap();
        let out = tool.call(json!({"action": "move", "query": "mom", "when": "8pm"}), &ctx).await.unwrap();
        assert!(!out.ok && out.text.contains("more than one"), "{}", out.text);
        let out = tool.call(json!({"action": "move", "query": "12:00 mom", "when": "8pm"}), &ctx).await.unwrap();
        assert!(out.ok, "{}", out.text);

        let out = tool.call(json!({"action": "change", "query": "stretch", "when": "every weekday at 9am"}), &ctx).await.unwrap();
        assert!(out.ok && out.text.contains("every weekday at 09:00"), "{}", out.text);
        assert_eq!(store.schedules_active().unwrap()[0].cron.as_deref(), Some("0 9 * * 1-5"));
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn day_view_and_react_and_agent_settings_work() {
        let tmp = std::env::temp_dir().join(format!("stick-ev2-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&tmp);
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let now = days_from_civil(2026, 12, 18) as f64 * 86_400.0 + 9.0 * 3600.0;
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(now));
        let _ = store.reminder_add(now + 3600.0, "call dentist", None);

        let dv = DayViewTool::new(Arc::clone(&store), Arc::clone(&clock), "UTC".to_string(), None);
        let ctx = ToolContext::front(PathBuf::from(&tmp), 1, None, None);
        let out = dv.call(json!({"day": "today"}), &ctx).await.unwrap();
        assert!(out.ok);
        assert!(out.text.contains("call dentist"));
        assert!(out.text.contains("No calendar is connected"));

        let react = ReactTool::new(Arc::new(FakeChan { ok: true }));
        let rout = react.call(json!({"message_id": "42", "emoji": "👍"}), &ctx).await.unwrap();
        assert!(rout.ok);

        let cfg_acc = Arc::new(MutexConfigAccess::default());
        let ag = AgentSettingsTool::new(Arc::clone(&store), cfg_acc);
        let sout = ag.call(json!({"action": "set", "fast": true, "quiet_start": 22, "quiet_end": 6}), &ctx).await.unwrap();
        assert!(sout.ok);
        let gout = ag.call(json!({"action": "get"}), &ctx).await.unwrap();
        assert!(gout.text.contains("fast: true"));
        assert!(gout.text.contains("22:00 to 06:00"));
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
