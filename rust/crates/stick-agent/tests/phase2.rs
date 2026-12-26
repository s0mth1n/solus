//! Phase 2 behavioral test suite driving every Conversation, Delegation,
//! Outcomes, and instant stop/pause rule in `docs/VISION.md` through a real
//! loopback fake Telegram Bot API (`STICK_TG_API`), SQLite store, and a
//! deterministic fake model (with `Notify` gates for concurrent workers).

use async_trait::async_trait;
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_agent::Agent;
use stick_core::env::MapEnv;
use stick_core::signals::new_soft_interrupt_queue;
use stick_core::{
    AccessMode, Channel, ChatRequest, ChatResponse, Config, FakeClock, InboundEvent, InboundKind,
    InterruptSignal, Provider, ProviderError, Store, Tool, ToolCall, ToolContext, ToolError,
    ToolOutput, ToolSpec,
};
use stick_core::types::ToolCallFunction;
use stick_store::SqliteStore;
use stick_telegram::TelegramClient;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

static DIR_SEQ: AtomicU64 = AtomicU64::new(1000);
const OWNER: i64 = 424242;

struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let id = DIR_SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-p2-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        Self(p)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

async fn read_http_request(sock: &mut TcpStream) -> Option<(String, String)> {
    let mut buf = Vec::with_capacity(4096);
    let mut tmp = [0u8; 4096];
    let header_end = loop {
        let n = sock.read(&mut tmp).await.ok()?;
        if n == 0 {
            return None;
        }
        buf.extend_from_slice(&tmp[..n]);
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break pos + 4;
        }
    };
    let head = String::from_utf8_lossy(&buf[..header_end]).to_string();
    let path = head
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .unwrap_or("")
        .to_string();
    let content_len = head
        .lines()
        .find_map(|line| {
            let (k, v) = line.split_once(':')?;
            if k.eq_ignore_ascii_case("content-length") {
                v.trim().parse::<usize>().ok()
            } else {
                None
            }
        })
        .unwrap_or(0);
    while buf.len() < header_end + content_len {
        let n = sock.read(&mut tmp).await.ok()?;
        if n == 0 {
            break;
        }
        buf.extend_from_slice(&tmp[..n]);
    }
    let body = String::from_utf8_lossy(&buf[header_end..(header_end + content_len).min(buf.len())])
        .to_string();
    Some((path, body))
}

async fn write_json(sock: &mut TcpStream, status: u16, body: &Value) {
    let encoded = body.to_string();
    let resp = format!(
        "HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{encoded}",
        encoded.len()
    );
    let _ = sock.write_all(resp.as_bytes()).await;
}

#[derive(Default)]
struct FakeTelegramState {
    sent_messages: Vec<Value>,
    commands_set: Vec<Value>,
    callbacks_answered: Vec<Value>,
    next_mid: i64,
}

impl FakeTelegramState {
    fn texts(&self) -> Vec<String> {
        self.sent_messages
            .iter()
            .filter_map(|m| m.get("text").and_then(Value::as_str).map(ToString::to_string))
            .collect()
    }
}

async fn spawn_fake_telegram() -> (String, Arc<Mutex<FakeTelegramState>>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let state = Arc::new(Mutex::new(FakeTelegramState {
        next_mid: 1,
        ..Default::default()
    }));
    let st_c = Arc::clone(&state);
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            let st_c = Arc::clone(&st_c);
            tokio::spawn(async move {
                let Some((path, raw_body)) = read_http_request(&mut sock).await else {
                    return;
                };
                let body: Value = serde_json::from_str(&raw_body).unwrap_or(Value::Null);
                let method = path.rsplit('/').next().unwrap_or("");
                let resp = {
                    let mut st = st_c.lock().unwrap();
                    match method {
                        "getMe" => json!({"ok": true, "result": {"id": 999, "is_bot": true, "username": "stick_p2_bot"}}),
                        "setMyCommands" => {
                            st.commands_set.push(body);
                            json!({"ok": true, "result": true})
                        }
                        "sendMessage" => {
                            st.next_mid += 1;
                            let mid = st.next_mid;
                            st.sent_messages.push(body);
                            json!({"ok": true, "result": {"message_id": mid}})
                        }
                        "answerCallbackQuery" => {
                            st.callbacks_answered.push(body);
                            json!({"ok": true, "result": true})
                        }
                        _ => json!({"ok": false, "error_code": 404, "description": "unknown method"}),
                    }
                };
                write_json(&mut sock, 200, &resp).await;
            });
        }
    });
    (format!("http://{addr}"), state)
}

type HandlerFn = Arc<dyn Fn(ChatRequest) -> ScriptAction + Send + Sync>;

enum ScriptAction {
    Reply(ChatResponse),
    #[allow(dead_code)]
    Err(ProviderError),
    Hold {
        gate: InterruptSignal,
        started: InterruptSignal,
        then: ChatResponse,
    },
}

struct FakeProvider {
    requests: Arc<Mutex<Vec<ChatRequest>>>,
    queue: Arc<Mutex<VecDeque<ScriptAction>>>,
    handler: Option<HandlerFn>,
}

impl FakeProvider {
    fn scripted(actions: Vec<ScriptAction>) -> Self {
        Self {
            requests: Arc::new(Mutex::new(Vec::new())),
            queue: Arc::new(Mutex::new(VecDeque::from(actions))),
            handler: None,
        }
    }

    fn with_handler(f: impl Fn(ChatRequest) -> ScriptAction + Send + Sync + 'static) -> Self {
        Self {
            requests: Arc::new(Mutex::new(Vec::new())),
            queue: Arc::new(Mutex::new(VecDeque::new())),
            handler: Some(Arc::new(f)),
        }
    }

    fn requests(&self) -> Vec<ChatRequest> {
        self.requests.lock().unwrap().clone()
    }
}

#[async_trait]
impl Provider for FakeProvider {
    fn name(&self) -> &str {
        "fake"
    }

    fn model(&self) -> &str {
        "fake-1"
    }

    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
        self.requests.lock().unwrap().push(req.clone());
        let action = if let Some(h) = &self.handler {
            h(req.clone())
        } else {
            self.queue
                .lock()
                .unwrap()
                .pop_front()
                .unwrap_or_else(|| ScriptAction::Reply(text_resp("script exhausted")))
        };
        match action {
            ScriptAction::Reply(r) => Ok(r),
            ScriptAction::Err(e) => Err(e),
            ScriptAction::Hold { gate, started, then } => {
                started.fire();
                gate.notified().await;
                Ok(then)
            }
        }
    }
}

fn text_resp(content: impl Into<String>) -> ChatResponse {
    ChatResponse {
        content: content.into(),
        tool_calls: Vec::new(),
        provider: "fake".to_string(),
        model: "fake-1".to_string(),
        ..Default::default()
    }
}

fn call_resp(calls: Vec<(&str, &str, Value)>) -> ChatResponse {
    ChatResponse {
        content: String::new(),
        tool_calls: calls
            .into_iter()
            .map(|(id, name, args)| ToolCall {
                id: id.to_string(),
                kind: "function".to_string(),
                function: ToolCallFunction {
                    name: name.to_string(),
                    arguments: args.to_string(),
                },
            })
            .collect(),
        provider: "fake".to_string(),
        model: "fake-1".to_string(),
        ..Default::default()
    }
}

fn msg(mid: i64, text: &str) -> InboundEvent {
    InboundEvent {
        update_id: mid,
        kind: InboundKind::Message,
        message_id: Some(mid),
        chat_id: OWNER,
        chat_type: "private".to_string(),
        chat_title: String::new(),
        from_id: OWNER,
        from_name: "Owner".to_string(),
        text: text.to_string(),
        edited: false,
        thread_id: None,
        reply_to_mid: None,
        reply_to_bot: false,
        forwarded_from: None,
        forwarded_kind: None,
        mentioned: false,
        ts: Some(1_700_000_000.0),
        attachment: None,
    }
}

