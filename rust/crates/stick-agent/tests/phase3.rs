//! Phase 3 behavioral test suite covering VISION.md:
//! - V32: compaction preserves owner words across repeated passes & falls back
//! - V36: tag questions never write via auto-remember
//! - V37: decisions ledger flow & system-prompt injection
//! - V38–V45: pinned 17-guard evidence chain, missing guard refusal, no
//!   withdrawal after verify_line, unusable page removed + URL named, plain
//!   condition report, dynamic markers, fresh fetch beats stored copy, no
//!   "I checked" on delegated replies
//! - V46–V47: stored origin rules, research presentation & figure checking
//! - V48: likeliest reading, destructive guard, two-candidate pick, typo order,
//!   correction folding
//! - V49–V50: six result-word gates & tentative-fact trust mark

use async_trait::async_trait;
use serde_json::json;
use std::collections::VecDeque;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use stick_agent::compact;
use stick_agent::evidence::{
    is_destructive_order, likeliest_reading, missing_referent, plain_condition_report,
    run_evidence_chain, run_evidence_chain_with_order, verify_result_claims, format_result_claim,
    EvidenceWhere, MemoryRoute, MemoryTrustState, ReadingDecision, ResultWord, TurnEvidence,
    EVIDENCE_ORDER,
};
use stick_agent::figures;
use stick_agent::lookup::{self, Band, LookupClass, Origin, Proposition};
use stick_agent::research::{self, ResearchBrief, ResearchExcerpt, ResearchSource};
use stick_agent::sources::{self, SourceLedger};
use stick_agent::Agent;
use stick_core::signals::new_soft_interrupt_queue;
use stick_core::types::ToolCallFunction;
use stick_core::{
    Channel, ChannelError, ChatRequest, ChatResponse, FakeClock, InboundEvent, InboundKind,
    InterruptSignal, MemoryWriteRequest, Message, OutboundMessage, Provider, ProviderError,
    SendReceipt, Store, ToolCall,
};
use stick_store::SqliteStore;

static DIR_SEQ: AtomicU64 = AtomicU64::new(3000);
const OWNER: i64 = 424242;
const NOW: f64 = 1_766_000_000.0;

struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let id = DIR_SEQ.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-p3-agent-{label}-{}-{id}",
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
}

