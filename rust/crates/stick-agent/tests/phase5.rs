//! Phase 5 agent behavioral tests covering:
//! - Cron parsing (names, MON#2 reject, aliases, 31L clamping, DST-aware next, cadence_words)
//! - Quiet hours (held at 03:00, batched once at 07:00, reminders/answers never held,
//!   urgent breaks through with why_now, failed send keeps rows, missing clock errors)
//! - Clock skew guard (back jump, forward jump, drift, once-per-episode line)
//! - Back-online downtime calculation (clean exact vs kill range, implausible/future)
//! - Heartbeat (quiet, no checklist, SILENT/HEARTBEAT_OK, duplicate, sent, is_due)
//! - Brief (empty, omits empty sections, 900-char cap, approval once, quiet hours)
//! - Memory pressure V54/V55 (hysteresis 85/70, unreadable keeps state, limit source +
//!   held item + resume threshold, delegate refused while paused, auto-resume)
//! - Supervised loops + jcode-swarm-core helpers (`beat` clears sleep, stale_limit,
//!   `flush_to_store`, restart & shutdown, `derive_task_label`, `recent_output_tail`)
//! - jcode-compaction-core helpers (`safe_compaction_cutoff_by_id`, `truncate_tool_result_head_tail`)
//! - Key-out reporting V66/V72 (label, reset date/time, jobs + fallback vs wait, once per day)
//! - Silent schedule V85 (promise stays silent, failure still delivers)
//! - Phase 5 front tools (`set_reminder`, `list_reminders`, `schedule_job`,
//!   `list_schedules` showing last two runs with no `#id`, `incidents_list`, `incident_ack`)

use async_trait::async_trait;
use serde_json::json;
use std::collections::VecDeque;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_agent::backonline;
use stick_agent::brief;
use stick_agent::clockskew;
use stick_agent::compact;
use stick_agent::cron;
use stick_agent::heartbeat::{self, HeartbeatOutcome};
use stick_agent::loops::{self, LoopRegistry, LoopSpec, LoopStatus};
use stick_agent::mempressure::{self, MemGuard, MemReading, MemState, MemoryProbe};
use stick_agent::quiet::{self, HoldDecision};
use stick_agent::Agent;
use stick_core::signals::new_soft_interrupt_queue;
use stick_core::types::ToolCallFunction;
use stick_core::{
    Channel, ChannelError, ChatRequest, ChatResponse, FakeClock, InboundEvent, InboundKind,
    InterruptSignal, KeyOutEvent, Message, OutboundMessage, Provider, ProviderError, Role,
    SendReceipt, Store, ToolCall,
};
use stick_store::SqliteStore;

static DIR_SEQ: AtomicU64 = AtomicU64::new(9000);
const OWNER: i64 = 424242;
// 2025-12-25 12:00:00 UTC (Thursday)
const NOON_UTC: f64 = 1_766_664_000.0;
// 2025-12-25 03:00:00 UTC
const NIGHT_UTC: f64 = 1_766_631_600.0;
// 2025-12-25 07:05:00 UTC
const MORNING_UTC: f64 = 1_766_646_300.0;

struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let id = DIR_SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-p5-agent-{label}-{}-{id}",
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

struct MockChannel {
    sent: Mutex<Vec<String>>,
    fail_send: AtomicBool,
}

impl MockChannel {
    fn new() -> Self {
        Self {
            sent: Mutex::new(Vec::new()),
            fail_send: AtomicBool::new(false),
        }
    }

    fn texts(&self) -> Vec<String> {
        self.sent.lock().unwrap().clone()
    }
}

#[async_trait]
impl Channel for MockChannel {
    async fn setup(&self) -> Result<(), ChannelError> {
        Ok(())
    }
    async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> {
        Ok(Vec::new())
    }
    async fn send(&self, msg: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
        if self.fail_send.load(Ordering::SeqCst) {
            return Err(ChannelError::Other("network down".to_string()));
        }
        self.sent.lock().unwrap().push(msg.text.clone());
        Ok(SendReceipt {
            message_id: Some(1),
            ambiguous: false,
            chunks_sent: 1,
            queued_tail: false,
        })
    }
    async fn react(&self, _chat_id: i64, _message_id: i64, _emoji: &str) -> Result<bool, ChannelError> {
        Ok(true)
    }
    async fn answer_callback(&self, _callback_id: &str, _text: &str) -> Result<(), ChannelError> {
        Ok(())
    }
    async fn edit_message(
        &self,
        _chat_id: i64,
        _message_id: i64,
        _text: &str,
        _verbatim: bool,
    ) -> Result<bool, ChannelError> {
        Ok(true)
    }
    fn commit_offset(&self) {}
    fn rollback_offset(&self) {}
    fn allowed_users(&self) -> Vec<i64> {
        vec![OWNER]
    }
    fn owner_id(&self) -> Option<i64> {
        Some(OWNER)
    }
}