fn cb_event(cb_id: &str, data: &str) -> InboundEvent {
    InboundEvent {
        update_id: 9000,
        kind: InboundKind::Callback {
            callback_id: cb_id.to_string(),
            data: data.to_string(),
        },
        message_id: Some(9000),
        chat_id: OWNER,
        chat_type: "private".to_string(),
        chat_title: String::new(),
        from_id: OWNER,
        from_name: "Owner".to_string(),
        text: String::new(),
        edited: false,
        thread_id: None,
        reply_to_mid: None,
        reply_to_bot: false,
        forwarded_from: None,
        forwarded_kind: None,
        mentioned: false,
        ts: Some(1_700_000_000.0),
        attachment: None,
    }
}

fn is_judge_req(req: &ChatRequest) -> bool {
    req.messages
        .iter()
        .any(|m| m.content.contains("Is he AMENDING that task"))
}

fn is_worker_req(req: &ChatRequest) -> bool {
    req.background
}

async fn make_harness(
    label: &str,
    provider: Arc<FakeProvider>,
) -> (TempDir, Arc<dyn Store>, Arc<Mutex<FakeTelegramState>>, Agent) {
    let dir = TempDir::new(label);
    let (tg_url, tg_state) = spawn_fake_telegram().await;
    let yaml = format!(
        r#"
telegram:
  enabled: true
  token_env: STICK_TG_TOKEN
  allowed_users: [{OWNER}]
paths:
  data: {}
providers:
  - name: fake
    base_url: http://127.0.0.1:9/v1
    api_key_env: KEY_FAKE
    model: fake-1
    timeout: 10
"#,
        dir.path().display()
    );
    let env = MapEnv::from_pairs([
        ("STICK_TG_API", tg_url.as_str()),
        ("STICK_TG_TOKEN", "123456:FAKE_TOKEN"),
        ("KEY_FAKE", "sk-fake-123456"),
    ]);
    let cfg = Config::parse_str(&yaml, false, &env).unwrap();
    let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&cfg.data_dir).unwrap());
    let clock = Arc::new(FakeClock::new(1_700_000_000.0));
    let channel = Arc::new(
        TelegramClient::from_config(&cfg, Arc::clone(&store), clock.clone(), &env).unwrap(),
    );
    channel.setup().await.unwrap();
    let agent = Agent::new(
        cfg.history_messages,
        Arc::clone(&store),
        provider,
        channel,
        clock,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    );
    (dir, store, tg_state, agent)
}

#[tokio::test]
async fn test_v02_v10_no_commands_and_what_can_you_do() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        ScriptAction::Reply(text_resp("Nothing is running.")),
        ScriptAction::Reply(text_resp("Welcome.")),
    ]));
    let (_dir, _store, tg, agent) = make_harness("nocmds", Arc::clone(&provider)).await;

    // Telegram menu has only start and help.
    let cmds = tg.lock().unwrap().commands_set[0]["commands"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| c["command"].as_str().unwrap().to_string())
        .collect::<Vec<_>>();
    assert_eq!(cmds, vec!["start", "help"]);

    // /help answers in plain words, zero slashes, zero model calls.
    agent.process_batch(vec![msg(1, "/help")]).await;
    assert_eq!(provider.requests().len(), 0);
    let help = tg.lock().unwrap().texts()[0].clone();
    assert!(!help.contains('/'), "help must list no commands: {help:?}");
    assert!(help.to_ascii_lowercase().contains("plain words"));

    // "What can you do?" gets plain lines of what to ask for, zero slashes, zero model calls.
    agent.process_batch(vec![msg(2, "What can you do?")]).await;
    assert_eq!(provider.requests().len(), 0);
    let cap = tg.lock().unwrap().texts()[1].clone();
    assert!(!cap.contains('/'), "capability reply must list no commands: {cap:?}");
    assert!(cap.lines().count() >= 2);

    // /tasks strips slash before reaching the model.
    agent.process_batch(vec![msg(3, "/tasks")]).await;
    // /start keeps its slash.
    agent.process_batch(vec![msg(4, "/start")]).await;

    let reqs = provider.requests();
    assert_eq!(reqs.len(), 2);
    let r0_user = reqs[0].messages.iter().rev().find(|m| m.role == stick_core::Role::User).unwrap();
    assert_eq!(r0_user.content, "tasks");
    let r1_user = reqs[1].messages.iter().rev().find(|m| m.role == stick_core::Role::User).unwrap();
    assert_eq!(r1_user.content, "/start");
}

#[tokio::test]
async fn test_v91_slash_words_are_plain_text_not_commands() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        ScriptAction::Reply(text_resp("Saved 3 rows to summary.md.")),
        ScriptAction::Reply(text_resp("Saved 3 rows to summary.md.")),
        ScriptAction::Reply(text_resp("Saved 3 rows to summary.md.")),
        ScriptAction::Reply(text_resp("Saved 3 rows to summary.md.")),
    ]));
    let (_dir, _store, _tg, agent) = make_harness("slashplain", Arc::clone(&provider)).await;

    // None of these are commands: every leading slash is just dropped and the
    // words reach the model as an ordinary message.
    agent.process_batch(vec![msg(1, "/deploy now")]).await;
    agent.process_batch(vec![msg(2, "/new chat")]).await;
    agent.process_batch(vec![msg(3, "/profile work")]).await;
    agent.process_batch(vec![msg(4, "/model fast")]).await;

    let reqs = provider.requests();
    assert_eq!(reqs.len(), 4);
    let seen: Vec<String> = reqs
        .iter()
        .map(|r| {
            r.messages
                .iter()
                .rev()
                .find(|m| m.role == stick_core::Role::User)
                .unwrap()
                .content
                .clone()
        })
        .collect();
    assert_eq!(
        seen,
        vec!["deploy now", "new chat", "profile work", "model fast"]
    );
}