impl MockChannel {
    fn new() -> Self {
        Self {
            sent: Mutex::new(Vec::new()),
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
    requests: Mutex<Vec<ChatRequest>>,
    replies: Mutex<VecDeque<Result<ChatResponse, ProviderError>>>,
    window: usize,
}

impl MockProvider {
    fn scripted(items: Vec<Result<ChatResponse, ProviderError>>) -> Self {
        Self {
            requests: Mutex::new(Vec::new()),
            replies: Mutex::new(VecDeque::from(items)),
            window: 0,
        }
    }
    fn scripted_with_window(
        items: Vec<Result<ChatResponse, ProviderError>>,
        window: usize,
    ) -> Self {
        Self {
            requests: Mutex::new(Vec::new()),
            replies: Mutex::new(VecDeque::from(items)),
            window,
        }
    }
    fn requests(&self) -> Vec<ChatRequest> {
        self.requests.lock().unwrap().clone()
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
    fn context_window(&self) -> usize {
        self.window
    }
    async fn chat(&self, req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
        self.requests.lock().unwrap().push(req.clone());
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
        ts: Some(NOW),
        attachment: None,
    }
}

fn make_agent(
    label: &str,
    provider: Arc<MockProvider>,
) -> (TempDir, Arc<SqliteStore>, Arc<MockChannel>, Agent) {
    let dir = TempDir::new(label);
    let store = Arc::new(SqliteStore::open(dir.path()).unwrap());
    let channel = Arc::new(MockChannel::new());
    let clock = Arc::new(FakeClock::new(NOW));
    let agent = Agent::new(
        20,
        store.clone(),
        provider,
        channel.clone(),
        clock,
        InterruptSignal::new(),
        new_soft_interrupt_queue(),
    );
    (dir, store, channel, agent)
}

fn trace_events(data_dir: &Path) -> Vec<serde_json::Value> {
    let p = data_dir.join("log.jsonl");
    let Ok(body) = fs::read_to_string(p) else {
        return Vec::new();
    };
    body.lines()
        .filter_map(|ln| serde_json::from_str(ln).ok())
        .collect()
}

#[test]
fn test_v32_compaction_preserves_owner_words_across_passes_and_falls_back() {
    // Pass 1: owner condition sits in middle, gets carried verbatim.
    let mut msgs = vec![
        Message::system("sys"),
        Message::user("Book a flight to Goa"),
        Message::user("when the fare is above Rs 9,000 ask me first"),
        Message::assistant("Searching flights."),
        Message::user("prefer morning departures"),
        Message::assistant("Checking Indigo 6E-123 with PNR AB12CD."),
        Message::assistant("Step 1 done."),
        Message::assistant("Step 2 done."),
        Message::assistant("Step 3 done."),
        Message::assistant("Step 4 done."),
    ];
    let (pass1, ok1) = compact::compact_messages(
        &msgs,
        100,
        false,
        Some("## Goal\nBook Goa flight.\n## Facts\nPNR AB12CD.\n## Pending\nCheck fare.\n## Unverified\nNone."),
    );
    assert!(ok1);
    let ckpt1 = pass1[2].content.clone();
    assert!(ckpt1.contains("when the fare is above Rs 9,000 ask me first"), "{ckpt1}");
    assert!(ckpt1.contains(compact::OVERRIDE_LINE), "{ckpt1}");

    // Pass 2: previous checkpoint enters `middle`; verbatim words survive AND
    // prior Facts/PNR get reserved space in `render_middle`.
    msgs = pass1;
    msgs.push(Message::assistant("Step 5 done."));
    msgs.push(Message::assistant("Step 6 done."));
    msgs.push(Message::assistant("Step 7 done."));
    msgs.push(Message::assistant("Step 8 done."));
    let rendered = compact::render_middle(&msgs[2..6], 400);
    assert!(rendered.contains("PNR AB12CD"), "{rendered}");

    // Invalid/failed summary falls back deterministically to `fold_steps`.
    let (pass2, ok2) = compact::compact_messages(&msgs, 100, false, Some("short"));
    assert!(ok2);
    let ckpt2 = pass2[2].content.clone();
    assert!(ckpt2.contains("## Goal"), "{ckpt2}");
    assert!(ckpt2.contains("when the fare is above Rs 9,000 ask me first"), "{ckpt2}");

    // Cache-edge timing formula.
    assert!(compact::edge_delay_s(10.0).is_none());
    assert_eq!(compact::edge_delay_s(60.0), Some(50.0));
}

#[tokio::test]
async fn test_v36_tag_question_never_writes_via_auto_remember() {
    let provider = Arc::new(MockProvider::scripted(vec![
        Ok(reply("fact: the boiler service is on Tuesday")),
        Ok(reply("fact: the boiler service is on Tuesday")),
        Ok(reply("fact: the boiler service is on Tuesday")),
    ]));
    let (_dir, store, _ch, agent) = make_agent("tagq", provider);

    for q in [
        "the boiler service is on Tuesday, isn't it",
        "the boiler service is on Tuesday, right",
        "the plumber comes at 9, doesn't he",
        "the boiler service is on Tuesday, isn't it?",
    ] {
        agent.auto_remember(q, Some(1)).await;
        agent.auto_remember_apply(q, Some(1), "fact: the boiler service is on Tuesday");
    }
    assert!(store.memory_all_raw(10).unwrap().is_empty());

    // Statement with comma and remember-in-question-clothing DO write.
    agent.auto_remember_apply(
        "the boiler service is on Tuesday, the plumber said so",
        Some(2),
        "fact: the boiler service is on Tuesday",
    );
    agent.auto_remember_apply(
        "can you remember the boiler service is on Tuesday?",
        Some(3),
        "fact: the boiler service is on Tuesday",
    );
    let rows = store.memory_all_live(10).unwrap();
    assert!(!rows.is_empty());
    assert!(rows.iter().any(|r| r.text.contains("Tuesday")));
}

#[tokio::test]
async fn test_v37_decisions_ledger_flow_and_prompt_injection() {
    let provider = Arc::new(MockProvider::scripted(vec![Ok(reply(
        "You decided the 80k MacBook, because the battery matters most.",
    ))]));
    let (_dir, store, _ch, agent) = make_agent("decisions", Arc::clone(&provider));

    // Question records no decision.
    agent.auto_remember_apply(
        "should we go with the MacBook?",
        Some(3),
        "decision: buy the 80k MacBook | about laptop | because the battery matters most",
    );
    assert!(store.decisions(None, true, 10).unwrap().is_empty());

    // Decision not in owner's words is dropped.
    agent.auto_remember_apply(
        "let's go with the 80k MacBook, the battery matters most",
        Some(7),
        "decision: sell the car | about car",
    );
    assert!(store.decisions(None, true, 10).unwrap().is_empty());

    // Stated decision lands in `decisions` ledger, NOT `memory`.
    agent.auto_remember_apply(
        "let's go with the 80k MacBook, the battery matters most",
        Some(7),
        "decision: buy the 80k MacBook | about laptop | because the battery matters most",
    );
    assert!(store.memory_all_raw(10).unwrap().is_empty());
    let decs = store.decisions(None, true, 10).unwrap();
    assert_eq!(decs.len(), 1);
    assert_eq!(decs[0].decision, "buy the 80k MacBook");
    assert_eq!(decs[0].why.as_deref(), Some("the battery matters most"));
    assert_eq!(decs[0].source_message_id, Some(7));

    // Asking "what did we decide about the laptop?" injects ledger row into system prompt.
    agent
        .process_batch(vec![owner_msg(8, "what did we decide about the laptop?")])
        .await;
    let sys_text: String = provider.requests()[0]
        .messages
        .iter()
        .filter(|m| m.role == stick_core::Role::System)
        .map(|m| m.content.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(sys_text.contains("Decision on"), "{sys_text}");
    assert!(sys_text.contains("80k MacBook"), "{sys_text}");
    assert!(sys_text.contains("because the battery matters most"), "{sys_text}");
    assert!(sys_text.contains("his message #7"), "{sys_text}");
}

#[test]
fn test_v39_v40_chain_order_missing_guard_and_no_withdrawal() {
    let expected = [
        "injected",
        "check_back_promise",
        "reminder_claim",
        "flight_origin",
        "running_names",
        "unchecked_absence",
        "verify_line",
        "unread_pages",
        "unheld_sources",
        "page_absence",
        "unverified_limits",
        "stripped_aggregates",
        "unearned_counts",
        "expired_offers",
        "price_asof",
        "rule_clash",
        "figure_correction",
        "sources_footer",
    ];
    assert_eq!(EVIDENCE_ORDER, expected);

    let ev = TurnEvidence {
        fetched_ok: true,
        fetched_hosts: vec!["example.org".to_string()],
        read_urls: vec!["https://example.org/fare".to_string()],
        ..Default::default()
    };
    let (out, trace) =
        run_evidence_chain_with_order("The fare is 4,200 rupees.", &ev, EvidenceWhere::Front, &EVIDENCE_ORDER)
            .unwrap();
    assert_eq!(trace.as_slice(), expected.as_slice());
    assert_eq!(
        out.matches("Checked against: example.org (read this turn).").count(),
        1,
        "{out}"
    );

    // Missing guard is refused with an error naming it.
    let err = run_evidence_chain_with_order(
        "x",
        &ev,
        EvidenceWhere::Front,
        &EVIDENCE_ORDER[..EVIDENCE_ORDER.len() - 1],
    )
    .unwrap_err();
    assert!(err.contains("sources_footer"), "{err}");

    // Sources footer is idempotent, drops unheld URLs, caps at 8 lines.
    let mut ledger = SourceLedger::new();
    for i in 0..10 {
        ledger.note(&format!("https://ok.example/p{i}"), "", "fetch");
    }
    let once = sources::apply("Answer.\n\nSources:\n- https://fake.example/nope", &ledger);
    let twice = sources::apply(&once, &ledger);
    assert_eq!(once, twice);
    assert!(!once.contains("fake.example"));
    assert!(once.contains("and 2 more pages read"));
}

#[test]
fn test_v41_v42_unread_page_removed_and_plain_condition_report() {
    let ev = TurnEvidence {
        unusable_pages: vec![(
            "https://blocked.example/guide".to_string(),
            "HTTP 403 paywall".to_string(),
        )],
        ..Default::default()
    };
    let out = run_evidence_chain(
        "According to https://blocked.example/guide the limit is 50. Keep this note.",
        &ev,
        EvidenceWhere::Front,
    );
    assert!(!out.contains("the limit is 50"), "{out}");
    assert!(out.contains("Could not read https://blocked.example/guide"), "{out}");
    assert!(out.contains("403"), "{out}");
    assert!(out.contains("Keep this note."), "{out}");

    // V42: condition report comes strictly from the tested value, no error type names.
    let msg = plain_condition_report("http://127.0.0.1:8000", "loopback address is blocked");
    assert_eq!(msg, "http://127.0.0.1:8000: loopback address is blocked.");
    assert!(!msg.contains("ValueError") && !msg.contains("arg_name"));
}

#[test]
fn test_v38_v43_v44_v45_markers_fresh_fetch_and_delegated_rule() {
    // V43: unverified live claim gets dynamic subject-based marker (never constant).
    let no_fetch = TurnEvidence::default();
    let diesel = run_evidence_chain("The diesel price is Rs 98.", &no_fetch, EvidenceWhere::Front);
    let gold = run_evidence_chain("The gold price is Rs 7200.", &no_fetch, EvidenceWhere::Front);
    assert!(diesel.contains("I have not checked it") && diesel.contains("Diesel"), "{diesel}");
    assert!(gold.contains("I have not checked it") && gold.contains("Gold"), "{gold}");
    assert_ne!(diesel, gold);

    // Search-only yields quoted marker.
    let searched = TurnEvidence {
        searched: true,
        ..Default::default()
    };
    let q_out = run_evidence_chain("The diesel price is Rs 98.", &searched, EvidenceWhere::Front);
    assert!(q_out.contains(lookup::QUOTED_CLAUSE), "{q_out}");

    // V44: fresh fetch beats stored copy and drops stale "not checked" marker.
    let fetched = TurnEvidence {
        fetched_ok: true,
        fetched_hosts: vec!["rates.example".to_string()],
        ..Default::default()
    };
    let f_out = run_evidence_chain(
        "The diesel price is Rs 99 (not checked). Treat that as unverified.",
        &fetched,
        EvidenceWhere::Front,
    );
    assert!(f_out.contains("99"), "{f_out}");
    assert!(!f_out.to_ascii_lowercase().contains("not checked"), "{f_out}");
    assert!(!f_out.to_ascii_lowercase().contains("unverified"), "{f_out}");
    assert!(f_out.contains("Checked against: rates.example (read this turn)."), "{f_out}");

    // V45: delegated answer carries NO "I checked" / "Checked against:" marker.
    let d_out = run_evidence_chain(
        "I checked the fares and found Rs 4,200.\nChecked against: airline.example (read this turn).",
        &fetched,
        EvidenceWhere::Delegated,
    );
    assert!(!d_out.to_ascii_lowercase().contains("i checked"), "{d_out}");
    assert!(!d_out.contains("Checked against:"), "{d_out}");
}

#[test]
fn test_v46_v47_origin_rules_and_research_presentation() {
    // V46: dream/peer -> Unknown (not evidence); his word cannot fill L as cached truth.
    assert_eq!(lookup::origin_of(Some("chat"), Some("owner")), Origin::HisWord);
    assert_eq!(lookup::origin_of(Some("tool"), Some("web")), Origin::Page);
    assert_eq!(lookup::origin_of(Some("dream"), Some("agent")), Origin::Unknown);
    assert_eq!(lookup::origin_of(Some("chat"), Some("peer")), Origin::Unknown);

    let his_price = Proposition {
        text: "diesel price".to_string(),
        cls: LookupClass::L,
        band: Some(Band::Intraday),
        stored_value: Some("92.40".to_string()),
        stored_age_days: Some(0.1),
        stored_origin: Origin::HisWord,
        ..Default::default()
    };
    let dec_l = lookup::decide(&his_price);
    assert!(dec_l.fetch, "his word must trigger live fetch for class L: {dec_l:?}");

    let page_as_his = Proposition {
        text: "my note".to_string(),
        cls: LookupClass::R,
        stored_value: Some("abc".to_string()),
        stored_origin: Origin::Page,
        ..Default::default()
    };
    assert_eq!(lookup::decide(&page_as_his).state, Some("unknown"));

    // V47: figures compare by value and unit; model numbers stay checked too
    // (mirroring Python figures.py: "17" in "iOS 17" is a figure, not dropped).
    let f_claim = figures::figures("The Pixel 9 costs $1,299");
    let f_page = figures::figures("Pixel 9 price: 1299 dollars");
    assert!(figures::missing(&f_claim, &f_page).is_empty());
    assert!(!figures::missing(&f_claim, &figures::figures("Pixel 8 price: 1299 dollars")).is_empty());

    let brief = ResearchBrief {
        question: "best phone price".to_string(),
        sources: vec![
            ResearchSource {
                sid: "S1".to_string(),
                url: "https://shop.example/pixel".to_string(),
                title: "Pixel Spec".to_string(),
                ok: true,
                reason: String::new(),
            },
            ResearchSource {
                sid: "S2".to_string(),
                url: "https://wall.example/paywall".to_string(),
                title: String::new(),
                ok: false,
                reason: "HTTP 403".to_string(),
            },
        ],
        excerpts: vec![ResearchExcerpt {
            sid: "S1".to_string(),
            url: "https://shop.example/pixel".to_string(),
            text: "The Pixel 9 costs 799 dollars and has a bright screen.".to_string(),
        }],
        pick: Some("Pixel 9".to_string()),
        why: Some("lowest verified price among pages read".to_string()),
    };
    let formatted = research::format_research_answer(&brief);
    assert!(formatted.contains("What I read (1): Pixel Spec"), "{formatted}");
    assert!(formatted.contains("Pick: Pixel 9."), "{formatted}");
    assert!(formatted.contains("Why: lowest verified price"), "{formatted}");
    assert!(formatted.contains("https://shop.example/pixel"), "{formatted}");

    let check = research::check_research_claims(
        &brief,
        &[
            "The Pixel 9 costs 1299 dollars",
            "The Pixel 9 costs $799",
        ],
    );
    assert_eq!(check.refused.len(), 1);
    assert!(check.refused[0].why.contains("1299") && check.refused[0].why.contains("799"));
    assert_eq!(check.grounded.len(), 1);
    assert!(check.grounded[0].single);
}

#[tokio::test]
async fn test_v48_likeliest_reading_destructive_guard_and_correction_fold() {
    // Helper contract (including send-to-person).
    for destructive in [
        "order the old draft",
        "buy the old draft",
        "delete the old draft",
        "cancel the old draft",
        "send it to Priya",
        "book the old draft",
    ] {
        assert!(is_destructive_order(destructive), "{destructive}");
    }
    for safe in [
        "send me the old draft again",
        "show me the old draft",
        "compare the old draft with the new one",
    ] {
        assert!(!is_destructive_order(safe), "{safe}");
    }
    assert!(missing_referent("remnd me tmrw at 9 to cal the dentst").is_none());

    // 1. One candidate on disk -> acts directly, names reading on line 1, traces referent_read_taken.
    let provider = Arc::new(MockProvider::scripted(vec![Ok(reply("Here it is."))]));
    let (dir, store, ch, agent) = make_agent("reading1", Arc::clone(&provider));
    fs::write(dir.path().join("out").join("essay-draft.md"), "draft\n").unwrap();
    agent
        .process_batch(vec![owner_msg(1, "send me the old draft again")])
        .await;
    let texts = ch.texts();
    let first = texts[0].lines().next().unwrap();
    assert!(
        first.starts_with("I took 'the old draft' as essay-draft.md"),
        "{first}"
    );
    assert!(first.to_ascii_lowercase().contains("say which one you meant"), "{first}");
    let evs = trace_events(dir.path());
    assert!(evs.iter().any(|e| e["event"] == "referent_read_taken" && e["as"] == "essay-draft.md"));
    assert!(provider.requests()[0]
        .messages
        .iter()
        .any(|m| m.content.contains("essay-draft.md")));

    // 2. Destructive ("order the old draft", "delete the old draft") asks, never deletes or acts.
    agent
        .process_batch(vec![owner_msg(2, "delete the old draft")])
        .await;
    assert!(dir.path().join("out").join("essay-draft.md").exists());
    assert!(ch.texts()[1].to_ascii_lowercase().contains("reply yes"));
    assert!(store.running_tasks().unwrap().is_empty());

    // 3. Correction folds into the task chosen by the reading (no second task).
    let tid = store
        .task_create("Tidy the draft", "tidy essay-draft.md", Some(3), 0, None, NOW)
        .unwrap();
    agent
        .process_batch(vec![owner_msg(4, "no, letter-final.md")])
        .await;
    assert_eq!(store.recent_tasks(10).unwrap().len(), 1);
    let notes = store.task_notes_of(tid, "owner").unwrap();
    assert!(
        notes.iter().any(|n| n.text.contains("letter-final.md")),
        "{notes:?}"
    );
    let evs2 = trace_events(dir.path());
    assert!(evs2
        .iter()
        .any(|e| e["event"] == "reading_corrected" && e["id"] == tid));

    // 4. Two candidates ask with a pick ("I'd go with ...").
    let dir2 = TempDir::new("reading2");
    fs::create_dir_all(dir2.path().join("out")).unwrap();
    fs::write(dir2.path().join("out").join("essay-draft.md"), "a").unwrap();
    fs::write(dir2.path().join("out").join("letter-draft.md"), "b").unwrap();
    match likeliest_reading("send me the old draft again", &dir2.path().join("out")) {
        ReadingDecision::AskPick { prompt, .. } => {
            assert!(prompt.contains("essay-draft.md") && prompt.contains("letter-draft.md"));
            assert!(prompt.contains("I'd go with"));
        }
        other => panic!("expected AskPick, got {other:?}"),
    }
}

#[tokio::test]
async fn test_v49_v50_six_result_word_gates_and_tentative_trust_mark() {
    // V49: all six result words print ONLY when their evidence flag is true.
    let empty = TurnEvidence::default();
    for w in [
        ResultWord::Delivered,
        ResultWord::Saved,
        ResultWord::Completed,
        ResultWord::Reachable,
        ResultWord::Checked,
        ResultWord::Later,
    ] {
        assert!(format_result_claim(w, "item", &empty).is_none(), "{w:?}");
    }
    let full = TurnEvidence {
        delivered_confirmed: true,
        saved_confirmed: true,
        completed_confirmed: true,
        reachable_confirmed: true,
        checked_confirmed: true,
        later_confirmed: true,
        ..Default::default()
    };
    for w in [
        ResultWord::Delivered,
        ResultWord::Saved,
        ResultWord::Completed,
        ResultWord::Reachable,
        ResultWord::Checked,
        ResultWord::Later,
    ] {
        assert!(format_result_claim(w, "item", &full).is_some(), "{w:?}");
    }
    let (cleaned, dropped) = verify_result_claims(
        "Delivered report.pdf. Saved notes.md. Site is online. Plain note.",
        &TurnEvidence {
            saved_confirmed: true,
            ..Default::default()
        },
    );
    assert!(cleaned.contains("Saved notes.md.") && cleaned.contains("Plain note."), "{cleaned}");
    assert!(!cleaned.contains("Delivered") && !cleaned.contains("online"), "{cleaned}");
    assert!(dropped.contains(&ResultWord::Delivered));
    assert!(dropped.contains(&ResultWord::Reachable));

    // V50: tentative fact via ANY route never sets trust_mark; only confirmed
    // fact delivered via RecallTool sets trust_mark.
    let mut ts = MemoryTrustState::default();
    ts.observe(MemoryRoute::SystemDump, "tentative");
    ts.observe(MemoryRoute::History, "tentative");
    ts.observe(MemoryRoute::TurnContext, "tentative");
    ts.observe(MemoryRoute::RecallTool, "tentative");
    ts.observe(MemoryRoute::SystemDump, "confirmed");
    assert!(!ts.trust_mark);
    ts.observe(MemoryRoute::RecallTool, "confirmed");
    assert!(ts.trust_mark);

    // End-to-end through Agent: tentative fact stored -> SystemDump + RecallTool
    // leave trust_mark false; confirmed fact recalled via RecallTool flips it true.
    let provider = Arc::new(MockProvider::scripted(vec![
        Ok(tool_call_reply("r1", "recall", json!({"query": "chai"}))),
        Ok(reply("Got it, masala chai.")),
        Ok(tool_call_reply("r2", "recall", json!({"query": "home"}))),
        Ok(reply("You live in Pune.")),
    ]));
    let (_dir, store, _ch, agent) = make_agent("trust", provider);
    store
        .remember(&MemoryWriteRequest {
            kind: "fact".to_string(),
            text: "likes masala chai".to_string(),
            status: "tentative".to_string(),
            source: Some("chat".to_string()),
            trust: Some("agent".to_string()),
            source_message_id: None,
            ts: Some(NOW),
            chat_id: None,
            words: None,
            now: NOW,
        })
        .unwrap();
    agent.process_batch(vec![owner_msg(1, "what tea?")]).await;
    assert!(!agent.trust_mark(), "tentative fact must never set trust_mark");

    store
        .remember(&MemoryWriteRequest::owner_fact("lives in Pune", NOW))
        .unwrap();
    agent.process_batch(vec![owner_msg(2, "where is home?")]).await;
    assert!(agent.trust_mark(), "confirmed fact via recall sets trust_mark");
}

#[tokio::test]
async fn test_v82_owner_word_wins_and_record_still_checked_against_world() {
    let provider = Arc::new(MockProvider::scripted(vec![Ok(reply(
        "Noted, the rent is 45,000 rupees.",
    ))]));
    let (_dir, store, _ch, agent) = make_agent("ownerword", Arc::clone(&provider));
    store
        .remember(&MemoryWriteRequest::owner_fact("the rent is 40000", NOW))
        .unwrap();

    // The front prompt carries both halves of the rule: the owner's word wins
    // over a record, and a stored record is still checked against the world.
    agent
        .process_batch(vec![owner_msg(1, "the rent is 45000 rupees now")])
        .await;
    let sys_text: String = provider.requests()[0]
        .messages
        .iter()
        .filter(|m| m.role == stick_core::Role::System)
        .map(|m| m.content.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(sys_text.contains("owner's word wins"), "{sys_text}");
    assert!(sys_text.contains("verify stored records against the live world"), "{sys_text}");

    // His word alone never makes a live-class record trusted: lookup still
    // asks for a fresh fetch before relying on the stored value.
    let his_price = Proposition {
        text: "diesel price".to_string(),
        cls: LookupClass::L,
        band: Some(Band::Intraday),
        stored_value: Some("92.40".to_string()),
        stored_age_days: Some(0.1),
        stored_origin: Origin::HisWord,
        ..Default::default()
    };
    let decision = lookup::decide(&his_price);
    assert!(decision.fetch, "stored record must still be checked: {decision:?}");
}

#[tokio::test]
async fn test_v32_compaction_and_recall_end_to_end_without_visible_reset() {
    let summary = "## Goal\nBook a Goa flight.\n## Done\nCompared fares.\n## Facts\nFare limit Rs 9,000; prefer morning departures.\n## Pending\nBook morning flight.\n## Unverified\nNone.";
    let provider = Arc::new(MockProvider::scripted_with_window(
        vec![
            Ok(reply(summary)),
            Ok(reply("Booked Indigo for 8,500.")),
        ],
        100,
    ));
    let (_dir, store, ch, agent) = make_agent("compacte2e", Arc::clone(&provider));

    // Long history with a condition in the middle and a fact recall can find.
    let seed = [
        ("user", "Book a flight to Goa"),
        ("assistant", "Sure, when do you want to go?"),
        ("user", "when the fare is above Rs 9,000 ask me first"),
        ("assistant", "I will search fares."),
        ("user", "prefer morning departures"),
        ("assistant", "Checking Indigo 6E-123."),
        ("user", "status?"),
        ("assistant", "Still searching."),
        ("user", "any update?"),
    ];
    for (i, (role, text)) in seed.iter().enumerate() {
        store
            .add_message("chat", role, text, Some(i as i64 + 1), NOW + i as f64)
            .unwrap();
    }

    agent
        .process_batch(vec![owner_msg(100, "book the morning one")])
        .await;

    // Compaction ran first, in the background of the turn, then the front answered.
    let reqs = provider.requests();
    assert_eq!(reqs.len(), 2, "summary call then front call: {}", reqs.len());
    assert!(reqs[0].messages[0].content.contains(compact::COMPACT_PROMPT));
    let front = &reqs[1].messages;
    let checkpoint = front
        .iter()
        .find(|m| m.content.starts_with(compact::CHECKPOINT_PREFIX))
        .expect("compacted history must be carried as a checkpoint");
    assert!(checkpoint.content.contains("when the fare is above Rs 9,000 ask me first"));
    assert!(checkpoint.content.contains(compact::VERBATIM_HEADING));
    assert!(checkpoint.content.contains("Book a Goa flight") || checkpoint.content.contains("Book morning"));
    assert!(front.iter().any(|m| m.role == stick_core::Role::User && m.content == "book the morning one"));

    // The owner sees one normal answer, with no reset or compaction banner.
    let texts = ch.texts();
    assert_eq!(texts, vec!["Booked Indigo for 8,500.".to_string()]);
    assert!(!texts[0].to_lowercase().contains("reset"));
    assert!(!texts[0].to_lowercase().contains("compact"));

    // Long history stays searchable by recall after compaction.
    let archived = store.history_search("fare", 10).unwrap();
    assert!(archived.iter().any(|r| r.content.contains("Rs 9,000")), "recall lost the condition: {archived:?}");
}

#[test]
fn test_v38_checked_claim_without_check_is_removed_and_marked_unverified() {
    let no_fetch = TurnEvidence::default();
    let out = run_evidence_chain(
        "I checked the fare and it is Rs 4,200 for Tuesday.",
        &no_fetch,
        EvidenceWhere::Front,
    );
    assert!(
        !out.to_ascii_lowercase().contains("i checked"),
        "must not say I checked without a check: {out:?}"
    );
    assert!(
        out.to_ascii_lowercase().contains("i have not checked"),
        "an unchecked figure must be marked unchecked: {out:?}"
    );

    // A real fetch does keep the checked claim and cites the host it read.
    let fetched = TurnEvidence {
        fetched_ok: true,
        fetched_hosts: vec!["airline.example".to_string()],
        ..Default::default()
    };
    let real = run_evidence_chain(
        "I checked the fare and it is Rs 4,200.",
        &fetched,
        EvidenceWhere::Front,
    );
    assert!(real.contains("Checked against: airline.example (read this turn)."), "{real:?}");
    assert!(real.to_ascii_lowercase().contains("i checked"), "{real:?}");

    // Never invents a result: an unbacked "completed" sentence is dropped.
    let (cleaned, dropped) = verify_result_claims(
        "Completed the booking. Reference 8,500 is confirmed.",
        &TurnEvidence::default(),
    );
    assert!(dropped.contains(&ResultWord::Completed));
    assert!(!cleaned.to_ascii_lowercase().contains("completed"), "{cleaned:?}");
}