struct MockProvider {
    replies: Mutex<VecDeque<Result<ChatResponse, ProviderError>>>,
}

impl MockProvider {
    fn scripted(items: Vec<Result<ChatResponse, ProviderError>>) -> Self {
        Self {
            replies: Mutex::new(VecDeque::from(items)),
        }
    }
}

#[async_trait]
impl Provider for MockProvider {
    fn name(&self) -> &str {
        "mock"
    }
    fn model(&self) -> &str {
        "mock-1"
    }
    async fn chat(&self, _req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
        self.replies
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| Ok(reply("ok")))
    }
}

fn reply(text: &str) -> ChatResponse {
    ChatResponse {
        content: text.to_string(),
        tool_calls: Vec::new(),
        provider: "mock".to_string(),
        model: "mock-1".to_string(),
        ..Default::default()
    }
}

fn tool_call_reply(id: &str, name: &str, args: serde_json::Value) -> ChatResponse {
    ChatResponse {
        content: String::new(),
        tool_calls: vec![ToolCall {
            id: id.to_string(),
            kind: "function".to_string(),
            function: ToolCallFunction {
                name: name.to_string(),
                arguments: args.to_string(),
            },
        }],
        provider: "mock".to_string(),
        model: "mock-1".to_string(),
        ..Default::default()
    }
}

fn owner_msg(mid: i64, text: &str) -> InboundEvent {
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
        ts: Some(NOON_UTC),
        attachment: None,
    }
}

struct FakeProbe(Mutex<MemReading>);

impl MemoryProbe for FakeProbe {
    fn measure(&self) -> MemReading {
        self.0.lock().unwrap().clone()
    }
}

#[test]
fn cron_names_aliases_clamping_dst_and_cadence_words() {
    let p = cron::parse_cron("0 9 * JAN-MAR MON-FRI").unwrap();
    assert!(p.mon.contains(&1) && p.mon.contains(&3) && !p.mon.contains(&4));
    assert!(p.dow.contains(&1) && p.dow.contains(&5) && !p.dow.contains(&0));
    assert!(cron::parse_cron("0 9 * * MON#2").is_err());
    assert!(cron::parse_cron("@daily").is_ok());
    assert!(cron::parse_cron("@hourly").is_ok());
    assert!(cron::parse_cron_checked("30 9 31L * *"));

    // Clamped 31L lands on Feb 28 in non-leap year 2026.
    let jan31 = stick_core::tz::Zone::utc().to_unix(2026, 1, 31, 10, 0, 0);
    let nxt = cron::cron_next("30 9 31L * *", jan31, "UTC").unwrap();
    assert_eq!(
        stick_core::tz::fmt_in("UTC", nxt, "%Y-%m-%d %H:%M").unwrap(),
        "2026-02-28 09:30"
    );

    // DST-aware next via POSIX rule (EST5EDT spring forward 2026-03-08 02:00 EST -> 03:00 EDT).
    let before = stick_core::tz::Zone::load("EST5EDT,M3.2.0,M11.1.0")
        .unwrap()
        .to_unix(2026, 3, 8, 1, 30, 0);
    let after_dst = cron::cron_next("0 4 * * *", before, "EST5EDT,M3.2.0,M11.1.0").unwrap();
    assert_eq!(
        stick_core::tz::fmt_in("EST5EDT,M3.2.0,M11.1.0", after_dst, "%Y-%m-%d %H:%M %Z").unwrap(),
        "2026-03-08 04:00 EDT"
    );

    assert!(cron::cadence_words(None, Some("30 9 31L * *")).contains("last day"));
    assert_eq!(cron::cadence_words(None, Some("0 8 * * *")), "every day at 08:00");
    assert_eq!(cron::cadence_words(Some(3600), None), "every hour");
}