#[tokio::test]
async fn test_v12_v13_v14_empty_done_and_promise_bounce_once_then_fallback() {
    // 1) Bare "Done" bounces once and accepts the real figure reply.
    // 2) Promise "I will check that right away." bounces once; 2nd is bare "on it"
    //    -> NOT bounced a second time, replaced with honest stopped line.
    // 3) Worker calls a tool, returns empty twice -> bounces once, then replaces
    //    with last tool outcome (V14) and records empty_bounce:<tid>.
    let provider = Arc::new(FakeProvider::scripted(vec![
        // Turn 1: front bare "Done" -> bounce -> real answer.
        ScriptAction::Reply(text_resp("Done")),
        ScriptAction::Reply(text_resp("Saved 3 rows to summary.md.")),
        // Turn 2: front promise -> bounce -> still bare "on it" -> fallback.
        ScriptAction::Reply(text_resp("I will check that right away.")),
        ScriptAction::Reply(text_resp("on it")),
        // Worker: writes notes.md, then returns empty twice.
        ScriptAction::Reply(call_resp(vec![(
            "c1",
            "write_file",
            json!({"path": "notes.md", "content": "draft data"}),
        )])),
        ScriptAction::Reply(text_resp("")),
        ScriptAction::Reply(text_resp("")),
    ]));
    let (_dir, store, tg, agent) = make_harness("bounce", Arc::clone(&provider)).await;

    agent.process_batch(vec![msg(1, "summarize the sheet")]).await;
    agent.process_batch(vec![msg(2, "check the backup")]).await;

    let texts = tg.lock().unwrap().texts();
    assert_eq!(texts[0], "Saved 3 rows to summary.md.");
    assert!(
        texts[1].to_ascii_lowercase().contains("could not produce a usable answer"),
        "expected bounce fallback, got {:?}",
        texts[1]
    );
    assert_eq!(provider.requests().len(), 4, "each short reply bounces exactly once");

    let tid = agent
        .delegate_task_direct("Draft notes", "write notes.md", Some(3), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(
        store.kv_get(&format!("empty_bounce:{tid}")).unwrap().as_deref(),
        Some("1")
    );
    let texts = tg.lock().unwrap().texts();
    let wreply = &texts[2];
    assert!(
        wreply.contains("write_file") && wreply.contains("Saved notes.md"),
        "expected last tool outcome in stopped line, got {wreply:?}"
    );
}

#[tokio::test]
async fn test_v15_v16_clarifying_question_verbatim_and_long_prose_not_bounced() {
    let question = "Which date do you want, the 14th or the 21st?";
    let long_prose = "When comparing these options, the right approach depends heavily on how your workflow evolves over time, because simplicity early on reduces maintenance burden while keeping every alternative clearly documented for future reference and review across projects.";
    assert!(long_prose.split_whitespace().count() > 30);

    let provider = Arc::new(FakeProvider::scripted(vec![
        ScriptAction::Reply(text_resp(question)),
        ScriptAction::Reply(text_resp(long_prose)),
    ]));
    let (_dir, store, tg, agent) = make_harness("q_prose", Arc::clone(&provider)).await;

    let t1 = agent
        .delegate_task_direct("Book scan", "book a scan next week", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store.task_get(t1).unwrap().unwrap().result_kind, "question");
    assert!(store.kv_get(&format!("empty_bounce:{t1}")).unwrap().is_none());

    let t2 = agent
        .delegate_task_direct("Explain options", "explain the options", Some(2), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert!(store.kv_get(&format!("empty_bounce:{t2}")).unwrap().is_none());

    let texts = tg.lock().unwrap().texts();
    assert_eq!(texts.len(), 2);
    assert_eq!(texts[0], question);
    assert_eq!(texts[1], long_prose);
    assert_eq!(provider.requests().len(), 2, "neither question nor long prose may bounce");
}

#[tokio::test]
async fn test_v17_doc_followup_answered_from_delivered_document() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        // Worker writes and registers invoice.md.
        ScriptAction::Reply(call_resp(vec![(
            "w1",
            "write_file",
            json!({"path": "invoice.md", "content": "Invoice INV-4471 total is 412.50 pounds, due 2026-12-30."}),
        )])),
        ScriptAction::Reply(call_resp(vec![(
            "w2",
            "file_done",
            json!({"path": "invoice.md"}),
        )])),
        ScriptAction::Reply(text_resp("Prepared invoice.md with total 412.50 pounds.\nSTATUS: DONE")),
        // Follow-up front turn answers from the injected document passage.
        ScriptAction::Reply(text_resp("The total in invoice.md is 412.50 pounds, due 2026-12-30.")),
    ]));
    let (_dir, _store, tg, agent) = make_harness("docfollowup", Arc::clone(&provider)).await;

    agent
        .delegate_task_direct("Invoice memo", "save invoice.md", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);

    agent
        .process_batch(vec![msg(2, "What is the total in the doc you just sent?")])
        .await;

    let last_req = provider.requests().last().unwrap().clone();
    assert!(
        last_req
            .messages
            .iter()
            .any(|m| m.content.contains("412.50") && m.content.contains("invoice.md")),
        "expected delivered document passages in prompt: {:?}",
        last_req.messages
    );
    let reply = tg.lock().unwrap().texts().last().unwrap().clone();
    assert!(reply.contains("412.50"));
}

#[tokio::test]
async fn test_v18_v19_v20_v21_v22_parallel_workers_ack_status_and_one_delivery() {
    let gate = InterruptSignal::new();
    let started_count = Arc::new(AtomicUsize::new(0));
    let both_started = InterruptSignal::new();
    let gate_c = gate.clone();
    let sc_c = Arc::clone(&started_count);
    let bs_c = both_started.clone();

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        if is_worker_req(&req) {
            let prompt = req
                .messages
                .iter()
                .find(|m| m.role == stick_core::Role::User)
                .map(|m| m.content.clone())
                .unwrap_or_default();
            let s = InterruptSignal::new();
            let sc = Arc::clone(&sc_c);
            let bs = bs_c.clone();
            let n = sc.fetch_add(1, Ordering::SeqCst) + 1;
            if n == 2 {
                bs.fire();
            }
            let reply = if prompt.contains("Desk") {
                "Desk comparison done: pick FlexiSpot at $399.\nSTATUS: DONE"
            } else {
                "Goa plan done: 3 days total cost 18000 INR.\nSTATUS: DONE"
            };
            return ScriptAction::Hold {
                gate: gate_c.clone(),
                started: s,
                then: text_resp(reply),
            };
        }
        if is_judge_req(&req) {
            return ScriptAction::Reply(text_resp("QUESTION"));
        }
        let last_user = req
            .messages
            .iter()
            .rev()
            .find(|m| m.role == stick_core::Role::User)
            .map(|m| m.content.clone())
            .unwrap_or_default();
        if last_user.contains("two plus two") {
            return ScriptAction::Reply(text_resp("4."));
        }
        let any_tool_msg = req.messages.iter().any(|m| m.role == stick_core::Role::Tool);
        if !any_tool_msg {
            return ScriptAction::Reply(call_resp(vec![
                (
                    "d1",
                    "delegate_task",
                    json!({"title": "Desk price comparison", "brief": "compare desks"}),
                ),
                (
                    "d2",
                    "delegate_task",
                    json!({"title": "Goa trip plan", "brief": "plan 3 days in Goa"}),
                ),
            ]));
        }
        // Intentionally return empty so Agent enforces V20 worded ack naming both titles.
        ScriptAction::Reply(text_resp(""))
    }));

    let (_dir, _store, tg, agent) = make_harness("parallel", Arc::clone(&provider)).await;

    // Front turn returns immediately without blocking on either worker (V19).
    agent
        .process_batch(vec![msg(1, "compare desks and plan a goa trip")])
        .await;

    // Wait until both workers are genuinely inside their model call.
    tokio::time::timeout(Duration::from_secs(5), both_started.notified())
        .await
        .expect("both workers must run concurrently");

    // Immediate worded acknowledgement naming both jobs (V20).
    let ack = tg.lock().unwrap().texts()[0].clone();
    assert!(
        ack.contains("Desk price comparison") && ack.contains("Goa trip plan"),
        "handoff ack must name both tasks: {ack:?}"
    );

    // Status lists both jobs by name, one line each (V21), zero model calls.
    let before_status = provider.requests().len();
    agent.process_batch(vec![msg(2, "what's running?")]).await;
    assert_eq!(provider.requests().len(), before_status);
    let status = tg.lock().unwrap().texts()[1].clone();
    let lines: Vec<&str> = status.lines().collect();
    assert_eq!(lines.len(), 2, "expected one line per job: {status:?}");
    assert!(status.contains("Desk price comparison"));
    assert!(status.contains("Goa trip plan"));
    assert!(!status.contains('#'), "must not leak internal ids: {status:?}");

    // Side question answered immediately while both workers stay running (V09).
    agent.process_batch(vec![msg(3, "what is two plus two?")]).await;
    assert_eq!(tg.lock().unwrap().texts()[2], "4.");
    assert_eq!(agent.active_worker_count(), 2);

    // Release both workers; results arrive automatically, strictly one per job (V22).
    gate.fire();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    let texts = tg.lock().unwrap().texts();
    assert_eq!(texts.len(), 5, "ack + status + side + 2 results: {texts:?}");
    assert!(texts.iter().filter(|t| t.contains("Desk comparison done")).count() == 1);
    assert!(texts.iter().filter(|t| t.contains("Goa plan done")).count() == 1);

    // Re-running delivery sweep sends zero duplicates.
    agent.deliver_pending_results().await;
    assert_eq!(tg.lock().unwrap().texts().len(), 5);
}

