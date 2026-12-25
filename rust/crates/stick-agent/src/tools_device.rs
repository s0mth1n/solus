//! Device, image generation, and page/topic watch tools ported from
//! `backend/stick/tools.py`: `image_generate`, `device_status`, `watch`.
//!
//! All outbound fetches go through `stick_web::egress::Egress::guarded_get`.
//! `watch` requires owner approval via `ApprovalNonces::ask_card` whenever an
//! unattended `action` is attached, and removes the row if baseline egress is refused.

#![deny(unsafe_code)]

use crate::tools::{record_produced_file, ApprovalBroker};
use crate::tools_approval::{clip_str, percent_encode, str_arg, ApprovalNonces};
use crate::AgentShared;
use crate::WeakAgentOps;
use async_trait::async_trait;
use serde_json::{json, Value};
use std::fs;
use std::sync::Arc;
use std::time::Duration;
use stick_core::atomicwrite::atomic_write_bytes;
use stick_core::clock::Clock;
use stick_core::tz::{self, Zone};
use stick_core::{AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_web::egress::{Egress, GetOptions};
use stick_web::netpolicy::host_of;
use stick_web::pagewatch::{self, FOCUS_MAX, IGNORE_MAX, TEXT_MAX};

const IMAGE_HOST: &str = "https://image.pollinations.ai/prompt/";
const IMAGE_ALLOWED_HOST: &str = "image.pollinations.ai";
const IMAGE_SLOT_S: f64 = 45.0;
const IMAGE_MAX_BYTES: usize = 12 * 1024 * 1024;
const IMAGE_DEADLINE: Duration = Duration::from_secs(100);
const WATCH_FETCH_MAX_BYTES: usize = 2 * 1024 * 1024;

// ---------------- Tool 1: image_generate ----------------

struct ImageResponse {
    status: u16,
    content_type: String,
    body: Vec<u8>,
}

#[async_trait]
trait ImageFetch: Send + Sync {
    async fn get(&self, url: &str) -> Result<ImageResponse, String>;
}

struct EgressImageFetch(Egress);

#[async_trait]
impl ImageFetch for EgressImageFetch {
    async fn get(&self, url: &str) -> Result<ImageResponse, String> {
        let opts = GetOptions {
            allowed: vec![IMAGE_ALLOWED_HOST.to_string()],
            timeout: Duration::from_secs(90),
            headers: Vec::new(),
            max_hops: 3,
            max_bytes: Some(IMAGE_MAX_BYTES),
        };
        let resp = self.0.guarded_get(url, &opts).await.map_err(|e| e.text)?;
        Ok(ImageResponse {
            status: resp.status,
            content_type: resp.content_type(),
            body: resp.body,
        })
    }
}

fn image_size(ratio: &str) -> (u32, u32) {
    match ratio {
        "16:9" => (1344, 768),
        "9:16" => (768, 1344),
        "4:3" => (1152, 864),
        "3:4" => (864, 1152),
        _ => (1024, 1024),
    }
}

fn image_refusal(body: &[u8]) -> String {
    let msg = serde_json::from_slice::<Value>(body)
        .ok()
        .and_then(|v| {
            v.get("error")
                .and_then(|e| e.get("message"))
                .and_then(Value::as_str)
                .map(ToString::to_string)
        })
        .unwrap_or_default()
        .to_ascii_lowercase();
    if msg.contains("free_limit") || msg.contains("free limit") || msg.contains("every 45") {
        "The free image provider allows one image every 45 seconds, and this one came inside that window. Give it a minute and ask again; nothing was charged and nothing was made.".to_string()
    } else if msg.contains("limit") || msg.contains("busy") || msg.contains("unavailable") {
        "The free image provider is at its limit right now. Give it a minute and ask again; nothing was charged and nothing was made.".to_string()
    } else {
        "The free image provider refused this one, so nothing was made. Ask again in a minute.".to_string()
    }
}

pub struct ImageGenerateTool {
    fetcher: Arc<dyn ImageFetch>,
    clock: Arc<dyn Clock>,
    slot_s: f64,
}

impl ImageGenerateTool {
    fn new(fetcher: Arc<dyn ImageFetch>, clock: Arc<dyn Clock>, slot_s: f64) -> Self {
        Self {
            fetcher,
            clock,
            slot_s,
        }
    }
}

#[async_trait]
impl Tool for ImageGenerateTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "image_generate".to_string(),
            description: "Make an image from a description and deliver it as a file. Use it when he asks for a picture, drawing, illustration or image. The provider needs no key and is free, and its free tier allows ONE image every 45 seconds per network: a call inside that window comes back with the wait to give him, never a provider error.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "What the image shows, in plain words."
                    },
                    "aspect_ratio": {
                        "type": "string",
                        "description": "1:1 (default), 16:9, 9:16, 4:3, or 3:4."
                    },
                    "count": {
                        "type": "integer",
                        "description": "How many images, 1 to 3. Each one takes a 45-second slot on the free tier."
                    }
                },
                "required": ["prompt"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let prompt = str_arg(&args, "prompt")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        if prompt.is_empty() {
            return Ok(ToolOutput::err("error: image_generate needs a prompt."));
        }
        let ratio = {
            let r = str_arg(&args, "aspect_ratio");
            if r.is_empty() { "1:1" } else { r }
        };
        let (w, h) = image_size(ratio);
        let count = args
            .get("count")
            .and_then(Value::as_i64)
            .unwrap_or(1)
            .clamp(1, 3) as usize;
        let mut made = Vec::new();
        let mut wait_line = String::new();

        for i in 0..count {
            let url = format!(
                "{IMAGE_HOST}{}?width={w}&height={h}&nologo=true",
                percent_encode(&prompt)
            );
            let fetched = match tokio::time::timeout(IMAGE_DEADLINE, self.fetcher.get(&url)).await {
                Ok(Ok(r)) => r,
                Ok(Err(e)) => {
                    wait_line = format!(
                        "The free image provider could not be reached ({}). Nothing was made.",
                        clip_str(&e, 200)
                    );
                    break;
                }
                Err(_) => {
                    wait_line = "The free image provider did not answer in time. Nothing was made; ask me again in a minute.".to_string();
                    break;
                }
            };
            let ctype = fetched.content_type.to_ascii_lowercase();
            if fetched.status != 200 || !ctype.starts_with("image/") {
                wait_line = image_refusal(&fetched.body);
                break;
            }
            if fetched.body.len() > IMAGE_MAX_BYTES {
                wait_line = "The free image provider returned something too large to keep. Nothing was made.".to_string();
                break;
            }
            let ts = self.clock.now_unix() as i64;
            let name = if count == 1 {
                format!("image-{ts}.jpg")
            } else {
                format!("image-{ts}-{}.jpg", i + 1)
            };
            let path = ctx.work_dir.join(&name);
            atomic_write_bytes(&path, &fetched.body).map_err(|e| ToolError::Failed(e.to_string()))?;
            record_produced_file(ctx, &path);
            made.push(name);
            if i + 1 < count {
                // One second over the slot so calls do not land on the boundary.
                tokio::time::sleep(Duration::from_secs_f64(self.slot_s.max(0.0) + 1.0)).await;
            }
        }
        if made.is_empty() {
            let msg = if wait_line.is_empty() {
                "error: nothing was made.".to_string()
            } else {
                wait_line
            };
            // A refused free-tier slot is a wait, not an error.
            return Ok(ToolOutput::ok(msg));
        }
        let mut line = format!("made {} ({w}x{h})", made.join(", "));
        if !wait_line.is_empty() {
            line.push_str(". ");
            line.push_str(&wait_line);
        }
        Ok(ToolOutput::ok(line))
    }
}