#[tokio::test]
async fn quiet_hours_hold_flush_urgent_and_missing_clock() {
    assert!(quiet::local_hour("UTC", None).is_err());
    let win = quiet::window(23, 7);
    assert_eq!(quiet::hold("price changed", "watch", 3, win), HoldDecision::Hold);
    assert_eq!(quiet::hold("take medicine", "reminder", 3, win), HoldDecision::Send);
    assert_eq!(quiet::hold("here is your answer", "answer", 3, win), HoldDecision::Send);
    assert_eq!(quiet::hold("payment failed", "watch", 3, win), HoldDecision::Send);
    assert!(quiet::why_now("payment failed", "failure").contains("failed"));

    let dir = TempDir::new("quiet");
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let ch = Arc::new(MockChannel::new());
    let clock = Arc::new(FakeClock::new(NIGHT_UTC));
    let provider = Arc::new(MockProvider::scripted(vec![]));
    let agent = Agent::new(
        10,
        store.clone(),
        provider,
        ch.clone(),
        clock.clone(),
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_timezone("UTC")
    .with_quiet_hours(23, 7);

    // Watch & task held at 03:00; reminder & urgent sent immediately.
    assert!(!agent.autonomous_say("watch ping", "watch", None, None).await);
    assert!(!agent.autonomous_say("report finished", "task", None, None).await);
    assert!(agent.autonomous_say("wake up call", "reminder", None, None).await);
    assert!(agent.autonomous_say("job crashed", "failure", None, None).await);
    assert_eq!(store.held_all().unwrap().len(), 2);
    assert!(ch.texts()[1].contains("quiet hours"));

    // Failed morning send keeps held rows intact.
    clock.set(MORNING_UTC);
    ch.fail_send.store(true, Ordering::SeqCst);
    assert!(!agent.flush_held().await);
    assert_eq!(store.held_all().unwrap().len(), 2);

    // Working morning send batches into one message and clears queue.
    ch.fail_send.store(false, Ordering::SeqCst);
    assert!(agent.flush_held().await);
    assert!(store.held_all().unwrap().is_empty());
    let last = ch.texts().last().unwrap().clone();
    assert!(last.contains("Held while you were asleep (2):"), "{last}");
    assert!(last.contains("watch ping") && last.contains("report finished"), "{last}");
}

#[test]
fn clockskew_and_backonline_behaviors() {
    let dir = TempDir::new("clock");
    let st = SqliteStore::open(dir.path()).unwrap();
    assert!(clockskew::allows_run(&st, 1000.0, 10.0).0);
    // Back jump > 120s holds schedules and emits once per episode.
    assert!(!clockskew::allows_run(&st, 800.0, 20.0).0);
    let l1 = clockskew::line(&st, 800.0, 20.0);
    assert!(l1.contains("moved"), "{l1}");
    assert!(clockskew::line(&st, 800.0, 21.0).is_empty());
    // Drift > 300s from first stamp holds schedules.
    let dir2 = TempDir::new("drift");
    let st2 = SqliteStore::open(dir2.path()).unwrap();
    assert!(clockskew::allows_run(&st2, 1000.0, 10.0).0);
    assert!(!clockskew::allows_run(&st2, 1400.0, 15.0).0);

    // Back-online clean exact vs kill range + implausible/future pulses.
    assert_eq!(backonline::gap_reason(Some("123"), NOON_UTC), "implausible");
    assert_eq!(backonline::gap_reason(Some(&(NOON_UTC + 500.0).to_string()), NOON_UTC), "future");
    let clean = backonline::downtime(
        "clean",
        Some(&(NOON_UTC - 600.0).to_string()),
        Some(&(NOON_UTC - 300.0).to_string()),
        NOON_UTC,
        20.0,
    );
    assert_eq!(clean, Some((300.0, 300.0)));
    let killed = backonline::downtime(
        "killed",
        Some(&(NOON_UTC - 120.0).to_string()),
        None,
        NOON_UTC,
        20.0,
    );
    assert_eq!(killed, Some((100.0, 120.0)));
    assert!(backonline::boot_line(300.0, &[], &[], &[], "", "").contains("5 minutes"));
    assert!(backonline::missed_line("digest", "08:00", "08:00", 2).contains("2 of its runs"));
    assert!(backonline::held_line("digest", "02:00", "07:00").contains("07:00"));
}

#[tokio::test]
async fn heartbeat_and_brief_behaviors() {
    let dir = TempDir::new("hb");
    let st = SqliteStore::open(dir.path()).unwrap();
    let provider = MockProvider::scripted(vec![
        Ok(reply("SILENT")),
        Ok(reply("HEARTBEAT_OK")),
        Ok(reply("Reminder due soon: call dentist.")),
        Ok(reply("Reminder due soon: call dentist.")),
    ]);

    // Quiet hours -> Quiet before reading checklist.
    assert_eq!(
        heartbeat::tick(&st, &provider, "UTC", 23, 7, NIGHT_UTC).await,
        HeartbeatOutcome::Quiet
    );
    // Missing checklist -> NoChecklist.
    assert_eq!(
        heartbeat::tick(&st, &provider, "UTC", 23, 7, NOON_UTC).await,
        HeartbeatOutcome::NoChecklist
    );
    // Comment-only checklist -> empty.
    fs::write(dir.path().join(heartbeat::FILE_NAME), "# Header\n<!-- comment -->\n").unwrap();
    assert!(heartbeat::read_checklist(dir.path()).is_empty());

    // Real checklist: SILENT, HEARTBEAT_OK, Sent, Duplicate.
    heartbeat::ensure_file(dir.path());
    fs::remove_file(dir.path().join(heartbeat::FILE_NAME)).unwrap();
    heartbeat::ensure_file(dir.path());
    assert_eq!(
        heartbeat::tick(&st, &provider, "UTC", 23, 7, NOON_UTC).await,
        HeartbeatOutcome::Silent
    );
    assert_eq!(
        heartbeat::tick(&st, &provider, "UTC", 23, 7, NOON_UTC).await,
        HeartbeatOutcome::Silent
    );
    assert_eq!(
        heartbeat::tick(&st, &provider, "UTC", 23, 7, NOON_UTC).await,
        HeartbeatOutcome::Sent("Reminder due soon: call dentist.".to_string())
    );
    assert_eq!(
        heartbeat::tick(&st, &provider, "UTC", 23, 7, NOON_UTC).await,
        HeartbeatOutcome::Duplicate
    );
    assert!(!heartbeat::is_due(&st, 60, NOON_UTC + 10.0));
    assert!(heartbeat::is_due(&st, 60, NOON_UTC + 3700.0));

    // Brief: empty store produces "".
    let bdir = TempDir::new("brief");
    let bst = SqliteStore::open(bdir.path()).unwrap();
    assert!(brief::build(&bst, "UTC", &[], NOON_UTC).is_empty());
    assert!(!brief::is_due(&bst, true, 8, 0, 23, 7, "UTC", NIGHT_UTC));
    assert!(brief::is_due(&bst, true, 8, 0, 23, 7, "UTC", NOON_UTC));
    bst.kv_set("brief_on", "off").unwrap();
    assert!(!brief::is_due(&bst, true, 8, 0, 23, 7, "UTC", NOON_UTC));
    bst.kv_set("brief_on", "on").unwrap();
    bst.kv_set("brief_at", "13:00").unwrap();
    assert_eq!(brief::scheduled_time(&bst, 8, 0), (13, 0));

    // Approval mentioned once; cap at 900 chars.
    let approvals = vec![("ap-1".to_string(), "approve deploy".to_string())];
    let b1 = brief::build(&bst, "UTC", &approvals, NOON_UTC);
    assert!(b1.contains("approve deploy"), "{b1}");
    let b2 = brief::build(&bst, "UTC", &approvals, NOON_UTC);
    assert!(!b2.contains("approve deploy"), "approval must mention once: {b2}");
    let mut big = brief::BriefSections::default();
    for i in 0..40 {
        big.today.push(format!("Scheduled task item number {i} with extra words here"));
    }
    let rendered = brief::render(&big, brief::CAP);
    assert!(rendered.chars().count() <= brief::CAP, "len={}", rendered.chars().count());
}

#[tokio::test]
async fn mempressure_hysteresis_blocks_delegate_and_resumes_v54_v55() {
    let dir = TempDir::new("mem");
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let probe = Arc::new(FakeProbe(Mutex::new(MemReading {
        ok: true,
        limit_mb: 1000,
        limit_from: "cgroup memory.max".to_string(),
        rss_mb: 900,
        used_percent: Some(90.0),
        available_mb: 100,
    })));
    let guard = Arc::new(
        MemGuard::new(store.clone(), probe.clone(), 85, 70)
            .with_recheck(Duration::from_millis(20)),
    );

    // Unreadable reading keeps prior state.
    assert_eq!(
        mempressure::decide(
            &MemReading {
                ok: false,
                limit_mb: 0,
                limit_from: "unknown".to_string(),
                rss_mb: 0,
                used_percent: None,
                available_mb: 0,
            },
            85,
            70,
            MemState::Paused,
        ),
        MemState::Paused
    );

    let ch = Arc::new(MockChannel::new());
    let clock = Arc::new(FakeClock::new(NOON_UTC));
    let provider = Arc::new(MockProvider::scripted(vec![Ok(reply("done\nSTATUS: DONE"))]));
    let agent = Agent::new(
        10,
        store.clone(),
        provider,
        ch.clone(),
        clock,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_mem_guard(Arc::clone(&guard));

    // Pause announced once, naming limit source and resume mark.
    assert_eq!(agent.tick_mempressure().await, Some(MemState::Paused));
    assert_eq!(store.kv_get(mempressure::KV_STATE).unwrap().as_deref(), Some("paused"));
    assert_eq!(ch.texts().len(), 1);
    assert!(ch.texts()[0].contains("cgroup memory.max"), "{}", ch.texts()[0]);
    assert!(ch.texts()[0].contains("70%"), "{}", ch.texts()[0]);

    // A job asked for now is taken but not started, and that is said once,
    // naming the limit and what is held.
    let tid = agent
        .delegate_task_direct("Heavy report", "build it", None, OWNER, None, false)
        .unwrap();
    tokio::time::sleep(Duration::from_millis(100)).await;
    let row = store.task_get(tid).unwrap().unwrap();
    assert_eq!(row.status, "waiting");
    assert_eq!(ch.texts().len(), 2, "{:?}", ch.texts());
    let said = ch.texts()[1].clone();
    assert!(said.contains("cgroup memory.max") && said.contains("Heavy report"), "{said}");

    // Between 70% and 85%: stays paused (hysteresis).
    *probe.0.lock().unwrap() = MemReading {
        ok: true,
        limit_mb: 1000,
        limit_from: "cgroup memory.max".to_string(),
        rss_mb: 750,
        used_percent: Some(75.0),
        available_mb: 250,
    };
    assert_eq!(agent.tick_mempressure().await, Some(MemState::Paused));

    // Drops to <= 70%: auto-resumes without restart and allows delegation.
    *probe.0.lock().unwrap() = MemReading {
        ok: true,
        limit_mb: 1000,
        limit_from: "cgroup memory.max".to_string(),
        rss_mb: 600,
        used_percent: Some(60.0),
        available_mb: 400,
    };
    assert_eq!(agent.tick_mempressure().await, Some(MemState::Ok));
    // The held job starts by itself and finishes.
    assert!(agent.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "done");
}

#[tokio::test]
async fn loops_registry_supervision_and_jcode_helpers() {
    let dir = TempDir::new("loops");
    let st = SqliteStore::open(dir.path()).unwrap();
    let specs = vec![LoopSpec {
        name: "alive",
        label: "the liveness loop",
        does: "pulse",
        stale_s: 60.0,
        period_s: 20.0,
    }];
    let reg = LoopRegistry::new(1000.0, specs);
    reg.waiting("alive", "sleeping", Some(120.0));
    assert_eq!(reg.stale_limit("alive"), 180.0);
    // Beat clears declared idle wait so a wedged loop cannot hide behind it.
    reg.beat("alive", 1050.0);
    assert_eq!(reg.stale_limit("alive"), 80.0);
    assert_eq!(reg.stuck(1200.0)[0].status, LoopStatus::RunningStale);
    reg.flush_to_store(&st, 1200.0);
    assert!(st.kv_get(loops::KV_LOOPS_STATE).unwrap().is_some());
    assert!(st.kv_get(&format!("{}alive", loops::KV_STUCK_PREFIX)).unwrap().is_some());

    // spawn_supervised restarts after error and stops cleanly on shutdown.
    let clock = Arc::new(FakeClock::new(1000.0));
    let shutdown = InterruptSignal::new();
    let attempts = Arc::new(AtomicUsize::new(0));
    let a_c = Arc::clone(&attempts);
    let handle = loops::spawn_supervised(
        "alive",
        reg.clone(),
        clock,
        shutdown.clone(),
        3,
        move |_r, sd| {
            let a_c = Arc::clone(&a_c);
            async move {
                let n = a_c.fetch_add(1, Ordering::SeqCst);
                if n == 0 {
                    return Err("boom".to_string());
                }
                sd.fire();
                Ok(())
            }
        },
    );
    handle.await.unwrap();
    assert_eq!(attempts.load(Ordering::SeqCst), 2);

    // jcode-swarm-core helpers.
    assert_eq!(
        loops::derive_task_label("##  Compare   desks:  \nmore lines"),
        Some("Compare desks".to_string())
    );
    let tail = loops::recent_output_tail(["first chunk", "second chunk ₹₹₹ end"].into_iter(), 4).unwrap();
    assert!(tail.contains("end"), "{tail}");

    // jcode-compaction-core helpers: ID-matched backward walk with interleaved user message.
    let msgs = vec![
        Message::assistant_with_tools(
            "",
            vec![ToolCall {
                id: "call_1".to_string(),
                kind: "function".to_string(),
                function: ToolCallFunction {
                    name: "fetch".to_string(),
                    arguments: "{}".to_string(),
                },
            }],
        ),
        Message::user("interleaved steering note"),
        Message::tool("call_1", "fetched result"),
        Message::assistant("done"),
    ];
    assert_eq!(compact::safe_compaction_cutoff_by_id(&msgs, 2), 0);
    let unmatched = vec![Message::user("hi"), Message::tool("missing_id", "orphan")];
    assert_eq!(compact::safe_compaction_cutoff_by_id(&unmatched, 1), 0);

    // Head+tail UTF-8-safe truncation keeps start and trailing error.
    let long = format!("HEADER {} {} TRAILING_ERROR", "é".repeat(120), "x".repeat(400));
    let trunc = compact::truncate_tool_result_head_tail(&long, 120);
    assert!(trunc.starts_with("HEADER") && trunc.ends_with("TRAILING_ERROR"), "{trunc}");
    assert!(trunc.contains("bytes omitted"), "{trunc}");
    let _ = Role::Assistant;
}

#[tokio::test]
async fn key_out_report_v66_v72_and_silent_schedule_v85_and_phase5_tools() {
    let dir = TempDir::new("phase5");
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let ch = Arc::new(MockChannel::new());
    let clock = Arc::new(FakeClock::new(NOON_UTC));
    let provider = Arc::new(MockProvider::scripted(vec![
        // Silent schedule produces a bare promise -> stays silent (V85).
        Ok(reply("I will check that later.")),
        // Failing silent schedule still delivers failure.
        Err(ProviderError::AllDown {
            retry_after_secs: 60.0,
            provider: "mock".to_string(),
            model: "mock-1".to_string(),
            reason: "rate limit".to_string(),
            permanent: false,
            kind: "quota".to_string(),
        }),
        // Tool calls for Phase 5 front tools.
        Ok(tool_call_reply("r1", "set_reminder", json!({"text": "call Sam", "when": "in 2 hours"}))),
        Ok(tool_call_reply("r2", "list_reminders", json!({}))),
        Ok(tool_call_reply("s1", "schedule_job", json!({"text": "Daily check", "cron": "0 8 * * *"}))),
        Ok(tool_call_reply("s2", "list_schedules", json!({}))),
        Ok(tool_call_reply("i1", "incidents_list", json!({}))),
        Ok(tool_call_reply("i2", "incident_ack", json!({"id": 1}))),
        Ok(reply("All scheduled and acknowledged.")),
    ]));
    let agent = Agent::new(
        10,
        store.clone(),
        provider,
        ch.clone(),
        clock.clone(),
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_timezone("UTC")
    .with_quiet_hours(23, 7);

    // V66/V72: key-out reports label, exact reset date/time, running job, and fallback once per day.
    store
        .task_create("Write memo", "draft memo", None, 0, None, NOON_UTC)
        .unwrap();
    let evs = vec![KeyOutEvent {
        label: "nim".to_string(),
        until: 1_766_707_200.0, // 2025-12-26 00:00 UTC
        reason: "daily allowance exhausted".to_string(),
        fallback: Some("nim-k2".to_string()),
    }];
    assert_eq!(agent.say_key_out(evs.clone()).await, 1);
    assert_eq!(agent.say_key_out(evs).await, 0, "must emit once per (label, reset_day)");
    let key_msg = ch.texts()[0].clone();
    assert!(key_msg.contains("nim key"), "{key_msg}");
    assert!(key_msg.contains("2025-12-26 00:00 UTC"), "{key_msg}");
    assert!(key_msg.contains("\"Write memo\" now runs on nim-k2"), "{key_msg}");

    // V85: silent schedule producing a promise delivers NOTHING, keeps run row.
    let sid = store
        .schedule_add(Some(3600), NOON_UTC - 10.0, "Silent check", None, false, "owner", "owner", false)
        .unwrap();
    store.schedule_set_options(sid, "", "silent").unwrap();
    let sent_before = ch.texts().len();
    assert_eq!(agent.tick_schedules().await, 1);
    assert_eq!(ch.texts().len(), sent_before, "silent promise must stay silent");
    assert_eq!(store.schedule_runs(sid, 1).unwrap()[0].status, "ok");

    // Failing silent schedule STILL notifies owner and records an incident.
    store
        .schedule_advance(sid, NOON_UTC - 5.0, NOON_UTC - 10.0, "ok", false)
        .unwrap();
    assert_eq!(agent.tick_schedules().await, 1);
    assert_eq!(ch.texts().len(), sent_before + 1);
    assert!(ch.texts().last().unwrap().contains("failed"));
    assert_eq!(store.incidents_open().unwrap().len(), 1);

    // Phase 5 front tools end-to-end.
    agent
        .process_batch(vec![owner_msg(1, "set up my reminder and daily check")])
        .await;
    assert_eq!(store.reminders_upcoming(10).unwrap().len(), 1);
    assert_eq!(store.schedules_active().unwrap().len(), 2);
    assert!(store.incidents_open().unwrap()[0].acked.is_some());
}

#[test]
fn test_v06_rust_unit_is_one_bounded_process_for_a_small_vps() {
    let unit_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .join("deploy/stick-rust.service");
    let unit = fs::read_to_string(&unit_path)
        .unwrap_or_else(|e| panic!("missing {}: {e}", unit_path.display()));
    // One binary process, restarted on failure, and capped for a small VPS.
    assert_eq!(unit.matches("ExecStart=").count(), 1, "{unit}");
    assert!(unit.contains("ExecStart=/opt/stick/bin/stick"), "{unit}");
    assert!(unit.contains("Restart=always"), "{unit}");
    // The cap covers the commands the agent runs too, as the Python unit does.
    assert!(unit.contains("MemoryMax=350M"), "{unit}");
    assert!(!unit.contains("python"), "Rust unit must not run Python: {unit}");
}

#[test]
fn test_v06_small_vps_one_process_capped_and_lean() {
    let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
    let unit = fs::read_to_string(manifest.join("../../../deploy/stick-rust.service"))
        .expect("deploy/stick-rust.service must exist");
    // One process: a single ExecStart, managed by systemd.
    assert_eq!(unit.matches("ExecStart=").count(), 1, "one agent process: {unit}");
    assert!(unit.contains("Type=simple"));
    assert!(unit.contains("Restart=always"));
    // Capped well under the 2 GB VPS target.
    let mem_line = unit
        .lines()
        .find(|l| l.trim_start().starts_with("MemoryMax="))
        .expect("MemoryMax must be set");
    let mem_mb: u64 = mem_line
        .trim_start()
        .trim_start_matches("MemoryMax=")
        .trim_end_matches('M')
        .parse()
        .expect("MemoryMax in MB");
    assert!(mem_mb > 0 && mem_mb < 2048, "cap must fit a 2 GB box: {mem_mb}");
    // Request bodies and briefs stay bounded so the box stays lean.
    assert!(stick_integrations::appapi::MAX_BODY <= 20 * 1024 * 1024);
    assert!(brief::CAP <= 900);
}

#[test]
fn the_memory_limit_is_the_services_own_v55() {
    let dir = TempDir::new("cgroup");
    let service = dir.path().join("system.slice/stick.service");
    fs::create_dir_all(&service).unwrap();
    fs::write(service.join("memory.max"), "367001600\n").unwrap();
    fs::write(dir.path().join("system.slice/memory.max"), "max\n").unwrap();
    let own = "0::/system.slice/stick.service\n";
    assert_eq!(mempressure::cgroup_limit_bytes(dir.path(), own), Some(367_001_600));
    // A tighter parent wins, and no cap anywhere is said as none.
    fs::write(dir.path().join("system.slice/memory.max"), "104857600").unwrap();
    assert_eq!(mempressure::cgroup_limit_bytes(dir.path(), own), Some(104_857_600));
    assert_eq!(mempressure::cgroup_limit_bytes(&service.join("none"), "0::/"), None);
}

#[test]
fn a_restart_or_a_corrected_clock_does_not_hold_the_upkeep_for_good() {
    let dir = TempDir::new("clock-boot");
    let st = SqliteStore::open(dir.path()).unwrap();
    let at = |wall: f64, mono: f64, boot: &str| clockskew::observe_boot(&st, wall, mono, boot).state;
    assert_eq!(at(1_000.0, 50_000.0, "a"), "ok");
    // Off for two days, then up again: uptime starts over and that is fine.
    assert_eq!(at(173_800.0, 30.0, "b"), "ok");
    assert_eq!(at(173_860.0, 90.0, "b"), "ok");
    // The clock is stepped forward a day, then stays steady: held, then ok.
    assert_eq!(at(260_320.0, 150.0, "b"), "jumped");
    assert_eq!(at(260_380.0, 210.0, "b"), "jumped");
    assert_eq!(at(260_450.0, 280.0, "b"), "ok");
    assert_eq!(at(260_510.0, 340.0, "b"), "ok");
}

#[tokio::test]
async fn a_reminder_still_fires_after_the_clock_moves_and_the_upkeep_waits() {
    let dir = TempDir::new("clock-held");
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let ch = Arc::new(MockChannel::new());
    let clock = Arc::new(FakeClock::new(NOON_UTC));
    let agent = Agent::new(
        10,
        store.clone(),
        Arc::new(MockProvider::scripted(vec![])),
        ch.clone(),
        clock.clone(),
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    );
    assert!(agent.upkeep_allowed().await);
    agent.tick_schedules().await;
    // Two hours pass on the wall clock alone, which the guard cannot explain.
    clock.set(NOON_UTC + 7200.0);
    store
        .schedule_add(None, NOON_UTC + 7000.0, "Ring Sam", None, true, "owner", "owner", false)
        .unwrap();
    assert!(!agent.upkeep_allowed().await);
    assert!(!agent.upkeep_allowed().await);
    assert_eq!(agent.tick_schedules().await, 1);
    let texts = ch.texts();
    assert_eq!(texts.iter().filter(|t| t.contains("clock:")).count(), 1, "{texts:?}");
    // The reminder ran (the model here just answers "ok") and is used up.
    assert_eq!(texts.len(), 2, "{texts:?}");
    assert!(store.schedules_due(NOON_UTC + 7200.0).unwrap().is_empty());
}

/// Answers from a script and keeps what it was asked.
struct Recording {
    inner: MockProvider,
    seen: Mutex<Vec<String>>,
}

#[async_trait]
impl Provider for Recording {
    fn name(&self) -> &str {
        "mock"
    }
    fn model(&self) -> &str {
        "mock-1"
    }
    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
        let all: Vec<&str> = req.messages.iter().map(|m| m.content.as_str()).collect();
        self.seen.lock().unwrap().push(all.join("\n"));
        self.inner.chat(req).await
    }
}

#[tokio::test]
async fn a_queued_job_survives_a_restart_with_the_same_limits() {
    let dir = TempDir::new("queued-restart");
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let probe = Arc::new(FakeProbe(Mutex::new(MemReading {
        ok: true,
        limit_mb: 1000,
        limit_from: "cgroup memory.max".to_string(),
        rss_mb: 900,
        used_percent: Some(90.0),
        available_mb: 100,
    })));
    let before = Agent::new(
        10,
        store.clone(),
        Arc::new(MockProvider::scripted(vec![])),
        Arc::new(MockChannel::new()),
        Arc::new(FakeClock::new(NOON_UTC)),
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_mem_guard(Arc::new(MemGuard::new(store.clone(), probe, 85, 70)));
    // A job from a webhook, still waiting for memory when the process ends.
    let tid = before
        .delegate_task_direct("Read the push", "open the page it names", None, OWNER, None, true)
        .unwrap();
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "waiting");

    let model = Arc::new(Recording {
        inner: MockProvider::scripted(vec![
            Ok(tool_call_reply("c1", "browser_open", json!({"url": "https://example.com"}))),
            Ok(reply("done\nSTATUS: DONE")),
        ]),
        seen: Mutex::new(Vec::new()),
    });
    let after = Agent::new(
        10,
        store.clone(),
        model.clone(),
        Arc::new(MockChannel::new()),
        Arc::new(FakeClock::new(NOON_UTC)),
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    );
    after.recover_interrupted_tasks().await;
    assert!(after.wait_for_workers(Duration::from_secs(5)).await);
    assert_eq!(store.task_get(tid).unwrap().unwrap().status, "done");
    let seen = model.seen.lock().unwrap().join("\n---\n");
    assert!(seen.contains("Handed browser_open off to the owner role"), "{seen}");
}

#[tokio::test]
async fn quiet_hours_run_his_times_and_only_delay_ours() {
    let dir = TempDir::new("quiet-times");
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let ch = Arc::new(MockChannel::new());
    let clock = Arc::new(FakeClock::new(NIGHT_UTC));
    let agent = Agent::new(
        10,
        store.clone(),
        Arc::new(MockProvider::scripted(vec![])),
        ch.clone(),
        clock.clone(),
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    )
    .with_timezone("UTC")
    .with_quiet_hours(23, 7);
    store
        .schedule_add(None, NIGHT_UTC - 10.0, "Ring Sam", None, true, "owner", "owner", false)
        .unwrap();
    store
        .schedule_add(None, NIGHT_UTC - 10.0, "Tidy the notes", None, true, "model", "model", false)
        .unwrap();
    agent.tick_schedules().await;
    let left = store.schedules_active().unwrap();
    assert_eq!(left.len(), 1, "his one-off ran: {left:?}");
    assert_eq!(left[0].text, "Tidy the notes");
    assert!(left[0].next_due > NIGHT_UTC && left[0].next_due <= MORNING_UTC, "{left:?}");
    clock.set(MORNING_UTC);
    agent.tick_schedules().await;
    assert!(store.schedules_active().unwrap().is_empty(), "the held one ran in the morning");
}