#[tokio::test]
async fn test_v58_each_job_writes_in_its_own_folder_isolated() {
    let seen_reads = Arc::new(Mutex::new(Vec::<String>::new()));
    let sr = Arc::clone(&seen_reads);

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        if let Some(last_tool) = req.messages.iter().rev().find(|m| m.role == stick_core::Role::Tool) {
            sr.lock().unwrap().push(last_tool.content.clone());
        }
        let user_text = req
            .messages
            .iter()
            .find(|m| m.role == stick_core::Role::User)
            .map(|m| m.content.clone())
            .unwrap_or_default();
        let tool_count = req.messages.iter().filter(|m| m.role == stick_core::Role::Tool).count();
        let is_one = user_text.contains("Job One");
        match tool_count {
            0 => call_resp_action(
                "w",
                "write_file",
                json!({"path": "notes.md", "content": if is_one { "alpha" } else { "beta" }}),
            ),
            1 => {
                if is_one {
                    call_resp_action("r", "read_file", json!({"path": "notes.md"}))
                } else {
                    // Attempt to escape into job 1's folder -> must be denied.
                    call_resp_action("r", "read_file", json!({"path": "../w1/notes.md"}))
                }
            }
            _ => ScriptAction::Reply(text_resp(format!(
                "Finished {} with isolated notes.md.\nSTATUS: DONE",
                if is_one { "job one" } else { "job two" }
            ))),
        }
    }));
    let (_dir, store, _tg, agent) = make_harness("isolate", Arc::clone(&provider)).await;

    let t1 = agent
        .delegate_task_direct("Job One", "write notes.md", Some(1), OWNER, None, false)
        .unwrap();
    let t2 = agent
        .delegate_task_direct("Job Two", "write notes.md", Some(2), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);

    let p1 = store.data_dir().join("out").join(format!("w{t1}")).join("notes.md");
    let p2 = store.data_dir().join("out").join(format!("w{t2}")).join("notes.md");
    assert_eq!(fs::read_to_string(&p1).unwrap(), "alpha");
    assert_eq!(fs::read_to_string(&p2).unwrap(), "beta");

    let reads = seen_reads.lock().unwrap();
    assert_eq!(reads.iter().filter(|r| *r == "alpha").count(), 1);
    assert_eq!(reads.iter().filter(|r| *r == "beta").count(), 0);
    assert!(reads.iter().any(|r| r.contains("outside this job's own folder")));
}

fn call_resp_action(id: &str, name: &str, args: Value) -> ScriptAction {
    ScriptAction::Reply(call_resp(vec![(id, name, args)]))
}

#[tokio::test]
async fn test_v23_stuck_or_waiting_says_so_with_cause() {
    let gate = InterruptSignal::new();
    let started = InterruptSignal::new();
    let gate_c = gate.clone();
    let started_c = started.clone();

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        let prompt = req
            .messages
            .iter()
            .find(|m| m.role == stick_core::Role::User)
            .map(|m| m.content.clone())
            .unwrap_or_default();
        if prompt.contains("Blocker") {
            let done_tool = req.messages.iter().any(|m| m.role == stick_core::Role::Tool);
            if !done_tool {
                return call_resp_action(
                    "na1",
                    "need_access",
                    json!({"kind": "login", "label": "Bank portal", "why": "2FA required"}),
                );
            }
            return ScriptAction::Reply(text_resp(
                "Blocked on Bank portal login (2FA required). Draft is ready once you sign in.\nSTATUS: BLOCKED",
            ));
        }
        ScriptAction::Hold {
            gate: gate_c.clone(),
            started: started_c.clone(),
            then: text_resp("Finished slow job.\nSTATUS: DONE"),
        }
    }));
    let (_dir, store, tg, agent) = make_harness("waiting", Arc::clone(&provider)).await;
    let agent = agent.with_limits(8, 25, 1);

    // 1) need_access reports exact cause.
    let tb = agent
        .delegate_task_direct("Blocker job", "check bank", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store.task_get(tb).unwrap().unwrap().status, "blocked");
    let blocked_msg = tg.lock().unwrap().texts()[0].clone();
    assert!(blocked_msg.contains("Bank portal") && blocked_msg.contains("2FA required"));

    // 2) Slot saturation marks 2nd job as waiting with cause (never "running").
    agent
        .delegate_task_direct("Slot holder", "hold slot", Some(2), OWNER, None, false)
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), started.notified())
        .await
        .unwrap();
    agent
        .delegate_task_direct("Queued job", "wait for slot", Some(3), OWNER, None, false)
        .unwrap();
    tokio::time::sleep(Duration::from_millis(50)).await;

    agent.process_batch(vec![msg(4, "status?")]).await;
    let status = tg.lock().unwrap().texts()[1].clone();
    assert!(status.contains("Running: Slot holder"), "got {status:?}");
    assert!(
        status.contains("Waiting: Queued job") && status.contains("free worker slot"),
        "waiting job must state cause: {status:?}"
    );

    gate.fire();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
}

#[tokio::test]
async fn test_v24_v25_steer_overlap_split_and_same_turn_fold() {
    let gate = InterruptSignal::new();
    let started = InterruptSignal::new();
    let judge_calls = Arc::new(AtomicUsize::new(0));
    let worker_saw_steer = Arc::new(AtomicBool::new(false));
    let silent_judge_once = Arc::new(AtomicUsize::new(0));

    let gate_c = gate.clone();
    let started_c = started.clone();
    let jc = Arc::clone(&judge_calls);
    let ws = Arc::clone(&worker_saw_steer);
    let sj = Arc::clone(&silent_judge_once);

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        if is_judge_req(&req) {
            jc.fetch_add(1, Ordering::SeqCst);
            let txt = req
                .messages
                .iter()
                .map(|m| m.content.as_str())
                .collect::<Vec<_>>()
                .join("\n");
            if txt.contains("pune") {
                sj.fetch_add(1, Ordering::SeqCst);
                return ScriptAction::Reply(text_resp("")); // silent judge -> must fall back to NEW
            }
            return ScriptAction::Reply(text_resp("AMEND"));
        }
        if is_worker_req(&req) {
            let saw_update = req
                .messages
                .iter()
                .any(|m| m.content.contains("Update from the owner:") && m.content.contains("euros"));
            if saw_update {
                ws.store(true, Ordering::SeqCst);
                return ScriptAction::Reply(text_resp(
                    "Compared all three desks including euros: pick FlexiSpot at 370 EUR.\nSTATUS: DONE",
                ));
            }
            return ScriptAction::Hold {
                gate: gate_c.clone(),
                started: started_c.clone(),
                then: text_resp("Initial draft without euros."),
            };
        }
        ScriptAction::Reply(text_resp("Handling that as its own ask."))
    }));

    let (_dir, store, tg, agent) = make_harness("steer", Arc::clone(&provider)).await;
    let tid = agent
        .delegate_task_direct(
            "Compare standing desk prices",
            "compare prices of the three standing desks I sent",
            Some(1),
            OWNER,
            None,
            false,
        )
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), started.notified())
        .await
        .unwrap();

    // 1) Zero overlap -> judge NOT called, logged steer_skipped_new_topic, no note.
    agent
        .process_batch(vec![msg(2, "find me a plumber in kothrud")])
        .await;
    assert_eq!(judge_calls.load(Ordering::SeqCst), 0);
    assert!(store.task_notes_of(tid, "owner").unwrap().is_empty());
    let log_text = fs::read_to_string(store.data_dir().join("log.jsonl")).unwrap();
    assert!(log_text.contains("steer_skipped_new_topic"));

    // 2) "book me a table on Friday night" -> judge NOT called, no note.
    agent
        .process_batch(vec![msg(3, "book me a table on Friday night")])
        .await;
    assert_eq!(judge_calls.load(Ordering::SeqCst), 0);
    assert!(store.task_notes_of(tid, "owner").unwrap().is_empty());

    // 3) Silent judge on overlapping ask -> defaults to NEW, no note, logs empty_again.
    agent
        .process_batch(vec![msg(4, "compare the desks in pune too")])
        .await;
    assert_eq!(silent_judge_once.load(Ordering::SeqCst), 2, "silent judge retries once");
    assert!(store.task_notes_of(tid, "owner").unwrap().is_empty());
    let log_text = fs::read_to_string(store.data_dir().join("log.jsonl")).unwrap();
    assert!(log_text.contains("steer_judge_empty_again"));

    // 4) Overlapping amendment -> judge returns AMEND -> folded into task in SAME turn (Point B).
    agent
        .process_batch(vec![msg(5, "also check what the same desks cost in euros")])
        .await;
    assert_eq!(store.task_notes_of(tid, "owner").unwrap().len(), 1);
    let steer_confirm = tg.lock().unwrap().texts().last().unwrap().clone();
    assert!(steer_confirm.contains("Compare standing desk prices"));

    gate.fire();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert!(worker_saw_steer.load(Ordering::SeqCst), "worker must receive steer in same turn");
    let texts = tg.lock().unwrap().texts();
    assert!(texts.iter().any(|t| t.contains("370 EUR")));
    // Still only 1 task (no second job spawned for the steer).
    assert_eq!(store.recent_tasks(10).unwrap().len(), 1);
}

