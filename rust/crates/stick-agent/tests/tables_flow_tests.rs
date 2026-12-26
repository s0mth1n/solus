//! End-to-end integration tests for Stick's Rust table pipeline:
//! stored page text, `doc_rows_state`, `rows_outside_window`,
//! `title_figures_backed`, `task_rows_guard` (with owner timezone),
//! `parse_page_rows`, loopback `web_fetch` line preservation, and a real
//! `Agent::handle_app_message` -> `delegate_task` -> worker `parse_page_rows`
//! -> `pdf`/`spreadsheet` -> follow-up `task_rows_guard` flow.

use async_trait::async_trait;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_agent::tables::{
    doc_rows_state, page_text_get, page_text_put, rows_outside_window, same_page, task_rows_guard,
    title_figures_backed, DocRowsOutcome, ParsePageRowsTool,
};
use stick_agent::web_tools::{WebFetchTool, WebRuntime};
use stick_agent::Agent;
use stick_core::clock::{Clock, FakeClock};
use stick_core::signals::{new_soft_interrupt_queue, InterruptSignal};
use stick_core::types::ToolCallFunction;
use stick_core::{
    Channel, ChannelError, ChatRequest, ChatResponse, InboundEvent, OutboundMessage, Provider,
    ProviderError, Role, SendReceipt, Store, Tool, ToolCall, ToolContext,
};
use stick_store::SqliteStore;
use stick_web::egress::{Egress, StaticResolver};
use stick_web::netpolicy::Policy;
use stick_web::search::{SearchChain, SearchConfig};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

static SEQ: AtomicU64 = AtomicU64::new(0);