// ---------------- Tool 2: device_status ----------------

fn read_sysfs_battery() -> String {
    let Ok(rd) = fs::read_dir("/sys/class/power_supply") else {
        return String::new();
    };
    let mut dirs: Vec<_> = rd.flatten().map(|e| e.path()).collect();
    dirs.sort();
    for dir in dirs {
        let cap_path = dir.join("capacity");
        let Ok(raw) = fs::read_to_string(&cap_path) else {
            continue;
        };
        let Ok(pct) = raw.trim().parse::<i64>() else {
            continue;
        };
        let st = fs::read_to_string(dir.join("status"))
            .ok()
            .map(|s| s.trim().to_ascii_lowercase())
            .unwrap_or_default();
        return if st.is_empty() {
            format!("{pct}%")
        } else {
            format!("{pct}%, {st}")
        };
    }
    String::new()
}

fn format_utc_offset(offset_secs: i32) -> String {
    let hrs = (offset_secs as f64) / 3600.0;
    if (hrs - hrs.trunc()).abs() < 1e-6 {
        format!("{:+.0}", hrs.trunc())
    } else {
        format!("{hrs:+}")
    }
}

pub struct DeviceStatusTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
}

impl DeviceStatusTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>, tz: String) -> Self {
        Self { store, clock, tz }
    }
}