#[tokio::test]
async fn test_v26_redirect_stops_old_and_starts_new_confirms_both() {
    let gate = InterruptSignal::new();
    let started = InterruptSignal::new();
    let gate_c = gate.clone();
    let started_c = started.clone();

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        let prompt = req
            .messages
            .iter()
            .find(|m| m.role == stick_core::Role::User)
            .map(|m| m.content.clone())
            .unwrap_or_default();
        if prompt.contains("Jaipur") {
            return ScriptAction::Hold {
                gate: gate_c.clone(),
                started: started_c.clone(),
                then: text_resp("OLD JAIPUR RESULT"),
            };
        }
        ScriptAction::Reply(text_resp("Udaipur plan ready: 2 nights by Lake Pichola.\nSTATUS: DONE"))
    }));

    let (_dir, store, tg, agent) = make_harness("redirect", Arc::clone(&provider)).await;
    let old_id = agent
        .delegate_task_direct("Jaipur trip plan", "plan Jaipur trip", Some(1), OWNER, None, false)
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), started.notified())
        .await
        .unwrap();

    agent
        .process_batch(vec![msg(2, "cancel that and plan a Udaipur weekend trip")])
        .await;
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    gate.fire();
    tokio::time::sleep(Duration::from_millis(30)).await;

    assert_eq!(store.task_get(old_id).unwrap().unwrap().status, "cancelled");
    let texts = tg.lock().unwrap().texts();
    assert!(
        texts[0].contains("Stopped Jaipur trip plan") && texts[0].contains("started"),
        "redirect must confirm both: {:?}",
        texts[0]
    );
    assert!(texts.iter().any(|t| t.contains("Lake Pichola")));
    assert!(!texts.iter().any(|t| t.contains("OLD JAIPUR RESULT")));
}

#[tokio::test]
async fn test_v27_parked_never_called_running_and_resume_confirms() {
    let gate = InterruptSignal::new();
    let started = InterruptSignal::new();
    let run_count = Arc::new(AtomicUsize::new(0));
    let gate_c = gate.clone();
    let started_c = started.clone();
    let rc = Arc::clone(&run_count);

    let provider = Arc::new(FakeProvider::with_handler(move |_req| {
        if rc.fetch_add(1, Ordering::SeqCst) == 0 {
            return ScriptAction::Hold {
                gate: gate_c.clone(),
                started: started_c.clone(),
                then: text_resp("STALE PAUSED RESULT"),
            };
        }
        ScriptAction::Reply(text_resp("Quarterly summary ready: revenue up 12%.\nSTATUS: DONE"))
    }));

    let (_dir, store, tg, agent) = make_harness("parked", Arc::clone(&provider)).await;
    let tid = agent
        .delegate_task_direct("Quarterly summary", "summarize Q4", Some(1), OWNER, None, false)
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), started.notified())
        .await
        .unwrap();

    // Pause deterministically before any model call.
    agent.process_batch(vec![msg(2, "pause everything")]).await;
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "parked");
    assert!(tg.lock().unwrap().texts()[0].contains("Paused 1 running task: Quarterly summary."));

    // Status NEVER describes a parked job as running.
    agent.process_batch(vec![msg(3, "status?")]).await;
    let status = tg.lock().unwrap().texts()[1].clone();
    assert!(status.contains("Parked (paused): Quarterly summary"), "got {status:?}");
    assert!(!status.to_ascii_lowercase().contains("running"), "parked job must not say running: {status:?}");

    // Resume says it resumed and finishes cleanly.
    agent.process_batch(vec![msg(4, "resume")]).await;
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    gate.fire();
    let texts = tg.lock().unwrap().texts();
    assert!(texts[2].contains("Resumed Quarterly summary."));
    assert!(texts.iter().any(|t| t.contains("revenue up 12%")));
    assert!(!texts.iter().any(|t| t.contains("STALE PAUSED RESULT")));
}

struct FakeSendPersonTool {
    result: String,
    ok: bool,
}

#[async_trait]
impl Tool for FakeSendPersonTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "send_person".to_string(),
            description: "Send words to a person (front role only).".to_string(),
            parameters: json!({"type": "object", "properties": {"name": {"type": "string"}, "words": {"type": "string"}}}),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if self.ok {
            Ok(ToolOutput::ok(self.result.clone()))
        } else {
            Ok(ToolOutput::err(self.result.clone()))
        }
    }
}

struct FakeBrowserOpenTool {
    calls: Arc<AtomicUsize>,
}

#[async_trait]
impl Tool for FakeBrowserOpenTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "browser_open".to_string(),
            description: "Open a page in browser.".to_string(),
            parameters: json!({"type": "object", "properties": {"url": {"type": "string"}}}),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        Ok(ToolOutput::ok("Opened https://example.org/news: 12 headlines."))
    }
}