fn temp_dir(label: &str) -> PathBuf {
    let id = SEQ.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!("stick-tables-{label}-{}-{id}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

struct CaptureChannel {
    sent: Mutex<Vec<String>>,
}

impl CaptureChannel {
    fn new() -> Self {
        Self {
            sent: Mutex::new(Vec::new()),
        }
    }
}

#[async_trait]
impl Channel for CaptureChannel {
    async fn setup(&self) -> Result<(), ChannelError> {
        Ok(())
    }
    async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> {
        Ok(Vec::new())
    }
    async fn send(&self, msg: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
        self.sent.lock().unwrap().push(msg.text.clone());
        Ok(SendReceipt {
            message_id: Some(100),
            ambiguous: false,
            chunks_sent: 1,
            queued_tail: false,
        })
    }
    async fn react(&self, _: i64, _: i64, _: &str) -> Result<bool, ChannelError> {
        Ok(true)
    }
    async fn answer_callback(&self, _: &str, _: &str) -> Result<(), ChannelError> {
        Ok(())
    }
    async fn edit_message(&self, _: i64, _: i64, _: &str, _: bool) -> Result<bool, ChannelError> {
        Ok(true)
    }
    fn commit_offset(&self) {}
    fn rollback_offset(&self) {}
    fn allowed_users(&self) -> Vec<i64> {
        vec![1]
    }
    fn owner_id(&self) -> Option<i64> {
        Some(1)
    }
}

fn resp_text(text: &str) -> ChatResponse {
    ChatResponse {
        content: text.to_string(),
        ..Default::default()
    }
}

fn resp_tool(id: &str, name: &str, args: String) -> ChatResponse {
    ChatResponse {
        tool_calls: vec![ToolCall {
            id: id.to_string(),
            kind: "function".to_string(),
            function: ToolCallFunction {
                name: name.to_string(),
                arguments: args,
            },
        }],
        ..Default::default()
    }
}

fn extract_untrusted_json(wrapped: &str) -> Value {
    let mut lines: Vec<&str> = wrapped.lines().collect();
    if let Some(first) = lines.first() {
        if first.starts_with("[BEGIN UNTRUSTED ") {
            lines.remove(0);
        }
    }
    if let Some(last) = lines.last() {
        if last.starts_with("[END UNTRUSTED ") {
            lines.pop();
        }
    }
    serde_json::from_str(&lines.join("\n")).expect("valid JSON inside untrusted wrapper")
}

#[test]
fn page_text_store_and_same_page_normalization() {
    let dir = temp_dir("store");
    let store = SqliteStore::open(&dir).unwrap();
    let url = "https://www.example.com/flights/pnq-del/?utm=1#top";
    let text = "6E 2375 IndiGo 06:00 08:10 2h 10m non-stop Rs 6,965\n2 flights found";
    let sha = page_text_put(&store, Some(7), url, text, "fetch", 1_797_422_400.0);
    assert!(!sha.is_empty());

    let (got_sha, got_text) = page_text_get(&store, Some(7), url);
    assert_eq!(got_sha, sha);
    assert_eq!(got_text, text);

    let (norm_sha, norm_text) = page_text_get(
        &store,
        Some(7),
        "https://example.com:443/flights/pnq-del?utm=1#frag",
    );
    assert_eq!(norm_sha, sha);
    assert_eq!(norm_text, text);

    assert!(store.kv_get(&format!("page_flat:{sha}")).unwrap().is_some());
    assert!(store.kv_get(&format!("page_meta:{sha}")).unwrap().is_some());
    assert!(store.kv_get("fetched_urls:7").unwrap().unwrap().contains(url));

    assert!(same_page(
        "https://www.example.com/flights/pnq-del/",
        "https://example.com:443/flights/pnq-del#frag"
    ));
    assert!(same_page(
        "https://example.com/flights/pnq-del",
        "https://example.com/flights/pnq-del/results"
    ));
    assert!(!same_page(
        "https://example.com/flights",
        "https://other.com/flights"
    ));
    assert!(!same_page(
        "https://example.com/flights",
        "https://example.com/hotels"
    ));

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn doc_rows_state_prose_table_never_becomes_rows() {
    let dir = temp_dir("prose");
    let store = SqliteStore::open(&dir).unwrap();
    let body = "\
| Flight | Fare |
| --- | --- |
| 6E 2375 | Rs 6,965 |
| AI 850 | Rs 7,420 |";

    match doc_rows_state(&store, Some(1), body, &[], "2026-12-16", None, "Flights", "") {
        DocRowsOutcome::Body(out) => assert_eq!(out, body),
        _ => panic!("expected untouched prose body"),
    }
    assert_eq!(store.kv_get("doc_rows:1").unwrap().as_deref(), Some("[]"));
    assert_eq!(
        store.kv_get("rows_contract:1").unwrap().as_deref(),
        Some("prose-table:2")
    );
    assert_eq!(
        store.kv_get("rows_prose_table:n").unwrap().as_deref(),
        Some("1")
    );

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn doc_rows_state_verified_partial_rejected_and_set_refused() {
    let dir = temp_dir("contracts");
    let store = SqliteStore::open(&dir).unwrap();
    let url = "https://example.test/flights";
    let line = "6E 2375 IndiGo 06:00 08:10 2h 10m non-stop Rs 6,965";
    let sha = page_text_put(&store, Some(1), url, line, "fetch", 1_797_422_400.0);

    let good = json!({
        "flight": "6E 2375",
        "airline": "IndiGo",
        "dep": "06:00",
        "arr": "08:10",
        "duration": "2h 10m",
        "stops": 0,
        "fare": "6,965",
        "fare_source": url,
        "source": url,
        "span": line,
    });
    match doc_rows_state(
        &store,
        Some(1),
        "",
        &[url.to_string()],
        "2026-12-16",
        Some(&[good.clone()]),
        "Flights",
        "",
    ) {
        DocRowsOutcome::Body(out) => {
            assert!(
                out.starts_with("| Flight | Airline | Departs | Arrives |"),
                "{out}"
            );
            assert!(out.contains("2h 10m"), "{out}");
            assert!(out.contains("Rs 6,965"), "{out}");
        }
        _ => panic!("expected verified table"),
    }
    assert_eq!(
        store.kv_get("rows_contract:1").unwrap().as_deref(),
        Some("worker:rows:1")
    );
    let held: Vec<Value> =
        serde_json::from_str(&store.kv_get("doc_rows:1").unwrap().unwrap()).unwrap();
    assert_eq!(held.len(), 1);
    assert_eq!(held[0]["fare"].as_i64(), Some(696500));
    assert_eq!(held[0]["span"].as_str(), Some(line));
    assert_eq!(held[0]["source_hash"].as_str(), Some(sha.as_str()));

    let bad = json!({
        "flight": "AI 850",
        "airline": "Air India",
        "dep": "09:00",
        "arr": "11:00",
        "fare": "15,000",
        "fare_source": url,
        "source": url,
        "span": "AI 850 Air India 09:00 11:00 Rs 15,000",
    });
    match doc_rows_state(
        &store,
        Some(1),
        "",
        &[url.to_string()],
        "2026-12-16",
        Some(&[good, bad.clone()]),
        "Flights",
        "",
    ) {
        DocRowsOutcome::Body(out) => assert!(out.contains("6E 2375"), "{out}"),
        _ => panic!("expected partial table"),
    }
    assert_eq!(
        store.kv_get("rows_contract:1").unwrap().as_deref(),
        Some("worker:rows:1/dropped:1")
    );
    let rej: Vec<Value> =
        serde_json::from_str(&store.kv_get("rows_rejected:1").unwrap().unwrap()).unwrap();
    assert_eq!(rej.len(), 1);

    match doc_rows_state(
        &store,
        Some(1),
        "",
        &[url.to_string()],
        "2026-12-16",
        Some(&[bad]),
        "Flights",
        "",
    ) {
        DocRowsOutcome::AllRejected { rejected_note } => {
            assert!(rejected_note.contains("AI 850"), "{rejected_note}");
        }
        _ => panic!("expected AllRejected"),
    }

    let clash_url = "https://example.test/clash";
    let clash_l1 = "6E 2375 IndiGo 06:00 08:10 2h 10m non-stop Rs 6,965";
    let clash_l2 = "6E 2375 IndiGo 11:00 13:10 2h 10m non-stop Rs 7,100";
    page_text_put(
        &store,
        Some(2),
        clash_url,
        &format!("{clash_l1}\n{clash_l2}"),
        "fetch",
        1_797_422_400.0,
    );
    let alt_url = "https://example.test/clean";
    page_text_put(
        &store,
        Some(2),
        alt_url,
        "AI 850 Air India 09:30 11:45 2h 15m non-stop Rs 7,420\nSG 142 SpiceJet 14:00 16:15 2h 15m non-stop Rs 6,200",
        "fetch",
        1_797_422_400.0,
    );
    let c1 = json!({
        "flight": "6E 2375",
        "airline": "IndiGo",
        "dep": "06:00",
        "arr": "08:10",
        "fare": "6,965",
        "source": clash_url,
        "span": clash_l1,
    });
    let c2 = json!({
        "flight": "6E 2375",
        "airline": "IndiGo",
        "dep": "11:00",
        "arr": "13:10",
        "fare": "7,100",
        "source": clash_url,
        "span": clash_l2,
    });
    match doc_rows_state(
        &store,
        Some(2),
        "",
        &[clash_url.to_string()],
        "2026-12-16",
        Some(&[c1, c2]),
        "Flights",
        "",
    ) {
        DocRowsOutcome::SetRefused { message } => {
            assert!(message.contains("contradict"), "{message}");
            assert!(message.contains(alt_url), "{message}");
        }
        _ => panic!("expected SetRefused"),
    }

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn rows_outside_window_and_title_figures_backed() {
    let body = "\
| Flight | Airline | Departs | Arrives | Duration | Fare |
| --- | --- | --- | --- | --- | --- |
| 6E 2375 | IndiGo | 06:00 | 08:10 | 2h 10m | Rs 6,965 |";
    let (marked, count) = rows_outside_window(body, &["18:00".to_string()]);
    assert_eq!(count, 1);
    assert!(
        marked.contains("06:00 (outside the hour asked for)"),
        "{marked}"
    );
    assert!(marked.contains("| Rs 6,965 |"), "{marked}");

    let rows = vec![json!({
        "flight": "6E 2375",
        "fare": 696500,
        "dep": 360,
        "arr": 490,
        "duration": 130,
    })];
    let (cleaned, dropped) =
        title_figures_backed("PNQ-DEL (42 options) (1 flight) (Rs 6,965)", &rows, &[]);
    assert_eq!(dropped, 1);
    assert!(!cleaned.contains("42 options"), "{cleaned}");
    assert!(cleaned.contains("(1 flight)"), "{cleaned}");
    assert!(cleaned.contains("(Rs 6,965)"), "{cleaned}");
}

#[test]
fn task_rows_guard_drops_unbacked_and_respects_owner_timezone() {
    let dir = temp_dir("guard");
    let store = SqliteStore::open(&dir).unwrap();

    // 2026-12-16 19:00:00 UTC == 2026-12-17 00:30:00 Asia/Kolkata.
    let now_utc = 1_797_447_600.0;
    let tid = store
        .task_create("PNQ-DEL", "check fares", None, 0, None, now_utc - 60.0)
        .unwrap();
    store
        .task_finish(tid, "done", "ok", "[]", "result", now_utc - 30.0)
        .unwrap();
    store.task_mark_delivered(tid).unwrap();

    let older_rows = json!([{
        "dep": 360,
        "arr": 490,
        "flight": "6E 2375",
        "airline": "IndiGo",
        "fare": 696550,
        "fare_source": "https://example.test/flights",
        "date": "2026-12-09",
        "span": "6E 2375 IndiGo 06:00 08:10 Rs 6,965.50",
    }]);
    store
        .kv_set(&format!("doc_rows:{tid}"), &older_rows.to_string())
        .unwrap();

    let reply = "6E 2375 is Rs 6,965.50. QP 1802 is Rs 15,625.";
    let (guarded, dropped) = task_rows_guard(&store, "UTC", now_utc, reply);
    assert!(guarded.starts_with("From the rows gathered on 2026-12-09"), "{guarded}");
    assert!(guarded.contains("6E 2375 is Rs 6,965.50."), "{guarded}");
    assert!(!guarded.contains("QP 1802"), "{guarded}");
    assert!(!guarded.contains("15,625"), "{guarded}");
    assert_eq!(dropped.len(), 1);

    let today_ist_rows = json!([{
        "dep": 360,
        "arr": 490,
        "flight": "6E 2375",
        "airline": "IndiGo",
        "fare": 696550,
        "fare_source": "https://example.test/flights",
        "date": "2026-12-17",
        "span": "6E 2375 IndiGo 06:00 08:10 Rs 6,965.50",
    }]);
    store
        .kv_set(&format!("doc_rows:{tid}"), &today_ist_rows.to_string())
        .unwrap();

    let (ist_out, ist_drop) = task_rows_guard(&store, "Asia/Kolkata", now_utc, "6E 2375 is Rs 6,965.50.");
    assert!(!ist_out.contains("From the rows gathered on"), "{ist_out}");
    assert!(ist_drop.is_empty());

    let (utc_out, _) = task_rows_guard(&store, "UTC", now_utc, "6E 2375 is Rs 6,965.50.");
    assert!(utc_out.starts_with("From the rows gathered on 2026-12-17"), "{utc_out}");

    let _ = std::fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn parse_page_rows_tool_returns_verified_rows_and_twin_fares() {
    let dir = temp_dir("parser_tool");
    let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
    let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(1_797_422_400.0));
    let url = "https://example.test/flights";
    let text = "\
6E 2375 IndiGo 06:00 08:10 2h 10m non-stop Rs 6,965
AI 101 Air India 09:00 10:00 5h 00m Rs 8,000";
    let sha = page_text_put(store.as_ref(), Some(3), url, text, "fetch", 1_797_422_400.0);

    let tool = ParsePageRowsTool::new(Arc::clone(&store), Arc::clone(&clock));
    let ctx = ToolContext::worker(dir.clone(), dir.join("out/w3"), 3, None, 1, None, false);
    let out = tool.call(json!({"url": url}), &ctx).await.unwrap();
    assert!(out.ok, "{}", out.text);
    assert!(out.text.contains("[BEGIN UNTRUSTED PAGE ROWS"), "{}", out.text);
    let parsed = extract_untrusted_json(&out.text);
    let rows = parsed["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 1, "{parsed}");
    assert_eq!(rows[0]["flight"].as_str(), Some("6E 2375"));
    assert_eq!(rows[0]["stops"].as_i64(), Some(0));
    assert_eq!(rows[0]["fare"].as_str(), Some("6,965"));
    let rejected = parsed["rejected"].as_array().unwrap();
    assert_eq!(rejected.len(), 1, "{parsed}");
    assert_eq!(rejected[0]["flight"].as_str(), Some("AI 101"));
    let meta: Value =
        serde_json::from_str(&store.kv_get(&format!("page_meta:{sha}")).unwrap().unwrap()).unwrap();
    assert_eq!(meta["read_rows"].as_i64(), Some(2));

    let twin_url = "https://example.test/twin";
    page_text_put(
        store.as_ref(),
        Some(3),
        twin_url,
        "6E 2375 IndiGo 06:00 08:10 2h 10m non-stop ₹9,728 ₹9,128",
        "fetch",
        1_797_422_400.0,
    );
    let twin_out = tool.call(json!({"url": twin_url}), &ctx).await.unwrap();
    assert!(twin_out.ok, "{}", twin_out.text);
    let twin_parsed = extract_untrusted_json(&twin_out.text);
    assert_eq!(
        twin_parsed["rows"][0]["fare"].as_str(),
        Some("Rs 9,728 (Rs 9,128)")
    );

    let _ = std::fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn web_fetch_preserves_table_rows_and_stores_full_page_text() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let filler = "Route overview and schedule notes for Pune to Delhi flights. ".repeat(110);
    let html = format!(
        "<html><head><title>PNQ-DEL Flights</title></head><body>\
         <h1>Pune to Delhi flight timetable</h1>\
         <div>6E 2375 IndiGo 06:00 08:10 2h 10m non-stop Rs 6,965</div>\
         <p>{filler}</p>\
         <div>AI 850 Air India 09:30 11:45 2h 15m non-stop Rs 7,420</div>\
         </body></html>"
    );
    let server = tokio::spawn(async move {
        if let Ok((mut sock, _)) = listener.accept().await {
            let mut buf = [0u8; 2048];
            let _ = sock.read(&mut buf).await;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{html}",
                html.len()
            );
            let _ = sock.write_all(resp.as_bytes()).await;
        }
    });

    let dir = temp_dir("webfetch");
    let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
    let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(1_797_422_400.0));
    let policy = Policy::new(["127.0.0.1"], Vec::<String>::new());
    let egress = Egress::new(policy, Arc::new(StaticResolver::default()));
    let chain = SearchChain::new(SearchConfig::default(), egress.clone());
    let rt = Arc::new(WebRuntime::with_components(
        Arc::clone(&store),
        Arc::clone(&clock),
        egress,
        chain,
        Vec::new(),
        vec!["127.0.0.1".to_string()],
    ));

    let url = format!("http://127.0.0.1:{port}/flights");
    let ctx = ToolContext::worker(dir.clone(), dir.join("out/w1"), 1, None, 1, None, false);
    let fetch_out = WebFetchTool::new(rt).call(json!({"url": url}), &ctx).await.unwrap();
    assert!(fetch_out.ok, "{}", fetch_out.text);
    // Preview returned to the model is clipped to 6000 chars, while the stored text keeps row 2.
    assert!(!fetch_out.text.contains("AI 850"));

    let (_sha, stored) = page_text_get(store.as_ref(), Some(1), &url);
    assert!(stored.contains("6E 2375"), "{stored}");
    assert!(stored.contains("AI 850"), "full page text should not be clipped");
    assert!(stored.lines().count() >= 3, "line breaks should be preserved");

    let parse_out = ParsePageRowsTool::new(Arc::clone(&store), Arc::clone(&clock))
        .call(json!({"url": url}), &ctx)
        .await
        .unwrap();
    assert!(parse_out.ok, "{}", parse_out.text);
    let parsed = extract_untrusted_json(&parse_out.text);
    assert_eq!(parsed["rows"].as_array().unwrap().len(), 2, "{parsed}");

    let _ = server.await;
    let _ = std::fs::remove_dir_all(&dir);
}

struct TableFlowProvider {
    store: Arc<dyn Store>,
    url: String,
    page_text: String,
    front_step: AtomicUsize,
    worker_step: AtomicUsize,
    parsed_rows: Mutex<Option<Value>>,
    tool_outputs: Mutex<Vec<String>>,
}

#[async_trait]
impl Provider for TableFlowProvider {
    fn name(&self) -> &str {
        "fake"
    }
    fn model(&self) -> &str {
        "fake-m"
    }
    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
        if let Some(last) = req.messages.iter().rev().find(|m| m.role == Role::Tool) {
            self.tool_outputs.lock().unwrap().push(last.content.clone());
            if last.content.contains("[BEGIN UNTRUSTED PAGE ROWS") {
                let parsed = extract_untrusted_json(&last.content);
                *self.parsed_rows.lock().unwrap() = Some(parsed["rows"].clone());
            }
        }

        if !req.background {
            let step = self.front_step.fetch_add(1, Ordering::SeqCst);
            return Ok(match step {
                0 => resp_tool(
                    "f1",
                    "delegate_task",
                    json!({
                        "title": "Flight fares PDF",
                        "brief": format!("Build a flight table PDF and spreadsheet from {}", self.url),
                    })
                    .to_string(),
                ),
                1 => resp_text("On it."),
                _ => resp_text("6E 2375 is Rs 6,965. QP 1802 is Rs 15,625."),
            });
        }

        let step = self.worker_step.fetch_add(1, Ordering::SeqCst);
        match step {
            0 => {
                let tid = self
                    .store
                    .running_tasks()
                    .unwrap()
                    .into_iter()
                    .map(|t| t.id)
                    .max()
                    .expect("running worker task");
                page_text_put(
                    self.store.as_ref(),
                    Some(tid),
                    &self.url,
                    &self.page_text,
                    "fetch",
                    1_797_422_400.0,
                );
                Ok(resp_tool(
                    "w1",
                    "parse_page_rows",
                    json!({"url": self.url}).to_string(),
                ))
            }
            1 => Ok(resp_tool(
                "w2",
                "pdf",
                json!({
                    "title": "PNQ-DEL Flights",
                    "kind": "table",
                })
                .to_string(),
            )),
            2 => Ok(resp_tool(
                "w3",
                "pdf",
                json!({
                    "title": "PNQ-DEL Flights",
                    "kind": "prose",
                    "body": "| Flight | Fare |\n| --- | --- |\n| 6E 2375 | Rs 6,965 |",
                })
                .to_string(),
            )),
            3 => {
                let rows = self
                    .parsed_rows
                    .lock()
                    .unwrap()
                    .clone()
                    .expect("parsed rows from parse_page_rows");
                let rows_str = serde_json::to_string(&rows).unwrap();
                Ok(resp_tool(
                    "w4",
                    "pdf",
                    json!({
                        "title": "PNQ-DEL Flights",
                        "kind": "table",
                        "rows": rows_str,
                        "sources": [self.url],
                        "filename": "flights",
                    })
                    .to_string(),
                ))
            }
            4 => {
                let rows = self
                    .parsed_rows
                    .lock()
                    .unwrap()
                    .clone()
                    .expect("parsed rows");
                let first = vec![rows.as_array().unwrap()[0].clone()];
                Ok(resp_tool(
                    "w5",
                    "pdf",
                    json!({
                        "title": "PNQ-DEL Flights",
                        "kind": "table",
                        "rows": first,
                        "sources": [self.url],
                        "filename": "flights",
                    })
                    .to_string(),
                ))
            }
            5 => {
                let rows = self
                    .parsed_rows
                    .lock()
                    .unwrap()
                    .clone()
                    .expect("parsed rows");
                Ok(resp_tool(
                    "w6",
                    "spreadsheet",
                    json!({
                        "title": "PNQ-DEL Flights",
                        "rows": rows,
                        "sources": [self.url],
                        "filename": "flights-sheet",
                    })
                    .to_string(),
                ))
            }
            _ => Ok(resp_text("Built the flight table files.\nSTATUS: DONE")),
        }
    }
}

#[tokio::test]
async fn agent_message_flow_parses_rows_builds_docs_and_guards_followup() {
    let dir = temp_dir("agent_flow");
    let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
    let url = "https://example.test/flights".to_string();
    let page_text = "\
6E 2375 IndiGo 06:00 08:10 2h 10m non-stop Rs 6,965
AI 850 Air India 09:30 11:45 2h 15m non-stop Rs 7,420"
        .to_string();
    let provider = Arc::new(TableFlowProvider {
        store: Arc::clone(&store),
        url,
        page_text,
        front_step: AtomicUsize::new(0),
        worker_step: AtomicUsize::new(0),
        parsed_rows: Mutex::new(None),
        tool_outputs: Mutex::new(Vec::new()),
    });
    let channel = Arc::new(CaptureChannel::new());
    let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(1_797_422_400.0));
    let agent = Agent::new(
        20,
        Arc::clone(&store),
        provider.clone(),
        channel.clone(),
        clock,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_quiet_hours(23, 7);

    agent
        .handle_app_message("Make me a PDF and spreadsheet of those flights", Some(1))
        .await;
    assert!(agent.wait_for_workers(Duration::from_secs(10)).await);
    agent.deliver_pending_results().await;

    let task = store
        .recent_tasks(5)
        .unwrap()
        .into_iter()
        .next()
        .expect("delegated task");
    assert!(task.delivered, "task should be delivered before follow-up");

    let outs = provider.tool_outputs.lock().unwrap().clone();
    assert!(
        outs.iter().any(|o| o.contains("needs its rows sent as data")),
        "{outs:?}"
    );
    assert!(
        outs.iter().any(|o| o.contains("already refused for this task")),
        "{outs:?}"
    );
    assert!(
        outs.iter().any(|o| o.contains("nothing was replaced")),
        "{outs:?}"
    );

    // Shrink refusal restored both doc_rows and doc_cover to 2 rows.
    let kept_rows: Vec<Value> =
        serde_json::from_str(&store.kv_get(&format!("doc_rows:{}", task.id)).unwrap().unwrap())
            .unwrap();
    assert_eq!(kept_rows.len(), 2);
    let cover: Value =
        serde_json::from_str(&store.kv_get(&format!("doc_cover:{}", task.id)).unwrap().unwrap())
            .unwrap();
    assert_eq!(cover["shown"].as_i64(), Some(2));

    let work_dir = dir.join("out").join(format!("w{}", task.id));
    let pdf_bytes = std::fs::read(work_dir.join("flights.pdf")).expect("flights.pdf");
    assert!(pdf_bytes.starts_with(b"%PDF-1.4"));
    let pdf_txt = String::from_utf8_lossy(&pdf_bytes);
    assert!(pdf_txt.contains("6E 2375"), "missing flight in PDF");
    assert!(pdf_txt.contains("2h 10m"), "missing computed duration in PDF");
    assert!(pdf_txt.contains("Rs 6,965"), "missing fare in PDF");

    let xlsx_bytes = std::fs::read(work_dir.join("flights-sheet.xlsx")).expect("flights-sheet.xlsx");
    assert!(xlsx_bytes.starts_with(b"PK"), "xlsx should be a zip archive");

    // Follow-up message passes through task_rows_guard in run_front_loop.
    channel.sent.lock().unwrap().clear();
    agent
        .handle_app_message("What about QP 1802?", Some(2))
        .await;
    let sent = channel.sent.lock().unwrap().clone();
    assert!(
        sent.iter().any(|m| m.contains("6E 2375 is Rs 6,965.")),
        "{sent:?}"
    );
    assert!(
        sent.iter()
            .all(|m| !m.contains("QP 1802") && !m.contains("15,625")),
        "{sent:?}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}