#[async_trait]
impl Tool for DeviceStatusTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "device_status".to_string(),
            description: "The current local date, time and timezone, and the battery level when this device reports it. Use this for 'what time is it' or 'battery', never phone_* screen tools. Pass zone with an IANA name (America/New_York, Asia/Kolkata) for the time somewhere else: it comes back already converted, so never convert a time yourself.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "zone": {"type": "string"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let now_unix = self.clock.now_unix();
        let owner_zone = tz::resolve_zone(&self.tz).unwrap_or_else(|_| Zone::utc());
        let here = owner_zone.local_datetime(now_unix);
        let here_str = tz::format_ldt(&here, "%A %d %B %Y, %H:%M");

        let zone_arg = str_arg(&args, "zone");
        if !zone_arg.is_empty() {
            let Ok(target_zone) = Zone::load(zone_arg) else {
                return Ok(ToolOutput::err(format!(
                    "error: {zone_arg} is not a zone name this box knows. Use an IANA name like America/New_York or Asia/Kolkata"
                )));
            };
            let there = target_zone.local_datetime(now_unix);
            let hm = tz::format_ldt(&there, "%H:%M");
            let date = tz::format_ldt(&there, "%A %d %B %Y");
            let off = format_utc_offset(there.offset_secs);
            return Ok(ToolOutput::ok(format!(
                "in {zone_arg}: {hm} on {date} in {zone_arg} (UTC{off}); in {}: {here_str} (this is the same instant read in two zones)",
                self.tz
            )));
        }

        let dev_state: Value = self
            .store
            .kv_get("device_state")
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_else(|| json!({}));

        let mut battery = read_sysfs_battery();
        if battery.is_empty() {
            if let Some(pct) = dev_state.get("battery").and_then(|v| {
                if v.is_null() {
                    None
                } else {
                    Some(v.to_string())
                }
            }) {
                let ts = dev_state.get("ts").and_then(Value::as_f64).unwrap_or(0.0);
                let age = (now_unix - ts).max(0.0) as i64;
                let ch = dev_state.get("charging").and_then(Value::as_bool).or_else(|| {
                    dev_state
                        .get("status")
                        .and_then(Value::as_str)
                        .map(|s| matches!(s, "charging" | "full"))
                });
                let ch_note = match ch {
                    Some(true) => ", charging",
                    Some(false) => ", not charging",
                    None => "",
                };
                battery = format!("{pct}%{ch_note}");
                if age > 600 {
                    battery.push_str(&format!(" (stale, last report {} min ago)", age / 60));
                } else if age > 120 {
                    battery.push_str(&format!(" (as of {} min ago)", age / 60));
                }
            }
        }

        let afa = dev_state.get("all_files_access").and_then(Value::as_bool);
        let afa_line = match afa {
            Some(true) => "all-files access granted",
            Some(false) => "all-files access not granted (shared storage views are partial)",
            None => "all-files access unknown",
        };
        let bat_line = if battery.is_empty() {
            "battery: not known yet".to_string()
        } else {
            format!("battery {battery}")
        };
        Ok(ToolOutput::ok(format!(
            "{here_str}; timezone {}; {bat_line}; {afa_line}",
            self.tz
        )))
    }
}

// ---------------- Tool 3: watch ----------------

pub struct WatchTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    egress: Egress,
    allowed_hosts: Vec<String>,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl WatchTool {
    pub(crate) fn new(
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        egress: Egress,
        allowed_hosts: Vec<String>,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self {
            store,
            clock,
            egress,
            allowed_hosts,
            nonces,
            broker,
        }
    }
}