#[tokio::test]
async fn test_v28_role_handoff_records_who_did_what_and_gates_owner_tap() {
    // Part A: successful front handoff records "I did it" and says "I took care of".
    let provider_a = Arc::new(FakeProvider::scripted(vec![
        call_resp_action(
            "h1",
            "send_person",
            json!({"name": "Priya", "words": "I will be late"}),
        ),
        ScriptAction::Reply(text_resp("Drafted the note.\nSTATUS: DONE")),
    ]));
    let (_d1, store_a, tg_a, agent_a) = make_harness("hb_ok", provider_a).await;
    let agent_a = agent_a.with_front_tool(Arc::new(FakeSendPersonTool {
        result: "Sent to Priya: I will be late.".to_string(),
        ok: true,
    }));
    let tid_a = agent_a
        .delegate_task_direct("Note to Priya", "draft and send", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent_a.wait_for_workers(Duration::from_secs(5)).await);
    let notes_a = store_a.task_notes_of(tid_a, "handback").unwrap();
    assert_eq!(notes_a.len(), 1);
    assert!(notes_a[0].text.contains("I did it") && notes_a[0].text.contains("Sent to Priya"));
    assert!(tg_a.lock().unwrap().texts()[0].contains("I took care of send_person myself."));

    // Part B: failed front handoff records failure and does NOT claim "took care of".
    let provider_b = Arc::new(FakeProvider::scripted(vec![
        call_resp_action(
            "h2",
            "send_person",
            json!({"name": "Priya", "words": "hi"}),
        ),
        ScriptAction::Reply(text_resp("Drafted it.\nSTATUS: DONE")),
    ]));
    let (_d2, store_b, tg_b, agent_b) = make_harness("hb_fail", provider_b).await;
    let agent_b = agent_b.with_front_tool(Arc::new(FakeSendPersonTool {
        result: "Priya has no chat linked".to_string(),
        ok: false,
    }));
    let tid_b = agent_b
        .delegate_task_direct("Note fail", "draft and send", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent_b.wait_for_workers(Duration::from_secs(5)).await);
    let notes_b = store_b.task_notes_of(tid_b, "handback").unwrap();
    assert!(notes_b[0].text.contains("it failed: Priya has no chat linked"));
    assert!(!tg_b.lock().unwrap().texts()[0].contains("took care of"));

    // Part C: restricted job calling browser_open asks owner tap before running.
    let browser_calls = Arc::new(AtomicUsize::new(0));
    let provider_c = Arc::new(FakeProvider::scripted(vec![
        call_resp_action(
            "h3",
            "browser_open",
            json!({"url": "https://example.org/news"}),
        ),
        ScriptAction::Reply(text_resp("Here is the news summary.\nSTATUS: DONE")),
    ]));
    let (_d3, store_c, tg_c, agent_c) = make_harness("hb_tap", provider_c).await;
    let agent_c = agent_c.with_front_tool(Arc::new(FakeBrowserOpenTool {
        calls: Arc::clone(&browser_calls),
    }));
    let tid_c = agent_c
        .delegate_task_direct("Morning news", "read news", Some(1), OWNER, None, true)
        .unwrap();
    assert!(agent_c.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(browser_calls.load(Ordering::SeqCst), 0, "must not run before owner tap");
    let card_data = tg_c
        .lock()
        .unwrap()
        .sent_messages
        .iter()
        .find_map(|m| {
            m.pointer("/reply_markup/inline_keyboard/0/0/callback_data")
                .and_then(Value::as_str)
                .map(ToString::to_string)
        })
        .expect("expected inline approval card");
    agent_c.process_batch(vec![cb_event("cb1", &card_data)]).await;
    assert_eq!(browser_calls.load(Ordering::SeqCst), 1, "must run once after owner tap");
    let notes_c = store_c.task_notes_of(tid_c, "handback").unwrap();
    assert!(notes_c.iter().any(|n| n.text.contains("waiting on your tap")));
    assert!(notes_c.iter().any(|n| n.text.contains("I did it: Opened")));
}

#[tokio::test]
async fn test_v52_stop_cancels_live_worker_targeted_stop_and_ambiguous_question() {
    let gate = InterruptSignal::new();
    let started_count = Arc::new(AtomicUsize::new(0));
    let both_started = InterruptSignal::new();
    let gate_c = gate.clone();
    let sc_c = Arc::clone(&started_count);
    let bs_c = both_started.clone();

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        let prompt = req
            .messages
            .iter()
            .find(|m| m.role == stick_core::Role::User)
            .map(|m| m.content.clone())
            .unwrap_or_default();
        if sc_c.fetch_add(1, Ordering::SeqCst) + 1 == 2 {
            bs_c.fire();
        }
        ScriptAction::Hold {
            gate: gate_c.clone(),
            started: InterruptSignal::new(),
            then: text_resp(format!("WORKER RESULT FOR {prompt}")),
        }
    }));
    let (_dir, store, tg, agent) = make_harness("stop_live", Arc::clone(&provider)).await;

    let t1 = agent
        .delegate_task_direct("Goa hotel search", "find hotels", Some(1), OWNER, None, false)
        .unwrap();
    let t2 = agent
        .delegate_task_direct("Delhi train check", "check trains", Some(2), OWNER, None, false)
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), both_started.notified())
        .await
        .unwrap();

    // Ambiguous "stop one" asks which job by name (V88), zero model calls.
    let before = provider.requests().len();
    agent.process_batch(vec![msg(3, "stop one")]).await;
    assert_eq!(provider.requests().len(), before);
    let ask = tg.lock().unwrap().texts()[0].clone();
    assert!(ask.contains("Which job should I stop:") && ask.contains("Goa hotel search") && ask.contains("Delhi train check"));

    // Targeted "stop goa" stops ONLY Goa and leaves Delhi running.
    agent.process_batch(vec![msg(4, "stop goa")]).await;
    assert_eq!(store.task_get(t1).unwrap().unwrap().status, "cancelled");
    assert_eq!(store.task_get(t2).unwrap().unwrap().status, "running");

    // Global "stop" cancels Delhi immediately with zero model calls.
    agent.process_batch(vec![msg(5, "never mind")]).await;
    assert_eq!(store.task_get(t2).unwrap().unwrap().status, "cancelled");
    assert_eq!(provider.requests().len(), before);

    // Releasing gate must never deliver either stopped worker's result.
    gate.fire();
    tokio::time::sleep(Duration::from_millis(50)).await;
    assert!(
        !tg.lock().unwrap().texts().iter().any(|t| t.contains("WORKER RESULT")),
        "stopped worker result must never arrive"
    );
}

struct CountingTool {
    count: Arc<AtomicUsize>,
    fail_first: bool,
}

#[async_trait]
impl Tool for CountingTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "ping_api".to_string(),
            description: "Call a deterministic test API.".to_string(),
            parameters: json!({"type": "object", "properties": {"id": {"type": "string"}}}),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let n = self.count.fetch_add(1, Ordering::SeqCst) + 1;
        if self.fail_first && n == 1 {
            return Ok(ToolOutput::err("temporary failure"));
        }
        Ok(ToolOutput::ok(format!("ok: {}", args["id"])))
    }
}

#[tokio::test]
async fn test_v69_same_call_twice_already_ran_third_blocks_and_error_retries() {
    // 1) Successful call repeated 3 times -> runs ONCE, 2nd says "already ran",
    //    3rd says "Repeated call blocked." and cuts loop to blocked report.
    let count = Arc::new(AtomicUsize::new(0));
    let provider = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("c1", "ping_api", json!({"id": "alpha"})),
        call_resp_action("c2", "ping_api", json!({"id": "alpha"})),
        call_resp_action("c3", "ping_api", json!({"id": "alpha"})),
        ScriptAction::Reply(text_resp("Stopped: ping_api kept repeating.")),
    ]));
    let (_dir, store, _tg, agent) = make_harness("repeat", Arc::clone(&provider)).await;
    let agent = agent.with_worker_tool(Arc::new(CountingTool {
        count: Arc::clone(&count),
        fail_first: false,
    }));
    let tid = agent
        .delegate_task_direct("Ping check", "ping alpha", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(count.load(Ordering::SeqCst), 1, "identical call must execute only once");
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "blocked");
    let tool_msgs: Vec<String> = provider
        .requests()
        .last()
        .unwrap()
        .messages
        .iter()
        .filter(|m| m.role == stick_core::Role::Tool)
        .map(|m| m.content.clone())
        .collect();
    assert!(tool_msgs[1].contains("already ran"), "{tool_msgs:?}");
    assert_eq!(tool_msgs[2], "Repeated call blocked.", "{tool_msgs:?}");

    // 2) Failed call may be retried without triggering "already ran".
    let count2 = Arc::new(AtomicUsize::new(0));
    let provider2 = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("e1", "ping_api", json!({"id": "beta"})),
        call_resp_action("e2", "ping_api", json!({"id": "beta"})),
        ScriptAction::Reply(text_resp("Retry succeeded with ok beta.\nSTATUS: DONE")),
    ]));
    let (_d2, store2, _tg2, agent2) = make_harness("retry_ok", Arc::clone(&provider2)).await;
    let agent2 = agent2.with_worker_tool(Arc::new(CountingTool {
        count: Arc::clone(&count2),
        fail_first: true,
    }));
    let tid2 = agent2
        .delegate_task_direct("Retry check", "ping beta", Some(2), OWNER, None, false)
        .unwrap();
    assert!(agent2.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(count2.load(Ordering::SeqCst), 2, "errored call must retry");
    assert_eq!(store2.task_get(tid2).unwrap().unwrap().status, "done");
}

#[tokio::test]
async fn test_v70_out_of_steps_writes_final_report_and_fallback() {
    // Part A: model writes closing final report with tools disabled.
    let provider = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("s1", "write_file", json!({"path": "part1.md", "content": "one"})),
        call_resp_action("s2", "write_file", json!({"path": "part2.md", "content": "two"})),
        ScriptAction::Reply(text_resp(
            "Produced part1.md and part2.md before running out of steps. Missing: part3.md summary.",
        )),
    ]));
    let (_d1, store1, tg1, agent1) = make_harness("cap_ok", Arc::clone(&provider)).await;
    let agent1 = agent1.with_limits(8, 2, 2);
    let t1 = agent1
        .delegate_task_direct("Three parts", "write 3 parts", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent1.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store1.task_get(t1).unwrap().unwrap().status, "partial");
    let close_req = provider.requests().last().unwrap().clone();
    assert!(close_req.tools.is_empty(), "closing turn must disable tools");
    let reply1 = tg1.lock().unwrap().texts()[0].clone();
    assert!(reply1.contains("part1.md") && reply1.contains("Missing:"));

    // Part B: empty closing reply -> synthesized fallback names produced files and missing work.
    let provider2 = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("s1", "write_file", json!({"path": "draft.md", "content": "abc"})),
        ScriptAction::Reply(text_resp("")),
    ]));
    let (_d2, store2, tg2, agent2) = make_harness("cap_empty", Arc::clone(&provider2)).await;
    let agent2 = agent2.with_limits(8, 1, 2);
    let t2 = agent2
        .delegate_task_direct("Draft report", "build draft", Some(2), OWNER, None, false)
        .unwrap();
    assert!(agent2.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store2.task_get(t2).unwrap().unwrap().status, "partial");
    let reply2 = tg2.lock().unwrap().texts()[0].clone();
    assert!(
        reply2.contains("ran out of steps") && reply2.contains("draft.md") && reply2.contains("Missing:"),
        "got {reply2:?}"
    );
}

#[tokio::test]
async fn test_v56_v57_tool_deny_glob_names_pattern() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("d1", "write_file", json!({"path": "blocked.md", "content": "nope"})),
        ScriptAction::Reply(text_resp("Could not write blocked.md because write_* is turned off.\nSTATUS: BLOCKED")),
    ]));
    let (_dir, store, _tg, agent) = make_harness("deny_glob", Arc::clone(&provider)).await;
    let agent = agent.with_tool_deny(vec!["write_*".to_string()]);
    let tid = agent
        .delegate_task_direct("Denied write", "write blocked.md", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);

    let tool_msg = provider
        .requests()
        .last()
        .unwrap()
        .messages
        .iter()
        .find(|m| m.role == stick_core::Role::Tool)
        .unwrap()
        .content
        .clone();
    assert!(tool_msg.contains("write_*"), "refusal must name deny pattern: {tool_msg:?}");
    let target = store.data_dir().join("out").join(format!("w{tid}")).join("blocked.md");
    assert!(!target.exists());
}

#[tokio::test]
async fn test_v29_multi_step_worker_carries_through_to_done() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("m1", "write_file", json!({"path": "final.md", "content": "total 99"})),
        call_resp_action("m2", "read_file", json!({"path": "final.md"})),
        call_resp_action("m3", "file_done", json!({"path": "final.md"})),
        ScriptAction::Reply(text_resp("Completed final.md with total 99.\nSTATUS: DONE")),
    ]));
    let (_dir, store, tg, agent) = make_harness("multistep", Arc::clone(&provider)).await;
    let tid = agent
        .delegate_task_direct("Build final", "write, verify, deliver final.md", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "done");
    assert_eq!(store.recent_sent_files(1).unwrap()[0].name, "final.md");
    assert!(tg.lock().unwrap().texts()[0].contains("total 99"));
}

#[tokio::test]
async fn test_true_claims_and_real_links_are_left_alone() {
    let reply = "I've set a reminder. The number is at https://bank.example/contact\nSources: https://bank.example/contact";
    let provider = Arc::new(FakeProvider::scripted(vec![
        // A real model sent the offset as if it were a clock time.
        ScriptAction::Reply(call_resp(vec![(
            "r1",
            "set_reminder",
            json!({"text": "call the bank", "due": 7200, "when": "in 2 hours"}),
        )])),
        ScriptAction::Reply(text_resp(reply)),
    ]));
    let (_dir, store, tg, agent) = make_harness("trueclaims", Arc::clone(&provider)).await;

    agent
        .process_batch(vec![msg(
            1,
            "remind me in 2 hours to call the bank, see https://bank.example/contact",
        )])
        .await;

    assert_eq!(store.reminders_upcoming(5).unwrap()[0].due, 1_700_007_200.0);
    let sent = tg.lock().unwrap().texts().join("\n");
    assert!(sent.contains("I've set a reminder."), "{sent}");
    assert!(sent.contains("The number is at https://bank.example/contact"), "{sent}");
    assert!(!sent.contains("No reminder was recorded"), "{sent}");
}

#[tokio::test]
async fn test_a_promise_about_a_started_command_is_sent_as_it_is() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        ScriptAction::Reply(call_resp(vec![(
            "c1",
            "start_command",
            json!({"command": "echo hi"}),
        )])),
        ScriptAction::Reply(text_resp("I'll tell you when it ends.")),
    ]));
    let (_dir, _store, tg, agent) = make_harness("startedpromise", Arc::clone(&provider)).await;
    agent.process_batch(vec![msg(1, "run echo hi in the background")]).await;
    let first = tg.lock().unwrap().texts()[0].clone();
    assert_eq!(first, "I'll tell you when it ends.");
    assert_eq!(provider.requests().len(), 2, "no rewrite was asked for");
}

#[tokio::test]
async fn test_v01_plain_words_are_read_as_side_question_correction_new_work_and_stop() {
    let gate = InterruptSignal::new();
    let started = InterruptSignal::new();
    let gate_c = gate.clone();
    let started_c = started.clone();

    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        if is_worker_req(&req) {
            return ScriptAction::Hold {
                gate: gate_c.clone(),
                started: started_c.clone(),
                then: text_resp("Compare standing desk prices done in euros: 370 EUR.\nSTATUS: DONE"),
            };
        }
        if is_judge_req(&req) {
            return ScriptAction::Reply(text_resp("AMEND"));
        }
        let last_user = req
            .messages
            .iter()
            .rev()
            .find(|m| m.role == stick_core::Role::User)
            .map(|m| m.content.clone())
            .unwrap_or_default();
        if last_user.contains("two plus two") {
            return ScriptAction::Reply(text_resp("4."));
        }
        if last_user.contains("standing desk") {
            return ScriptAction::Reply(call_resp(vec![(
                "d1",
                "delegate_task",
                json!({
                    "title": "Compare standing desk prices",
                    "brief": "compare prices of the three standing desks I sent"
                }),
            )]));
        }
        ScriptAction::Reply(text_resp("Handled as plain words."))
    }));

    let (_dir, store, tg, agent) = make_harness("plainintents", Arc::clone(&provider)).await;

    // New work in plain words starts a background job and is acknowledged at once.
    agent
        .process_batch(vec![msg(1, "compare standing desk prices")])
        .await;
    tokio::time::timeout(Duration::from_secs(5), started.notified())
        .await
        .expect("worker must start");
    let ack = tg.lock().unwrap().texts()[0].clone();
    assert!(ack.contains("Compare standing desk prices"), "ack: {ack:?}");

    // A side question is answered at once while the job keeps going.
    agent
        .process_batch(vec![msg(2, "what is two plus two?")])
        .await;
    assert_eq!(tg.lock().unwrap().texts()[1], "4.");
    assert_eq!(agent.active_worker_count(), 1);

    // A correction about the running job folds into it as a note.
    agent
        .process_batch(vec![msg(3, "also check what the same desks cost in euros")])
        .await;
    let task = store.recent_tasks(10).unwrap().into_iter().next().unwrap();
    assert_eq!(store.task_notes_of(task.id, "owner").unwrap().len(), 1);
    let correction_reply = tg.lock().unwrap().texts().last().unwrap().clone();
    assert!(
        correction_reply.contains("Compare standing desk prices"),
        "correction reply: {correction_reply:?}"
    );

    // "stop" in plain words stops the job and says so, with no model call.
    let before_stop = provider.requests().len();
    agent.process_batch(vec![msg(4, "stop")]).await;
    assert_eq!(provider.requests().len(), before_stop, "stop must be deterministic");
    let stop_reply = tg.lock().unwrap().texts().last().unwrap().clone();
    assert!(stop_reply.contains("Stopped"), "stop reply: {stop_reply:?}");
    assert_eq!(store.task_get(task.id).unwrap().unwrap().status, "cancelled");
    gate.fire();
}