#[async_trait]
impl Tool for WatchTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "watch".to_string(),
            description: "Watch a public page: changed, contains (pattern appears) or condition (plain words). Min 30 min.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "ignore": {"type": "string"},
                    "focus": {"type": "string"},
                    "topic": {"type": "string"},
                    "mode": {
                        "type": "string",
                        "enum": ["changed", "contains", "condition", "topic"]
                    },
                    "pattern": {"type": "string"},
                    "every_minutes": {"type": "integer"},
                    "action": {"type": "string"},
                    "cooldown_minutes": {"type": "integer"},
                    "fire_each": {"type": "boolean"}
                },
                "required": ["mode"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let approved = self.nonces.consume_if_valid("watch", &args).is_some();
        let (_, clean_args) = ApprovalNonces::strip_nonce(&args);
        let mode = str_arg(&clean_args, "mode").to_ascii_lowercase();
        if !matches!(mode.as_str(), "changed" | "contains" | "condition" | "topic") {
            return Ok(ToolOutput::err(
                "error: mode must be changed, contains, condition or topic",
            ));
        }
        let pattern = str_arg(&clean_args, "pattern");
        if matches!(mode.as_str(), "contains" | "condition") && pattern.is_empty() {
            return Ok(ToolOutput::err(format!(
                "error: mode '{mode}' needs a pattern (for condition: the condition in words)"
            )));
        }
        let every_min = clean_args
            .get("every_minutes")
            .and_then(Value::as_i64)
            .unwrap_or(60)
            .max(30);
        let every_s = every_min.saturating_mul(60);
        let cooldown_s = clean_args
            .get("cooldown_minutes")
            .and_then(Value::as_i64)
            .unwrap_or(0)
            .max(0)
            .saturating_mul(60);
        let fire_each = clean_args
            .get("fire_each")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let topic = str_arg(&clean_args, "topic");
        let mut url = str_arg(&clean_args, "url").to_string();

        if mode == "topic" {
            if topic.is_empty() {
                return Ok(ToolOutput::err(
                    "error: a topic watch needs the words to search in 'topic' (e.g. 'Stick agent release')",
                ));
            }
            if !url.is_empty() {
                return Ok(ToolOutput::err(
                    "error: a topic watch takes a topic, not a url - set one or the other",
                ));
            }
            url.clear();
        } else if url.is_empty() {
            return Ok(ToolOutput::err("error: a page watch needs 'url'"));
        } else if !url.starts_with("http://") && !url.starts_with("https://") {
            return Ok(ToolOutput::err("error: url must start with http(s)://"));
        } else if host_of(&url).is_empty() {
            return Ok(ToolOutput::err(
                "error: that url has no host - use the full address, e.g. https://example.com/page",
            ));
        }

        let action = {
            let a = str_arg(&clean_args, "action");
            (!a.is_empty()).then_some(a)
        };
        if let Some(act) = action {
            if !approved {
                let target = if url.is_empty() { topic } else { url.as_str() };
                let summary = format!("when {target} fires, run a task: {}", clip_str(act, 200));
                return self
                    .nonces
                    .ask_card(
                        self.broker.as_deref(),
                        ctx,
                        "watch",
                        clean_args,
                        summary,
                        String::new(),
                    )
                    .await;
            }
        }

        let ignore_vec = pagewatch::phrases_str(str_arg(&clean_args, "ignore"), IGNORE_MAX);
        let ignore_joined = ignore_vec.join(";");
        let focus: String = str_arg(&clean_args, "focus")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(FOCUS_MAX)
            .collect();
        let now = self.clock.now_unix();
        let kind = if mode == "topic" { "topic" } else { "url" };
        let wid = self
            .store
            .watch_add(
                &url,
                &mode,
                (!pattern.is_empty()).then_some(pattern),
                every_s,
                now + 60.0,
                action,
                cooldown_s,
                fire_each,
                kind,
                (!topic.is_empty()).then_some(topic),
                (!ignore_joined.is_empty()).then_some(ignore_joined.as_str()),
                (!focus.is_empty()).then_some(focus.as_str()),
                now,
            )
            .map_err(|e| ToolError::Failed(e.to_string()))?;

        let judged = if mode == "condition" {
            match pagewatch::rule(pattern) {
                Some(r) => format!("; checked by rule: {}", pagewatch::describe(&r)),
                None => "; judged by the light model each check".to_string(),
            }
        } else {
            String::new()
        };
        let action_note = action
            .map(|a| format!("; on fire: {a}"))
            .unwrap_or_default();

        if mode == "topic" {
            return Ok(ToolOutput::ok(format!(
                "watch set (id {wid}): topic '{topic}' (every {every_min}min){action_note}; the first check stores the baseline and says nothing"
            )));
        }

        let mut note = String::new();
        let opts = GetOptions {
            allowed: self.allowed_hosts.clone(),
            timeout: Duration::from_secs(20),
            headers: vec![("User-Agent".to_string(), "stick-watch/1.0".to_string())],
            max_hops: 5,
            max_bytes: Some(WATCH_FETCH_MAX_BYTES),
        };
        match self.egress.guarded_get(&url, &opts).await {
            Err(refused) if matches!(refused.why.as_str(), "host" | "address" | "loop" | "hops") => {
                let _ = self.store.watch_stop(wid);
                let said = refused.text.trim().trim_end_matches('.');
                let said = if said.is_empty() {
                    refused.why.as_str()
                } else {
                    said
                };
                return Ok(ToolOutput::err(format!(
                    "error: I will not fetch {url} - {said}. The watch was not set"
                )));
            }
            Ok(resp) if resp.status < 400 => {
                let body = resp.text();
                if mode == "contains" && !pattern.is_empty() {
                    if body.to_ascii_lowercase().contains(&pattern.to_ascii_lowercase()) {
                        let _ = self.store.watch_update_state(
                            wid,
                            Some("1"),
                            None,
                            resp.status as i64,
                            0,
                            0.0,
                            None,
                        );
                        let _ = self.store.watch_stop(wid);
                        note = format!("; note: the page already contains \"{pattern}\" right now");
                    } else {
                        let _ = self.store.watch_update_state(
                            wid,
                            Some("0"),
                            None,
                            resp.status as i64,
                            0,
                            now + 60.0,
                            None,
                        );
                    }
                } else if mode == "changed" {
                    // Store the same masked fingerprint format `watches::evaluate_watch` compares against.
                    let text = pagewatch::view(&body, &ignore_vec, &focus).join("\n");
                    let clipped: String = text.chars().take(TEXT_MAX).collect();
                    let fp = pagewatch::fingerprint(&clipped);
                    let _ = self.store.watch_update_state(
                        wid,
                        Some(&fp),
                        Some(&clipped),
                        resp.status as i64,
                        0,
                        now + 60.0,
                        None,
                    );
                    note = "; current page captured as the baseline".to_string();
                }
            }
            _ => {}
        }

        let pat_note = if pattern.is_empty() {
            String::new()
        } else {
            format!(" '{pattern}'")
        };
        let focus_note = if focus.is_empty() {
            String::new()
        } else {
            format!("; watching only around '{focus}'")
        };
        let ign_note = if ignore_vec.is_empty() {
            String::new()
        } else {
            format!("; ignoring lines with: {}", ignore_vec.join(", "))
        };
        Ok(ToolOutput::ok(format!(
            "watch set (id {wid}): {url} ({mode}{pat_note}, every {every_min}min){action_note}{judged}{focus_note}{ign_note}{note}"
        )))
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let broker: Arc<dyn ApprovalBroker> = Arc::new(WeakAgentOps(Arc::downgrade(shared)));
    let nonces = Arc::new(ApprovalNonces::new());
    let image_fetch: Arc<dyn ImageFetch> =
        Arc::new(EgressImageFetch(shared.web_runtime.egress.clone()));

    let image_generate: Arc<dyn Tool> = Arc::new(ImageGenerateTool::new(
        image_fetch,
        Arc::clone(&shared.clock),
        IMAGE_SLOT_S,
    ));
    let device_status: Arc<dyn Tool> = Arc::new(DeviceStatusTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        shared.timezone.clone(),
    ));
    let watch: Arc<dyn Tool> = Arc::new(WatchTool::new(
        Arc::clone(&shared.store),
        Arc::clone(&shared.clock),
        shared.web_runtime.egress.clone(),
        shared.web_runtime.allowed_hosts.clone(),
        nonces,
        Some(broker),
    ));

    {
        let mut front = shared.front_tools.lock().unwrap_or_else(|e| e.into_inner());
        front.register(Arc::clone(&image_generate));
        front.register(Arc::clone(&device_status));
        front.register(watch);
    }
    {
        let mut worker = shared.worker_tools.lock().unwrap_or_else(|e| e.into_inner());
        worker.register(image_generate);
        worker.register(device_status);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tools::ApprovalRequest;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Mutex;
    use stick_core::clock::FakeClock;
    use stick_core::dates::days_from_civil;
    use stick_store::SqliteStore;
    use stick_web::egress::StaticResolver;
    use stick_web::netpolicy::Policy;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    struct StubImageFetch {
        calls: AtomicUsize,
        responses: Vec<(u16, &'static str, Vec<u8>)>,
    }

    #[async_trait]
    impl ImageFetch for StubImageFetch {
        async fn get(&self, _url: &str) -> Result<ImageResponse, String> {
            let idx = self.calls.fetch_add(1, Ordering::SeqCst);
            let pick = idx.min(self.responses.len() - 1);
            let (status, ctype, body) = &self.responses[pick];
            Ok(ImageResponse {
                status: *status,
                content_type: (*ctype).to_string(),
                body: body.clone(),
            })
        }
    }

    struct CaptureBroker {
        last: Mutex<Option<ApprovalRequest>>,
    }

    #[async_trait]
    impl ApprovalBroker for CaptureBroker {
        async fn ask_approval(&self, req: ApprovalRequest) -> Result<String, String> {
            *self.last.lock().unwrap() = Some(req);
            Ok("watch card shown".to_string())
        }
    }

    fn tmp_dir(label: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!("stick-dev-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[tokio::test]
    async fn image_generate_writes_file_waits_on_limit_and_refuses_empty() {
        let dir = tmp_dir("img");
        let out_dir = dir.join("out");
        fs::create_dir_all(&out_dir).unwrap();
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(1_766_000_000.0));
        let ctx = ToolContext::front(dir.clone(), 1, None, None);

        // Empty prompt never calls provider
        let stub_empty = Arc::new(StubImageFetch {
            calls: AtomicUsize::new(0),
            responses: vec![(200, "image/jpeg", vec![0xff, 0xd8, 0xff, 0xd9])],
        });
        let tool = ImageGenerateTool::new(stub_empty.clone(), Arc::clone(&clock), 0.0);
        let empty = tool.call(json!({"prompt": "   "}), &ctx).await.unwrap();
        assert!(!empty.ok && empty.text.starts_with("error:"));
        assert_eq!(stub_empty.calls.load(Ordering::SeqCst), 0);

        // 402 FREE_LIMIT returns wait sentence without "error" and without retrying
        let limit_body = json!({"error": {"code": "FREE_LIMIT", "message": "Free limit reached: 1 image every 45 seconds"}})
            .to_string()
            .into_bytes();
        let stub_limit = Arc::new(StubImageFetch {
            calls: AtomicUsize::new(0),
            responses: vec![(402, "application/json", limit_body)],
        });
        let tool_limit = ImageGenerateTool::new(stub_limit.clone(), Arc::clone(&clock), 0.0);
        let limited = tool_limit.call(json!({"prompt": "a red fox"}), &ctx).await.unwrap();
        assert!(limited.ok);
        assert!(limited.text.contains("45 seconds"));
        assert!(!limited.text.to_ascii_lowercase().contains("error"));
        assert_eq!(stub_limit.calls.load(Ordering::SeqCst), 1);

        // 200 image/jpeg writes two files with count=2 and slot spacing
        let jpeg = vec![0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10, 0xff, 0xd9];
        let stub_ok = Arc::new(StubImageFetch {
            calls: AtomicUsize::new(0),
            responses: vec![(200, "image/jpeg", jpeg.clone())],
        });
        let tool_ok = ImageGenerateTool::new(stub_ok.clone(), Arc::clone(&clock), 0.0);
        let made = tool_ok
            .call(json!({"prompt": "a red fox", "aspect_ratio": "16:9", "count": 2}), &ctx)
            .await
            .unwrap();
        assert!(made.ok && made.text.contains("made ") && made.text.contains("1344x768"), "{}", made.text);
        assert_eq!(stub_ok.calls.load(Ordering::SeqCst), 2);
        assert_eq!(fs::read(out_dir.join("image-1766000000-1.jpg")).unwrap(), jpeg);
        assert_eq!(fs::read(out_dir.join("image-1766000000-2.jpg")).unwrap(), jpeg);
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn device_status_converts_zone_rejects_bad_zone_and_reads_kv_battery() {
        let dir = tmp_dir("dev");
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let now = days_from_civil(2026, 12, 18) as f64 * 86_400.0 + 10.0 * 3600.0;
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(now));
        let _ = store.kv_set(
            "device_state",
            &json!({"battery": 82, "charging": true, "ts": now - 900.0, "all_files_access": false}).to_string(),
        );
        let tool = DeviceStatusTool::new(store, clock, "UTC".to_string());
        let ctx = ToolContext::front(dir.clone(), 1, None, None);

        let local = tool.call(json!({}), &ctx).await.unwrap();
        assert!(local.ok);
        assert!(local.text.contains("timezone UTC"), "{}", local.text);
        assert!(local.text.contains("all-files access not granted"), "{}", local.text);

        let conv = tool.call(json!({"zone": "IST-5:30"}), &ctx).await.unwrap();
        assert!(conv.ok);
        assert!(conv.text.contains("15:30"), "{}", conv.text);
        assert!(conv.text.contains("same instant read in two zones"), "{}", conv.text);

        let bad = tool.call(json!({"zone": "Mars/Olympus_Mons"}), &ctx).await.unwrap();
        assert!(!bad.ok && bad.text.contains("not a zone name"), "{}", bad.text);
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn watch_refuses_private_url_cards_action_and_captures_loopback_baseline() {
        let dir = tmp_dir("wch");
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(1_766_000_000.0));
        let broker = Arc::new(CaptureBroker {
            last: Mutex::new(None),
        });
        let nonces = Arc::new(ApprovalNonces::new());
        let hits = Arc::new(AtomicUsize::new(0));
        let hits_srv = Arc::clone(&hits);

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            loop {
                let Ok((mut sock, _)) = listener.accept().await else {
                    break;
                };
                hits_srv.fetch_add(1, Ordering::SeqCst);
                let mut buf = [0u8; 1024];
                let _ = sock.read(&mut buf).await;
                let body = "<html><body>price 100 rupees</body></html>";
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = sock.write_all(resp.as_bytes()).await;
                let _ = sock.shutdown().await;
            }
        });

        let url = format!("http://127.0.0.1:{port}/page");
        let resolver = Arc::new(StaticResolver::new([(
            "127.0.0.1",
            vec!["127.0.0.1".parse().unwrap()],
        )]));
        let egress_strict = Egress::new(Policy::default(), resolver.clone());
        let tool_strict = WatchTool::new(
            Arc::clone(&store),
            Arc::clone(&clock),
            egress_strict,
            Vec::new(),
            Arc::clone(&nonces),
            Some(broker.clone()),
        );
        let ctx = ToolContext::front(dir.clone(), 1, None, None);

        // Hostless URL and bad topic combos rejected
        assert!(!tool_strict.call(json!({"mode": "changed", "url": "https:/prices"}), &ctx).await.unwrap().ok);
        assert!(!tool_strict.call(json!({"mode": "topic", "topic": "x", "url": "https://example.com"}), &ctx).await.unwrap().ok);

        // Private loopback refused and never fetched when undeclared
        let refused = tool_strict.call(json!({"mode": "changed", "url": url, "every_minutes": 30}), &ctx).await.unwrap();
        assert!(!refused.ok && refused.text.contains("The watch was not set"), "{}", refused.text);
        assert!(store.watches_active().unwrap().is_empty());
        assert_eq!(hits.load(Ordering::SeqCst), 0);

        // Action requires owner approval card before arming
        let card = tool_strict
            .call(json!({"mode": "topic", "topic": "stick release", "action": "summarize it"}), &ctx)
            .await
            .unwrap();
        assert!(card.ok);
        assert!(store.watches_active().unwrap().is_empty());
        let req = broker.last.lock().unwrap().take().unwrap();
        let armed_topic = tool_strict.call(req.args, &ctx).await.unwrap();
        assert!(armed_topic.ok && armed_topic.text.contains("watch set (id "), "{}", armed_topic.text);

        // Loopback declared explicitly captures baseline matching watches::evaluate_watch
        let egress_ok = Egress::new(Policy::default(), resolver);
        let tool_ok = WatchTool::new(
            Arc::clone(&store),
            Arc::clone(&clock),
            egress_ok,
            vec!["127.0.0.1".to_string()],
            Arc::clone(&nonces),
            Some(broker),
        );
        let armed = tool_ok
            .call(json!({"mode": "changed", "url": url, "every_minutes": 5}), &ctx)
            .await
            .unwrap();
        assert!(armed.ok && armed.text.contains("every 30min") && armed.text.contains("baseline"), "{}", armed.text);
        let row = store.watches_active().unwrap().into_iter().find(|w| w.kind == "url").unwrap();
        assert_eq!(row.every_seconds, 1800);
        let (alert, _, _, fired) = crate::watches::evaluate_watch(
            &row,
            200,
            "<html><body>price 100 rupees</body></html>",
            1_766_001_800.0,
        );
        assert!(alert.is_none() && !fired);

        srv.abort();
        let _ = fs::remove_dir_all(&dir);
    }
}