#[tokio::test]
async fn test_v03_one_conversation_no_sessions_profiles_or_modes() {
    let provider = Arc::new(FakeProvider::scripted(vec![
        ScriptAction::Reply(text_resp("Hello back.")),
        ScriptAction::Reply(text_resp("Still the same chat.")),
        ScriptAction::Reply(text_resp("No profile switch here.")),
        ScriptAction::Reply(text_resp("Dinner side chat is just this chat.")),
    ]));
    let (_dir, store, tg, agent) = make_harness("onechat", Arc::clone(&provider)).await;

    for (i, text) in [
        "hello",
        "/new chat",
        "switch to a work profile",
        "start a side chat about dinner",
    ]
    .iter()
    .enumerate()
    {
        agent.process_batch(vec![msg(i as i64 + 1, text)]).await;
    }

    // All four plain messages reached the model and got the model's replies.
    let replies = tg.lock().unwrap().texts();
    assert_eq!(
        replies,
        vec![
            "Hello back.",
            "Still the same chat.",
            "No profile switch here.",
            "Dinner side chat is just this chat."
        ]
    );

    // Every turn lives in the one "chat" session, user and assistant together.
    let hist = store.history("chat", 100).unwrap();
    let users: Vec<&str> = hist
        .iter()
        .filter(|r| r.role == "user")
        .map(|r| r.content.as_str())
        .collect();
    assert_eq!(
        users,
        vec![
            "hello",
            "new chat",
            "switch to a work profile",
            "start a side chat about dinner"
        ]
    );
    assert_eq!(hist.len(), 8, "one conversation keeps every turn: {hist:?}");

    // The last model call carries the earlier turns: there was no reset or side session.
    let reqs = provider.requests();
    assert_eq!(reqs.len(), 4);
    let all_contents: Vec<&str> = reqs[3].messages.iter().map(|m| m.content.as_str()).collect();
    assert!(all_contents.contains(&"hello"));
    assert!(all_contents.contains(&"new chat"));
    assert!(all_contents.contains(&"switch to a work profile"));
}

#[tokio::test]
async fn test_v04_one_owner_no_team_profiles_or_plugin_marketplace() {
    let seen_tools = Arc::new(Mutex::new(Vec::<String>::new()));
    let st = Arc::clone(&seen_tools);
    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        {
            let mut names = st.lock().unwrap();
            for t in &req.tools {
                names.push(t.name.clone());
            }
        }
        ScriptAction::Reply(text_resp("Noted for you."))
    }));
    let (_dir, _store, tg, agent) = make_harness("oneowner", Arc::clone(&provider)).await;

    // A second person writing privately gets no answer and never reaches the model.
    let mut stranger = msg(1, "hello from someone else");
    stranger.from_id = 999_999;
    stranger.chat_id = 888_888;
    agent.process_batch(vec![stranger]).await;
    assert_eq!(provider.requests().len(), 0);
    assert!(tg.lock().unwrap().texts().is_empty());

    // The one owner is answered in the one conversation.
    agent.process_batch(vec![msg(2, "hello")]).await;
    assert_eq!(provider.requests().len(), 1);
    assert_eq!(tg.lock().unwrap().texts(), vec!["Noted for you."]);

    // The agent offers no profile, team, tenant or plugin-marketplace tools.
    let names = seen_tools.lock().unwrap().clone();
    assert!(!names.is_empty(), "front tools must be offered");
    for name in &names {
        let low = name.to_ascii_lowercase();
        for banned in ["profile", "plugin", "marketplace", "tenant", "team", "invite"] {
            assert!(
                !low.contains(banned),
                "one-owner agent must not expose a {banned} tool, saw {name:?}"
            );
        }
    }
}

#[tokio::test]
async fn test_v08_no_phone_or_desktop_control_tools_in_live_agent() {
    let front_tools = Arc::new(Mutex::new(Vec::<String>::new()));
    let worker_tools = Arc::new(Mutex::new(Vec::<String>::new()));
    let ft = Arc::clone(&front_tools);
    let wt = Arc::clone(&worker_tools);
    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        let names: Vec<String> = req.tools.iter().map(|t| t.name.clone()).collect();
        if req.background {
            wt.lock().unwrap().extend(names);
            return ScriptAction::Reply(text_resp("Worker done.\nSTATUS: DONE"));
        }
        let saw_tool = req.messages.iter().any(|m| m.role == stick_core::Role::Tool);
        if !saw_tool {
            ft.lock().unwrap().extend(names);
            return ScriptAction::Reply(call_resp(vec![(
                "d1",
                "delegate_task",
                json!({"title": "Desk check", "brief": "check something"}),
            )]));
        }
        ScriptAction::Reply(text_resp("Handed that off."))
    }));
    let (_dir, _store, _tg, agent) = make_harness("nodevice", Arc::clone(&provider)).await;
    agent
        .process_batch(vec![msg(1, "please take care of that")])
        .await;
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);

    let banned = [
        "phone", "desktop", "android", "screen", "tap", "click", "mouse", "keyboard", "adb",
        "computer", "gui", "appium", "xdotool",
    ];
    for (label, list) in [
        ("front", front_tools.lock().unwrap().clone()),
        ("worker", worker_tools.lock().unwrap().clone()),
    ] {
        assert!(!list.is_empty(), "{label} tools must be listed");
        for name in &list {
            let low = name.to_ascii_lowercase();
            for b in banned {
                assert!(
                    !low.contains(b),
                    "{label} agent must not expose {b:?} control, saw {name:?}"
                );
            }
        }
    }
}

#[tokio::test]
async fn a_message_reaches_the_code_helper_tools_through_a_worker() {
    let offered = Arc::new(Mutex::new(Vec::<String>::new()));
    let mapped = Arc::new(Mutex::new(String::new()));
    let (names_out, map_out) = (Arc::clone(&offered), Arc::clone(&mapped));
    let provider = Arc::new(FakeProvider::with_handler(move |req| {
        let answered = req.messages.iter().rev().find(|m| m.role == stick_core::Role::Tool);
        if req.background {
            names_out.lock().unwrap().extend(req.tools.iter().map(|t| t.name.clone()));
            return match answered {
                None => ScriptAction::Reply(call_resp(vec![("w1", "project_map", json!({}))])),
                Some(m) => {
                    *map_out.lock().unwrap() = format!("{:?}", m.content);
                    ScriptAction::Reply(text_resp("Mapped it.\nSTATUS: DONE"))
                }
            };
        }
        if answered.is_none() {
            return ScriptAction::Reply(call_resp(vec![(
                "d1",
                "delegate_task",
                json!({"title": "Look over the project", "brief": "say what is in the folder"}),
            )]));
        }
        ScriptAction::Reply(text_resp("Handed that off."))
    }));
    let (_dir, _store, _tg, agent) = make_harness("codehelpers", Arc::clone(&provider)).await;
    agent
        .process_batch(vec![msg(1, "what is in my project folder?")])
        .await;
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);

    let offered = offered.lock().unwrap().clone();
    for name in [
        "fix_finding", "fix_change_finding", "hygiene_fix", "fix_batch", "wasm_tool",
        "project_map", "worktree", "pre_push_review", "review_conventions",
        "propose_conventions", "verify_code",
    ] {
        assert!(offered.iter().any(|n| n == name), "{name} is not offered: {offered:?}");
    }
    let mapped = mapped.lock().unwrap().clone();
    assert!(mapped.contains("files") || mapped.contains("empty"), "{mapped}");
}

/// A shell that only counts what it was asked to run.
struct SlowShell(Arc<Mutex<Vec<String>>>);

#[async_trait]
impl Tool for SlowShell {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "shell".to_string(),
            description: "Run a command.".to_string(),
            parameters: json!({"type": "object", "properties": {"command": {"type": "string"}}}),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let cmd = args["command"].as_str().unwrap_or_default().to_string();
        self.0.lock().unwrap().push(cmd);
        Ok(ToolOutput::ok("(no output)"))
    }
}

#[tokio::test]
async fn a_job_can_wait_on_a_slow_command_by_asking_again() {
    let ran = Arc::new(Mutex::new(Vec::new()));
    let provider = Arc::new(FakeProvider::scripted(vec![
        call_resp_action("w1", "shell", json!({"command": "sleep 30"})),
        call_resp_action("w2", "shell", json!({"command": "sleep 30"})),
        call_resp_action("w3", "shell", json!({"command": "sleep 30"})),
        ScriptAction::Reply(text_resp("banana\nSTATUS: DONE")),
    ]));
    let (_dir, store, _tg, agent) = make_harness("slow_wait", Arc::clone(&provider)).await;
    let agent = agent.with_worker_tool(Arc::new(SlowShell(Arc::clone(&ran))));
    let tid = agent
        .delegate_task_direct("Wait", "run sleep 90, then say banana", Some(1), OWNER, None, false)
        .unwrap();
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(ran.lock().unwrap().len(), 3, "every wait really ran");
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "done");
}
