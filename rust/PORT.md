# Stick (formerly Solus) — Rust Port Architecture & Module Map

This document plans the full Rust port of Stick (`backend/stick/`, ~242 modules,
~186k lines) as a drop-in replacement for the Python implementation. Python
stays untouched as the reference.

**Hard constraints (from owner + `docs/VISION.md`):**
- One Cargo workspace under `rust/`, producing one binary: `stick`.
- Drop-in replacement: same `config.yaml` (and JSON config), same env vars
  (including `SOLUS_* -> STICK_*` carry-over), same `data_dir`, and the **same
  SQLite schema** (`PRAGMA user_version = 7`, WAL, FTS5).
- Lean for a **1 core / 2 GB VPS**: `tokio`, `rusqlite` (`bundled`, FTS5),
  `reqwest` (`rustls-tls`, no OpenSSL), minimal dependencies, single binary.
- **No commands, ever.** Plain words and inline card buttons only. Telegram
  keeps `/start` and `/help` (plain words, listing no commands); any other
  leading `/` is stripped and read as plain text.
- Nothing is silently dropped: every Python module appears in the table below,
  and anything deferred is marked explicitly with the reason.

---

## 1. Architecture

### 1.1 Workspace layout

The workspace starts lean (6 crates) and grows only where isolation or optional
feature compilation saves memory and build time on a small VPS.

| Crate | Role | Phase |
|---|---|---|
| `crates/stick-core` | Pure core types, traits (`Provider`, `Tool`, `Channel`, `Store`, `Clock`), `config.yaml`/JSON loader + validator, `SOLUS_* -> STICK_*` env carry-over, `InterruptSignal` + `SoftInterruptQueue`, deterministic stop/pause matcher, literal secret redactor, JSONL logger. No DB or network deps. | 0 (now) |
| `crates/stick-store` | `rusqlite` (`bundled`, FTS5) drop-in store: exact Python `SCHEMA` (56 tables + 3 FTS5 virtual tables), triggers, numbered migrations `1..=7`, `TooNew`/`MigrationError`/`SchemaError`, backup-before-migration, idempotent `add_missing_columns`, post-adoption indexes, `kv`, `messages`, `tasks`, `turns`, `delivery`, `memory` (Phase 1+), `schedules`/`watches` (Phase 2+). | 0 (now) |
| `crates/stick-llm` | OpenAI-compatible `/chat/completions` client over `reqwest` (`rustls-tls`), key expansion (`api_key_envs`), failover chain, per-provider cooldown ladder (`60s -> 300s -> 900s -> 3600s`), `Retry-After` parsing with finite-float guard, `free-models-per-day` UTC-midnight detection, error classification (429/402/401/403/5xx/400-context/permanent 4xx/retired-model 24h bench/200-error envelope), SSE fallback assembly, single-provider bounded retry, key parking, error redaction, persisted pool state (`llm_pool_state`). Phase 2 adds hedging, first-byte timeout, streaming deltas (app only), Anthropic/Gemini native APIs. | 0 (now) |
| `crates/stick-telegram` | Telegram Bot API long-poller over `reqwest` (`rustls-tls`), honours `STICK_TG_API`, `allowed_updates`, persisted `tg_offset` committed only after batch handling, allowlist gating (strangers logged by id/time only, never text), `401`/`404` fatal vs `409` grace window (`POLL_CONFLICT_GRACE = 4`), `forward_origin` tagging, UTF-16 chunk splitting (`<= 4000` units), HTML-escape with plain fallback, `delivery` obligation rows, `may_have_landed` vs `never_left` classification, `outgoing_text` cleanup, `setMyCommands` registering only `start` and `help`. | 0 (now) |
| `crates/stick-agent` | Orchestrator implementing the front chat loop, pre-model stop/pause interception, `/start` + `/help` + slash-stripping, offset commit discipline, message dedupe, and (Phase 1+) worker pool, soft-interrupt steering, `EVIDENCE_ORDER` reply-check chain, approval gate, background loops. | 0 (now) |
| `crates/stick` | Single binary `stick` (`src/main.rs`): CLI/env config discovery, `SOLUS_*` carry-over, exclusive dirlock (Phase 1 upgrades to `flock`), boot wiring, graceful shutdown on Ctrl-C/SIGTERM. | 0 (now) |
| `crates/stick-safety` *(Phase 1)* | Full `redact` issuer/entropy table, `threatscan` injection guard, `risk`, `shellgate` (tree-sitter-bash behind feature flag or pure Rust parser), `shellmask`, `shelllex`/`shellresolve`/`shellshape`, `deny`, `protect`, `egress`, `secrets`, `consent`, `secondfactor`, `leakguard`, `visible`, `privatefs`. | 1 |
| `crates/stick-tools` *(Phase 1-2)* | Tool registry, `READ_ONLY_TOOLS`/`WRITE_TOOLS` (undeclared defaults to write), `tools.policy.deny` globs, `shellrun` + confinement (bwrap/landlock/unconfined refusal), file tools + checkpoints, `search`/`webread`/`research`/`pagewatch`, `dates`/`world`. | 1-2 |
| `crates/stick-media` *(Phase 3, optional features)* | Document parsing/generation (`docread`, `docgen`, `docindex`, `sheetwrite`, `slidewrite`, `photo_pdf`, `receipt`), vision prep, ASR/TTS HTTP + optional local engines. Heavy deps stay off by default for 1c/2GB VPS. | 3 |
| `crates/stick-integrations` *(Phase 3-4, feature-gated)* | Google Workspace REST (`gauth`, `gmail`, `gcal`, `gdrive`, `gdocs`, `gsheets`), IMAP/SMTP (`mail`), Home Assistant (`home`), MCP client/server, A2A, WhatsApp webhook, app HTTP/WS API. | 3-4 |

### 1.2 Core traits (`stick-core`)

Every subsystem plugs into five `Send + Sync` traits so unit and end-to-end
tests swap in deterministic fakes without network or wall-clock sleeps:

- **`Provider`**: `name()`, `model()`, `is_light()`, `supports_vision()`, `context_window()`, `async chat(&ChatRequest) -> Result<ChatResponse, ProviderError>`. (Phase 2 adds `chat_stream` for app deltas only.)
- **`Tool`**: `spec() -> ToolSpec`, `access_mode() -> AccessMode` (`ReadOnly` | `Write`; undeclared defaults to `Write`), `async call(args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError>`.
- **`Channel`**: `async setup()`, `async poll() -> Result<Vec<InboundEvent>, ChannelError>`, `async send(&OutboundMessage) -> Result<SendReceipt, ChannelError>`, `async react(chat_id, message_id, emoji)`, `async answer_callback(callback_id, text)`, `async edit_message(chat_id, message_id, text, verbatim)`, `commit_offset()`, `rollback_offset()`, `allowed_users()`, `owner_id()`.
- **`Store`**: `kv_get`/`kv_set`/`kv_del`, `add_message` (redacted, deduped by `msg_id`), `history`, `task_create`/`task_finish`/`running_tasks`/`cancel_running_tasks`, `delivery_add`/`delivery_sent`/`delivery_attempt`, `schema_version`, `load_pool_state`/`save_pool_state`.
- **`Clock`**: `now_unix() -> f64`, `async sleep(Duration)`.

### 1.3 Agent loop

Stick is **one owner, one continuous chat** (no sessions, modes, or profiles to
manage):

1. **Inbound gate** (deterministic, no model call):
   - Ignore any sender not in `allowed_users` (log `id` + timestamp only, never
     text). In Phase 2, optional `unknown_senders: pair` handles pairing codes.
   - Forwarded messages (`forward_origin` / legacy fields) are tagged with
     `forwarded_from` and wrapped as untrusted data; they never trigger stop
     words, approvals, or commands.
   - If the message matches a **stop/pause intent** (`match_stop_intent`), handle
     it immediately before any model call (see §1.5).
   - Handle Telegram's `/start` (keeps slash) and `/help` (plain-word reply,
     listing no commands). Strip leading `/` from any other slash word so it is
     read as plain text (VISION rule 1; dispatcher does not exist in chat).
2. **Front turn** (Phase 0: single provider-chain call + store persistence +
   whole-message reply; Phase 1+: full tool loop bounded by `front_max_steps`
   and `front_timeout`):
   - Stable system prompt prefix first, volatile `now_block` (date, instant,
     UTC, timezone, per-turn untrusted block id) last for prompt-cache reuse.
   - Record `messages` row (user) before calling model; dedupe retries by
     `msg_id`.
   - Call `ProviderChain` with failover & cooldowns (no streaming to Telegram;
     app deltas only in Phase 4).
   - Pass reply through `EVIDENCE_ORDER` chain (§1.8), style cleanup, secret
     literal redaction, and internal-id scrubbing before delivery.
   - Record `messages` row (assistant) only when delivery succeeds or is queued;
     commit `tg_offset` only after the whole batch has been handled.
3. **Background worker loop** *(Phase 1)*:
   - Long or parallel asks delegate via `delegate_task` into bounded async/process
     workers (`max_workers`, default 4), each with its own workspace folder.
   - Workers enforce `worker_max_steps`, `RepeatGuard` (same tool call twice
     returns `"already ran"` per VISION rule 65; third triggers forced final),
     compaction at 70% window (preserving pinned brief + structured Facts +
     verbatim owner words), and `STATUS: DONE|PARTIAL|BLOCKED` validation.
   - On step exhaustion, write an honest final report with what was produced
     and what is missing.

### 1.4 Mid-turn steering *(inspired by jcode `docs/SOFT_INTERRUPT.md`)*

While a turn or worker runs, a new user message is never dropped and never
blindly triggers a hard cancel-and-restart:

- **Queue**: `SoftInterruptQueue` (`Arc<Mutex<Vec<SoftInterruptMessage>>>`)
  collects incoming notes tagged with `source` (`User`, `System`,
  `BackgroundTask`, `ChildEnd`, `Stop`), `urgent`, and optional `client_id`.
- **Safe injection points** (never splitting `tool_use` from `tool_result`):
  - **Point B** (turn complete, no tool calls): drain queue, append user note,
    continue the loop instead of breaking.
  - **Point C** (between tool calls, only when `urgent` or ASAP user steer):
    emit stub `tool_result` (`"[Skipped: user interrupted]"`) for every
    remaining call in the batch *before* injecting the user message.
  - **Point D** (default — after all tool results in the batch are recorded,
    before the next model call): drain non-urgent notes and append them.
- **Stick overlap split (VISION rule 22)**: before handing a message to the
  steering judge, compute topic word overlap with the running task. Zero
  overlap (and not an amendment phrase) skips the judge (`steer_skipped_new_topic`)
  and handles the message as its own ask. Judge silence defaults to new work
  (never silently swallows an ask into another job).

### 1.5 Stop and pause

Stop/pause is **deterministic and runs before any model call**:

- **Phase 0 (implemented)**: `stick_core::stop::match_stop_intent` catches
  explicit stop/cancel/abort/halt/kill/never-mind/pause-everything phrases (with
  optional polite prefixes and trailing punctuation), while refusing forwarded
  messages and ordinary sentences containing words like `"bus stop"` or
  `"at the end"`. On match:
  1. Bumps `stop_gen` (`AtomicU64`) and fires `InterruptSignal` (epoch-guarded
     `AtomicBool` + `tokio::Notify` with explicit `enable()` registration,
     adapted from `jcode-agent-runtime`).
  2. Cancels running tasks in `Store` (`status = 'cancelled'`, `result = 'stopped by owner'`).
  3. Replies with confirmed count (`Stopped N running task(s).` or `Nothing is running.`).
- **Phase 1+**: extends to live subprocess sweeps (`shellrun._STOP_GEN` pattern:
  each command captures `stop_gen` before spawn and self-kills with exit 130
  `"stopped as it started"` if overtaken before registration), confirmed-exit
  counting only (never reporting unconfirmed kills as stopped), active watch
  matching (`stop watching bitcoin`), and asking which job when multiple run.

### 1.6 Background jobs *(Phase 1-2)*

- Bounded concurrency (`max_workers`, optional memory-pressure pause/resume at
  `mem_pause_percent`/`mem_resume_percent`).
- Each job writes inside its own isolated directory (`<data>/out/w<id>/`); two
  concurrent jobs cannot see each other's files.
- Subprocess isolation (`worker_process_mode: auto|on|off`): scrubbed env
  (never the Telegram token), own session/pgroup, RSS watch thread enforcing
  `worker_mem_mb`.
- Durable checkpoints in `kv` (`task_ckpt_<id>`); clean shutdown marks running
  tasks `interrupted`; boot sweep announces cut-off tasks once and resumes
  eligible checkpoints without reviving owner-stopped tasks (rule 10).
- Child tasks record `parent_id` and `depth` (`MAX_TASK_DEPTH` cap); finishing
  or interrupting a child posts a typed `kind='child'` note to its parent.
- Detached shell commands (`bgjob`/`procs`) survive turns and are polled by the
  process watch loop; dead ones are reported truthfully.

### 1.7 Delivery

- **Whole answer only to chat** (VISION rule 63): Telegram receives one
  complete message (split only if over Telegram's 4096 UTF-16 code-unit cap,
  via fence-aware chunking capped at 10 chunks with overflow queued). The phone
  app (Phase 4) is the only surface allowed streaming deltas.
- **Durable obligation ledger** (`delivery` table):
  - Opened (`state='pending'`) *before* the transport send attempt.
  - Marked `sent` on ACK; updated with `error_kind` (`flood`/`reconnect`/`dead`/`unknown`)
    and `wait_s` on failure.
  - **`may_have_landed` vs `never_left`**: connect/DNS/TLS errors prove nothing
    left and may retry or queue; read timeouts, resets, and 5xx may have landed
    and are **never** auto-retried (recorded as unconfirmed and disclosed once
    on the next working send, preventing duplicate messages to real people).
- **Result delivery**: worker finishes -> `tasks.delivered = 0` -> delivery loop
  sends text + files (documents one per message, photos as one album, zip only
  if asked; file keeps disk name unless scratch name) -> marks `delivered = 1`
  and records `sent_files` only after ACK. Boot sweep re-delivers un-delivered
  `done`/`partial`/`blocked` rows once.
- **Never silent**: empty replies, bare `"done"`, or <=30-word promises with no
  figure/completed action/reason bounce once, then become an honest line naming
  what stopped the run.

### 1.8 Reply-check chain (`EVIDENCE_ORDER`, VISION rule 35)

One declared, pinned sequence checks **both** front-turn replies and delegated
job reports. A missing guard in either the declaration or dispatcher is a hard
error. Order rules: shape before content, withdrawal before annotation,
specific before general, one source of truth per fact, and nothing added may be
withdrawn by a check that runs after it.

Pinned order (from `backend/tests/test_the_chain_order_is_a_rule.py`):
1. `injected` (`_strip_injected`)
2. `check_back_promise` (`_back_check_back_promise`)
3. `reminder_claim` (`_back_reminder_claim`)
4. `flight_origin` (`_back_flight_origin`)
5. `running_names` (`_back_running_names`)
6. `verify_line` (`_back_verify_line`)
7. `unread_pages` (`_back_unread_pages`)
8. `unheld_sources` (`_back_unheld_sources`)
9. `page_absence` (`_back_page_absence_claims`)
10. `unverified_limits` (`_back_unverified_limits`)
11. `stripped_aggregates` (`_back_stripped_aggregates`)
12. `unearned_counts` (`_back_unearned_counts`)
13. `expired_offers` (`_back_expired_offers`)
14. `price_asof` (`_back_price_asof`)
15. `rule_clash` (`_back_rule_clash`)
16. `figure_correction` (`_back_figure_correction`)
17. `sources_footer` (`_sources_footer`)

*(Phase 0 implements literal secret scrubbing, `outgoing_text` internal-marker
stripping, and clean whole-message delivery; Phase 1 implements all 17 guards
with parity tests mirroring `test_the_chain_order_is_a_rule.py`.)*

### 1.9 Approvals *(Phase 1)*

- Risk tiers: `low`, `medium`, `high`, `consent` (unknown/opaque, never
  remembered), `block` (catastrophic, refused outright).
- Modes: `smart` (default: ask `high`/`consent`), `manual` (ask `medium`+),
  `off` (`block` still refused).
- Shell scoring runs `risk` + `shellmask` (embedded interpreter shell-outs) +
  `shellgate` (parse-tree policy raising tiers only, never lowering without
  explicit opt-in).
- Approval cards persist in `approvals` (`ap-<task_id>`) and render raw (no
  markdown stripping) with inline buttons:
  - `ap:<id>` (once)
  - `ap:<id>:always` (only when a safe standing key exists)
  - `deny:<id>` (deny)
- **Standing rule guards**: allowlisted `shell_action_key` verbs only; never
  covers network, protected paths, `NEVER_ALWAYS` (`git push -f`, `dd`, `mkfs`,
  `rm -r`), device words (`hass`, `light`, `lock`, ...), outbound/money verbs,
  or MCP `destructiveHint: true`. Revocable in plain words (`rule_revoke`).
- Parking on an approval card releases the front lane lock so chat stays live.
- Destructive ops (restore backup, self-update, delete, send-to-others) always
  confirm via card; secret entry uses one-time form links (`consent`), never
  chat text.

---

## 2. Full Python Module Map

Source inventory: all 235 top-level modules listed in `docs/CAPABILITIES.md`
(verified complete against `backend/stick/` by
`backend/tests/test_capabilities_doc.py`) plus the 7 `shellgate/` submodules
observed via imports = **242 modules**.

*Note: because the workspace shell rule forbids non-`cargo` commands, no
directory listing was run; any non-imported helper file inside subpackages
beyond the 7 observed `shellgate/` modules should be audited during Phase 1.*

**Phases:**
- **0**: Vertical slice (implemented now)
- **1**: Core agent loop, tools, safety, approvals, evidence chain, memory core
- **2**: Workers, schedules, watches, web search/research, compaction, key pool
- **3**: Documents, office files, photos, voice, Google/IMAP, ops/doctor/backups
- **4**: Optional/off-by-default/deferred (Android app last per VISION rule 78;
  phone/desktop control left out per owner 19 Dec 2026)

| Python module (`backend/stick/`) | Rust home | Phase | Status | Notes |
|---|---|---|---|---|
| `__init__` | `stick-core::env` | 0 | implemented | `carry_old_env` (`SOLUS_* -> STICK_*`) |
| `__main__` | `stick` (`src/main.rs`) | 0, 5, 7 | partial | Boot/run + `version`/`check`/`running-build`/`smoke`/`health`/`doctor [--fix] [--dry-run] [--json]`/`budget [--enforce] [--dry-run]`/`backup-check`, daemon upkeep loops (incl. `tick_goals`), app-only mode (`NoopChannel`), and loopback `AppApi` listener; `--soak`/`--migrations` still planned |
| `a2a` | `stick-integrations::a2a` | 4 | deferred | Off by default (`a2a.enabled`) |
| `agent` | `stick-agent` | 0 | partial | Stop/allowlist/turn/reply slice done; full 54k-line loop, workers, steering, 17-guard chain in Phases 1-2 |
| `appapi` | `stick-integrations::appapi`, `stick-store::appstore` | 7 | implemented (pending cargo test) | Pure-safe-Rust loopback HTTP/1.1 + SSE server, 0600 `app_token`, 5-try/60s lockout, Origin refusal, loopback-only read-only `/dashboard` (CSP, Basic auth), `/c/` `/s/` `/f/` `/r/` consent pages, `/v1/{health,message,events,files,file,history,clear,session/new,stop,pause,resume,approval,usage,status,doctor,diagnostics,settings,goal,memory,secret,board,commitments,constraints,summary/versions,provider,cron,subagents}` (keeps `PRAGMA user_version = 7`). `MAX_BODY` capped at 20 MB; `POST /v1/provider` pinning not yet wired in `DaemonAppHooks` |
| `approvals_suggest` | `stick-agent::approvals_suggest` | 2 | planned | Standing-approval suggestions from approved cards |
| `asr` | `stick-media::asr` | 6 | implemented (pending cargo test) | Retries (1/2/4s on 408/429/5xx/transport only), upload caps, Hinglish prompt, noise filter, OggS splitter, seam dedupe |
| `atomicwrite` | `stick-core::atomicwrite` | 7 | implemented (pending cargo test) | Sibling `pid + nanos + seq` temp file, optional Unix mode, `sync_all`, atomic `rename`, cleanup on error (no external RNG) |
| `audit` | `stick-safety::audit` | 4 | implemented (pending cargo test) | Store secret audit, inventory, and FTS5-consistent purge (reuses `redact::luhn_ok`) |
| `backonline` | `stick-agent::backonline` | 5 | implemented (pending cargo test) | Downtime range (clean exact vs kill `[gap-period, gap]`), implausible/future pulse check, catch-up window & plain lines |
| `backupcheck` | `stick-store::backup` | 5 | implemented (pending cargo test) | Recognizes `solus-*.db`, `stick-*.db`, `pre-migration-*.db`; UTC stamps; 3-state verdicts; read-only verify; online snapshots, rotation, auto-restore & undoable named restore |
| `bgjob` | `stick-tools::bgjob` | 2 | planned | Detached shell jobs surviving turns |
| `bgtasks` | `stick-agent::bgtasks` | 1 | planned | JoinSet/task supervision replacing asyncio retrieval guard |
| `boxreport` | `stick::ops::boxreport` | 3 | planned | One-screen box status |
| `brief` | `stick-agent::brief` | 5 | implemented (pending cargo test) | Zero-LLM daily brief from real rows, empty sections omitted, 900-char cap, approval mentioned once, quiet hours & `brief_on`/`brief_at` |
| `browser` | `stick-integrations::browser` | 6 | implemented (pending cargo test) | Pure-Rust RFC 6455 `ws://` CDP client, `contexts_budget`, `site_key`, `Fetch.enable` SSRF gate via `stick-web::egress` |
| `browser_ax` | `stick-integrations::browser::ax` | 6 | implemented (pending cargo test) | Accessibility formatter using `backendDOMNodeId`, occlusion message never printing unlisted IDs |
| `browser_ops` | `stick-integrations::browser::ops` | 6 | implemented (pending cargo test) | `fill_js` origin re-check before typing credentials, wait/press/scroll/click/dismiss/state JS |
| `budget` | `stick-store::budget` | 5 | implemented (pending cargo test) | Table & dir bounds with `kv["budget:rolled:*"]` rollups, dry-run, protects `pinned=1` AND `standing=1` + unindexes `memory_fts`, log rotation |
| `buildinfo` | `stick-core::buildinfo` | 7 | implemented (pending cargo test) | Version (`CARGO_PKG_VERSION`), SHA (`option_env!("STICK_BUILD_SHA")`, else `"dev"`), `/proc/<pid>/stat` start ticks, `.running-build` read/write/remove |
| `carddisplay` | `stick-safety::carddisplay` | 4 | implemented (pending cargo test) | Escape hidden/bidi/format/blank glyphs and collapse padding on approval cards and tool outputs |
| `channels` | `stick-agent::channels` | 2 | planned | Multi-channel outbound routing |
| `checkpoint` | `stick-agent::checkpoint` | 7 | implemented (pending cargo test) | Versioned v1 worker checkpoint (`task_ckpt_<id>`) saved after each worker step with `inflight` outbound call guard and strict validation (VISION V63) |
| `checkpoints` | `stick-agent::checkpoints` | 4 | implemented (pending cargo test) | SHA-256 content-addressed file snapshots, write ledger, and per-task undo with root/traversal/symlink checks |
| `clockskew` | `stick-agent::clockskew` | 5 | implemented (pending cargo test) | Back-jump (>120s), forward-jump (>6h), drift (>300s) schedule gate + once-per-episode line |
| `cmdhist` | `stick-tools::cmdhist` | 2 | planned | Shell run/refused ledger |
| `codecheck` | `stick-tools::codecheck` | 2 | planned | Verify generated scripts before delivery |
| `codeexec` | `stick-agent::codeexec` | 4 | implemented (pending cargo test) | python/node/bash snippet runner via `shellrun::run` (refuses root, >64 KB, network, outside paths, deny paths) |
| `codepatch` | `stick-agent::codepatch` | 4 | implemented (pending cargo test) | Exact-unique single-file patch with diff, syntax check/revert, checkpoint snapshot, and git-write-refusing test runner |
| `compact` | `stick-agent::compact` | 2 | planned | Structured compaction + cache-edge idle fold |
| `config` | `stick-core::config` | 0 | partial | YAML/JSON load, `SOLUS_*` rewrite, `api_key_envs` expansion, validation done; `services.json`/onboarding/providerenv overlays in Phase 1 |
| `configguard` | `stick::ops::configguard` | 3 | planned | Last-good config snapshot & rollback |
| `confinement` | `stick-agent::confinement` | 4 | implemented (pending cargo test) | `bwrap` -> `landlock` -> `firejail` -> unconfined refusal ladder |
| `consent` | `stick-safety::consent` | 4 | implemented (pending cargo test) | One-time approval, secret-entry, factor-enrolment, and reveal links in 0600 `consent.db` (SHA-256 hashed tokens) |
| `contextfiles` | `stick-agent::contextfiles` | 1 | planned | Scan `SOUL.md`/product prompts for injections |
| `conventions` | `stick-tools::conventions` | 3 | planned | Repo rule checks |
| `conventionsfile` | `stick-tools::conventionsfile` | 3 | planned | Derive conventions file |
| `crashdump` | `stick::ops::crashdump` | 3 | planned | Panic hook + backtrace dump to `data_dir` |
| `crashnote` | `stick::ops::crashnote` | 3 | planned | Boot note explaining prior crash |
| `cron` | `stick-agent::cron` | 5 | implemented (pending cargo test) | 5-field cron, case-insensitive names, `MON#2` rejection, aliases, clamped `31L`, DST-aware next via `stick_core::tz`, `cadence_words` |
| `curator` | `stick-agent::curator` | 2 | planned | Skill draft/approve/edit-safe |
| `dates` | `stick-core::dates`, `stick-core::tz` | 5 | implemented (pending cargo test) | Gregorian math, `dur`, plain-word schedule/reminder parser, pure safe Rust RFC 8536 TZif v1/v2/v3 + POSIX TZ rule parser |
| `deadmark` | `stick-telegram::deadmark` | 1 | planned | Dead target tracking across restarts |
| `decay` | `stick-store::memory` | 3 | implemented (pending cargo test) | Fact staleness vs `standing=1` flag (`V35`) |
| `deny` | `stick-safety::deny` | 4 | implemented (pending cargo test) | Segment-boundary protected path denials (`~/.ssh`, store/backups, `env_file`, `deny_paths`, `STICK_DENY_PATHS`) |
| `diffreview` | `stick-tools::diffreview` | 3 | planned | Diff review |
| `dirlock` | `stick-store::dirlock` | 1 | planned | Reentrant `flock` dir lock + inherited fd |
| `diskfull` | `stick-store::diskfull` | 2 | planned | Spill queue when disk is full |
| `diskguard` | `stick::ops::diskguard` | 3 | planned | Disk usage warnings |
| `docanswer` | `stick-media::docanswer` | 6 | implemented (pending cargo test) | Quoted OR FTS query skipping bare years, ALL-word + exact-decimal figure/unit `ground()`, untrusted `said()` |
| `docedit` | `stick-media::docedit` | 6 | implemented (pending cargo test) | Atomic `append_slide` edit with clean rebuild fallback and `REBUILT_NOTE` |
| `docgen` | `stick-media::docgen` | 6 | implemented (pending cargo test) | Pure-Rust PDF 1.4 writer (Helvetica/Bold, `pdf_safe`, `strip_worker_marks`, tables/pick box/sources, JPEG XObject embedding) |
| `docindex` | `stick-media::docindex` | 6 | implemented (pending cargo test) | Recursive 500/100 chunker, `document_chunks`+`document_fts` replace, `kv["doc_backfill"]`, supersede detection |
| `docread` | `stick-media::docread` | 6 | implemented (pending cargo test) | Pure-Rust `.txt`/`.docx`/`.pptx`/`.xlsx`/`.pdf` reader (RFC 1951 inflate + `stick-safety::untrusted` screening, scanned PDF flag) |
| `doctor` | `stick::ops::doctor` | 5 | implemented (pending cargo test) | Read-only checks + safe `--fix`/`--dry-run`/`--json` repairs; safety checks skipped to `stick-safety` |
| `downloads` | `stick-tools::downloads` | 3 | planned | Finished-download sweep |
| `dream` | `stick-agent::dream` | 2 | planned | Nightly memory curation with evidence quotes |
| `editset` | `stick-agent::editset` | 4 | implemented (pending cargo test) | Atomic journalled multi-file edits (up to 12 files) with all-or-none rollback |
| `effect` | `stick-safety::effect` | 4 | implemented (pending cargo test) | Draft finished and declared; command effect descriptions reused by `explain.rs` and `risk.rs` |
| `elide` | `stick-core::elide` | 7 | implemented (pending cargo test) | Un-imitatable `⟪SOLUS-ELISION: ...⟫` head/middle truncation marker and detector (no regex) |
| `embed` | `stick-integrations::embed` | 4 | deferred | Android embedded host (VISION rule 78: app last) |
| `embedding` | `stick-store::embedding` | 4 | deferred | Optional local ONNX MiniLM feature (off by default for 1c/2GB VPS) |
| `envcheck` | `stick::ops::envcheck` | 3 | planned | Runtime environment verification |
| `explain` | `stick-safety::explain` | 4 | implemented (pending cargo test) | Step-by-step plain explanation of pasted commands without executing them (`ExplainCommandTool`) |
| `export` | `stick-store::export` | 2 | planned | Full owner memory export / import |
| `facthistory` | `stick-store::memory` | 3 | implemented (pending cargo test) | Superseded/`valid_to` history chain (`fact_history` tool) |
| `figures` | `stick-agent::figures` | 3 | implemented (pending cargo test) | Numeric extraction for reply-check chain & research (`V47`) |
| `filefind` | `stick-tools::filefind` | 2 | planned | Phrase search across workspace files |
| `filelinks` | `stick-integrations::filelinks` | 3 | planned | Short-lived download links |
| `firstrun` | `stick-agent::firstrun` | 7 | implemented (pending cargo test) | Conversational one-question-at-a-time setup & single-step repair saving 0600 `provider_env.json` and `telegram_token` without echoing secrets (VISION V76) |
| `fixbatch` | `stick-tools::fixbatch` | 3 | planned | Batch code-review fix branches |
| `ftsquery` | `stick-store::ftsquery` | 3 | implemented (pending cargo test) | Safe FTS5 query builder reused by memory recall & `app_history_search` |
| `gateway` | `stick-integrations::gateway` | 4 | deferred | Key gateway server; off by default (`gateway_enabled`) |
| `gauth` | `stick-integrations::google::auth` | 6 | implemented (pending cargo test) | Shared pooled `reqwest::Client`, `netpolicy`, 1x 401 refresh, 429/5xx `Retry-After`, `write_refusal`, injectable base URLs |
| `gcal` | `stick-integrations::google::gcal` | 6 | implemented (pending cargo test) | `externalOnly` fix, `cut_rule` keeps `FREQ=`, UTC `until_before`, `kept_end`, recurring `scope` gate, `freebusy` gap calc |
| `gdocs` | `stick-integrations::google::gdocs` | 6 | implemented (pending cargo test) | `render_plain_text`, `render_structure` (spaces outside `**`/`*`), `docs_create` with read-back check |
| `gdrive` | `stick-integrations::google::gdrive` | 6 | implemented (pending cargo test) | v2->v3 normalize, `allDrives`, `incompleteSearch` warn, `drive_read`, new-file-only `upload` with `(2)` suffix & read-back |
| `generations` | `stick::ops::generations` | 3 | planned | Config/release generation records |
| `gitrun` | `stick-tools::gitrun` | 2 | planned | Safe git subprocess helper |
| `gmail` | `stick-integrations::google::gmail` | 6 | implemented (pending cargo test) | `build_raw`, HTML `<center>` block tag, `mail_draft` read-back, `mail_send` `SENT` label verification, untrusted wrapping |
| `goals` | `stick-agent::goals`, `stick-store::appstore` | 7 | implemented (pending cargo test) | Sustained keep-going goals (`goals` table), quiet-hours hold vs settling finished passes, `Progress:` checkpoint note, budget wrap-up (VISION V63) |
| `groups` | `stick-telegram::groups` | 2 | planned | Group chat gating & isolated `group:<id>` logs |
| `gsheets` | `stick-integrations::google::gsheets` | 6 | implemented (pending cargo test) | `clean_rows` validation (no nested values, 2k rows / 20k cells), `sheet_create`/`sheet_read`/`sheet_update` read-back |
| `health` | `stick::ops::health` | 5 | implemented (pending cargo test) | Pure safe Rust `/proc` + `/proc/locks` + read-only SQLite URI health check (never prints secret values) |
| `heartbeat` | `stick-agent::heartbeat` | 5 | implemented (pending cargo test) | `HEARTBEAT.md` checklist, quiet-first zero-token short-circuit, `SILENT`/`HEARTBEAT_OK`, duplicate suppression |
| `home` | `stick-integrations::home` | 4 | deferred | Home Assistant API; off until `home.base_url` set |
| `hook` | `stick-integrations::hooks` | 3 | planned | Inbound `POST /hook` handler |
| `hook_coalesce` | `stick-integrations::hooks::coalesce` | 3 | planned | Coalesce burst webhook deliveries |
| `hook_mcp_events` | `stick-integrations::hooks::mcp_events` | 4 | deferred | Off by default |
| `hooks` | `stick-integrations::hooks` | 3 | planned | Webhook listener (`127.0.0.1:8791`) |
| `hygiene` | `stick-tools::hygiene` | 3 | planned | Dead code & duplicate detector |
| `hygienegate` | `stick-tools::hygienegate` | 3 | planned | Hygiene delta gate |
| `incidents` | `stick-store::ops` | 5 | implemented (pending cargo test) | `schedule_incidents` record/upsert/open/ack/close + `incidents_list`/`incident_ack` tools |
| `index` | `stick-media::index` | 3 | planned | Optional doc vector index |
| `installcheck` | `stick::ops::installcheck` | 3 | planned | Post-install chat proof |
| `kanban` | `stick-integrations::appapi`, `stick-store::appstore` | 7 | implemented (pending cargo test) | Read-only `/v1/board` grouping tasks (`running`/`queued`/`done`/`stopped`, 24h completed cutoff) + open todos & projects |
| `keys` | `stick-llm::keys` | 5 | implemented (pending cargo test) | Pool grouping (`-kN`), usable status, `report_line`, `format_key_out_line` (VISION V66/V72) |
| `labels` | `stick-core::labels` | 7 | implemented (pending cargo test) | Unified `label_for(source)` distinguishing `past_chat` (unverified excerpt) from `external` untrusted content |
| `landlock` | `stick-agent::landlock` | 4 | implemented (pending cargo test) | Linux Landlock ABI 1..=5 + `CONNECT_TCP` fallback with async-signal-safe `PreparedWall::restrict()` and `pre_exec` probe |
| `leakguard` | `stick-safety::leakguard` | 4 | implemented (pending cargo test) | Detect prose tool calls and leaked markup; wired into front turn with single retry |
| `llm` | `stick-llm` | 0 | partial | OpenAI-compatible failover/cooldowns/error classes/pool-state done; hedging, streaming, native Anthropic/Gemini, token-bucket pacing, vision probe in Phase 2 |
| `lookup` | `stick-agent::lookup` | 3 | implemented (pending cargo test) | Lookup routing classifier, origin checks, and marker composition (`V38`/`V43`/`V44`/`V46`) |
| `lookup_asks` | - | - | skipped | Dev-only eval dataset (not runtime owner behavior; see Skipped / Dead Weight) |
| `lookup_devset` | - | - | skipped | Dev-only eval dataset |
| `lookup_exam` | - | - | skipped | Dev-only eval harness |
| `lookup_metrics` | - | - | skipped | Dev-only eval scoring helper |
| `loops` | `stick-agent::loops` | 5 | implemented (pending cargo test) | `LoopRegistry`, `beat` clearing idle wait, `stale_limit`, `loops_state`/`loop_stuck:*` snapshot, `spawn_supervised` backoff, jcode-swarm-core helpers |
| `mail` | `stick-integrations::imap` | 6 | implemented (pending cargo test) | Read-only IMAP guard (`EXAMINE`+`BODY.PEEK[]`), RFC 2047 full address decode, host-scoped secret resolve, approval-gated SMTP, refuses non-loopback plaintext |
| `mcp` | `stick-integrations::mcp` | 6 | implemented (pending cargo test) | `mcpshape` validation, config SHA-256 pin lock, egress-pinned HTTP MCP (no redirects), schema allowlist, `destructiveHint`, 8-hex env/header-name fingerprint, 2 MB cap |
| `mcp_auth` | `stick-integrations::mcp_auth` | 6 | implemented (pending cargo test) | Constant-time SHA-256 credential pins, secret name extraction, pending OAuth code store |
| `mcp_sdk` | - | - | skipped | No official Rust MCP SDK crate in offline workspace; JSON-RPC 2.0 over stdio + HTTP/SSE lives in `stick-integrations::mcp` |
| `mcp_server` | `stick-integrations::mcp_server` | 4 | deferred | Off by default (`mcp_server`) |
| `mcpshape` | `stick-safety::mcpshape` | 4 | implemented (pending cargo test) | Shell wrapper stripping and carried payload extraction (reused by `shellrun::wants_network`); MCP client itself remains deferred |
| `memfiles` | `stick-store::memfiles` | 1 | planned | Layered memory files + versioning |
| `mempressure` | `stick-agent::mempressure` | 5 | implemented (pending cargo test) | Pure safe Rust `/proc/self/limits` -> cgroup v2 -> `/proc/meminfo` probe, 85/70 hysteresis, `MemGuard` delegate gate, auto-resume (V54/V55) |
| `messaging` | `stick-core::messaging` | 1 | planned | Shared channel envelope helpers |
| `migrations` | `stick-store::migrations` | 0 | implemented | Versions `1..=7`, `TooNew`, `MigrationError`, `SchemaError`, backup-before-data-migration, `add_missing_columns`, 1-step `downgrade` |
| `mirror` | `stick-integrations::mirror` | 4 | deferred | App event-stream mirror (with `appapi`, VISION rule 78) |
| `modelcaps` | `stick-llm::modelcaps` | 2 | planned | Vision red-square probe & capability cache |
| `modes` | `stick-safety::privatefs` | 4 | implemented (pending cargo test) | 0600/0700 file mode enforcement & restrictive umask |
| `msgshape` | `stick-telegram::msgshape` | 0 | partial | UTF-16 length + paragraph/line/word splitter done; fence carry-over, headings binding, WhatsApp/plain renderers in Phase 1 |
| `netpolicy` | `stick-safety::netpolicy` | 4 | implemented (pending cargo test) | Domain allow/deny lists (`net.allow`/`net.deny`, `STICK_NET_ALLOW`/`STICK_NET_DENY`) |
| `offline` | `stick-agent::offline` | 7 | implemented (pending cargo test) | Zero-LLM local answers (time, schedules, waiting, files, stored facts) when `AllDown` at step 0; defers model asks and announces once when back |
| `onboarding` | `stick-agent::onboarding` | 3 | planned | Saved bot token/allowlist overlay |
| `outbound` | `stick-agent::outbound` | 2 | planned | Send-to-others approval card & ledger |
| `outgoing` | `stick-telegram::outgoing` | 0 | partial | `outgoing_text` internal-marker strip + narration trim baseline; full style pipeline in Phase 1 |
| `pageparse` | `stick-tools::pageparse` | 2 | planned | Deterministic flight/fare/page value parser |
| `pagewatch` | `stick-web::pagewatch`, `stick-agent::watches` | 6 | implemented (pending cargo test) | Wired `stick-web::pagewatch` + `watches` store table + loop + `watch_add`/`watch_list`/`watch_stop` + deterministic `"stop watching ..."` |
| `pairing` | `stick-agent::pairing` | 2 | planned | One-time pairing codes when `unknown_senders: pair` |
| `patchfile` | `stick-tools::patchfile` | 2 | planned | Owner-applicable patch output |
| `people` | `stick-store::people` | 2 | planned | People graph, merges, contact tracking |
| `periods` | `stick-store::periods` | 2 | planned | Verified day/period foldups (`memory_periods`) |
| `phone` | `stick-integrations::phone` | 4 | deferred | Left out per owner 19 Dec 2026 (`VISION.md`) & `phone_enabled=false` |
| `photo_doc` | `stick-media::photo_doc` | 6 | implemented (pending cargo test) | Pure-Rust `.docx` / `.pdf` builder from transcribed photo text + provenance summary |
| `photo_pdf` | `stick-media::photo_pdf` | 6 | implemented (pending cargo test) | Multi-page JPEG-embedded PDF 1.4 with optional invisible selectable text layer (Pillow deskew omitted) |
| `photocache` | `stick-media::photocache` | 6 | implemented (pending cargo test) | `photo_cache` table ops; never deletes photos referenced by live `messages`, sweeps unreferenced backlog (7d/40/40 MB) |
| `plan` | `stick-agent::plan` | 1 | planned | Step tracker & `RepeatGuard` (rule 65) |
| `plugins` | `stick-tools::plugins` | 4 | deferred | Off by default (`plugins.enabled` empty); note: Rust binary uses WASM/subprocess plugins, not Python import |
| `prepush` | `stick-tools::prepush` | 3 | planned | Git pre-push review hook |
| `pricing` | `stick-store::usage` | 5 | implemented (pending cargo test) | Per-dimension `Rates`, `sane_rate`, `resolved_rates`, `price_from_catalog: false` free-by-config handling |
| `privatefs` | `stick-safety::privatefs` | 4 | implemented (pending cargo test) | Restrictive umask (0o077), mode hardening, and private file/dir creation |
| `procs` | `stick-tools::procs` | 2 | planned | Background command watch loop |
| `projindex` | `stick-tools::projindex` | 2 | planned | One-call workspace tree map |
| `prompts` | `stick-agent::prompts` | 1 | planned | Stable `FRONT` rules + generated `capabilities()` + `now_block()` |
| `protect` | `stick-safety::protect` | 4 | implemented (pending cargo test) | Protected file & glob guard blocking standing rules and accidental overwrites |
| `provenance` | `stick-store::memory` | 3 | implemented (pending cargo test) | Fact origin/trust/source message tracking (`V35`/`V50`) |
| `providerenv` | `stick-llm::providerenv` | 1 | planned | Saved API key store (`provider_env.json`, 0600) + redaction registration |
| `quiet` | `stick-agent::quiet` | 5 | implemented (pending cargo test) | Quiet-hours gate, urgent token/phrase break-through with `why_now`, `morning_line`, explicit-clock `local_hour` |
| `reacts` | `stick-telegram::reacts` | 2 | planned | Emoji reactions matching owner history |
| `receipt` | `stick-media::receipt` | 6 | implemented (pending cargo test) | Exact `i128` fixed-point `Dec` arithmetic, EU/US detection, `money_of`, `check`, duplicate/same-day merge, CSV `write_sheet` |
| `receipts` | `stick-store::receipts` | 2 | planned | `said` / `sent_files` message provenance |
| `recipes` | `stick-agent::recipes` | 2 | planned | Named multi-step recipes (`recipes`, `recipe_runs`) |
| `redact` | `stick-safety::redact`, `stick-core::redact` | 4 | implemented (pending cargo test) | Full issuer/entropy/Luhn/PEM/assignment scanner in `stick-safety::redact` wired into outbound replies and shell/code outputs |
| `refresh` | `stick-store::refresh` | 2 | planned | Ask once to refresh stale facts |
| `rehearsal` | - | - | skipped | Rehearsal scaffolding (not runtime owner behavior; see Skipped / Dead Weight) |
| `releases` | `stick-core::releases` | 3 | planned | Version, changelog, upgrade notices |
| `repo` | `stick-agent::repo` | 4 | implemented (pending cargo test) | Repo root, conventions (`Cargo.toml`, Python/Node), scoped tests, and indentation check |
| `research` | `stick-agent::research`, `stick-agent::web_tools` | 6 | implemented (pending cargo test) | Wired `stick-web` search + `read_page` + `passages` into runnable `web_research` tool formatted per V47 |
| `retrycmd` | `stick-agent::retry` | 2 | planned | Plain-word `"retry"` turn replay |
| `review` | `stick-tools::review` | 3 | planned | Ranked code review |
| `reviewfix` | `stick-tools::reviewfix` | 3 | planned | Single-finding review fix |
| `risk` | `stick-safety::risk` | 4 | implemented (pending cargo test) | Draft finished, bugs fixed (`other_high_matches`, UTF-8 `skeleton`, `OnceLock` regexes), wired into `ShellTool` |
| `rollup` | `stick-store::rollup` | 5 | implemented (pending cargo test) | Daily activity counters keyed by `(canonical_data_dir, day)`, 60s flush throttle, reads tokens from `usage` |
| `rows` | `stick-media::rows` | 2 | planned | Span-verified row extraction for tables/PDFs |
| `runningbuild` | `stick-core::buildinfo` | 7 | implemented (pending cargo test) | `.running-build` boot record with `/proc/<pid>/stat` liveness verification + `stick running-build` CLI |
| `runstate` | `stick-agent::runstate` | 2 | planned | Active run bookkeeping |
| `sandbox` | `stick-agent::sandbox` | 4 | implemented (pending cargo test) | Bubblewrap & firejail argv builder, leftover sweep, self-verifying probe, and `drop_failed` latch |
| `scoreboard` | - | - | skipped | Dev-only parity board tooling (see Skipped / Dead Weight) |
| `scoreline` | - | - | skipped | Dev-only one-line parity score tooling |
| `search` | `stick-web::search`, `stick-agent::web_tools` | 6 | implemented (pending cargo test) | Wired `SearchChain` + keyless HTML fallback + `rescue_query` + single-flight `SearchCache` + SQLite `search_cache` |
| `secondfactor` | `stick-safety::secondfactor` | 4 | implemented (pending cargo test) | Pure-safe-Rust RFC 6238 TOTP with persistent replay/lockout (`FactorKv`) and catastrophic-rm gate |
| `secretpaths` | `stick-safety::secretpaths` | 4 | implemented (pending cargo test) | Lookahead-free sensitive credential path detection |
| `secrets` | `stick-safety::secrets` | 4 | implemented (pending cargo test) | Model-blind `{{secret:NAME}}` vault (0600 plaintext fallback; no crypto crate linked) |
| `settings` | `stick-agent::settings` | 7 | implemented (pending cargo test) | Limit/preference-only settings (`quiet_hours`, `voice`, `brief`, `model`, `cap`, `shell`, `browser`, `allowlist`), comment-preserving `config.yaml` patch, `services.json`, store kv, widening-only `card_for`, `undo` (VISION V53) |
| `sheetwrite` | `stick-media::sheetwrite` | 6 | implemented (pending cargo test) | Pure-Rust `.xlsx` writer (inline strings/numbers, 20k rows / 200 cols, round-trips via `docread`) |
| `shellgate` | `stick-safety::shellgate` | 4 | implemented (pending cargo test) | Pure-Rust shell gate wrapping submodules below; corpus test ported from `corpus.json` |
| `shellgate/allowlist` | `stick-safety::shellgate::allowlist` | 4 | implemented (pending cargo test) | Known-safe read-only command allowlist (`env`/`printenv`/`ps` excluded) |
| `shellgate/ast_view` | `stick-safety::shellgate::ast_view` | 4 | implemented (pending cargo test) | Pure-Rust typed command view (precedence & `<<<` heredoc bugs fixed) |
| `shellgate/policy` | `stick-safety::shellgate::policy` | 4 | implemented (pending cargo test) | Top-level allow/ask/refuse policy with race-free `Config::resolve_substitutions` |
| `shellgate/rails` | `stick-safety::shellgate::rails` | 4 | implemented (pending cargo test) | Structural danger rails (`fetch-to-exec`, `raw-disk-op`, `catastrophic-delete`, etc.) |
| `shellgate/resolve` | `stick-safety::shellgate::resolve` | 4 | implemented (pending cargo test) | Wrapper option-arity resolution |
| `shellgate/substitute` | `stick-safety::shellgate::substitute` | 4 | implemented (pending cargo test) | Static `echo`/`printf` substitution resolver |
| `shellgate/tiers` | `stick-safety::shellgate::tiers` | 4 | implemented (pending cargo test) | Raise-only tier integration (`raise_tier`, `raise_tier_opts`) |
| `shellheredoc` | `stick-safety::shellheredoc` | 4 | implemented (pending cargo test) | Heredoc parser (draft finished) |
| `shelllex` | `stick-safety::shelllex` | 4 | implemented (pending cargo test) | Bounded shell lexer (draft finished) |
| `shellmask` | `stick-safety::shellmask` | 4 | implemented (pending cargo test) | Mask strings/comments in embedded python/perl/node/ruby/php/awk (`OnceLock` regexes) |
| `shellquotes` | `stick-safety::shellquotes` | 1 | planned | Quote stripping |
| `shellresolve` | `stick-safety::shellresolve` | 4 | implemented (pending cargo test) | Script operand & flag resolution |
| `shellrun` | `stick-agent::shellrun` | 4 | implemented (pending cargo test) | Env allowlist, rlimits, pgroup/session kill, `STOP_GEN` + `scope_gen` race guard, absolute-path reroute, 3-state `require_sandbox_state`, `pre_exec` Landlock before `RLIMIT_NOFILE` |
| `shellshape` | `stick-safety::shellshape` | 4 | implemented (pending cargo test) | Normalized command projection |
| `silence` | `stick-agent::silence` | 2 | planned | Silence sweep for unanswered asks/tasks |
| `skillhub` | `stick-agent::skillhub` | 3 | planned | Skill discovery hub |
| `skillimport` | `stick-agent::skillimport` | 3 | planned | Validated URL skill import & update drafts |
| `skillledger` | `stick-agent::skillledger` | 2 | planned | Skill undo ledger |
| `skilllint` | `stick-agent::skilllint` | 2 | planned | Skill validation linter |
| `skillprovenance` | `stick-agent::skillprovenance` | 2 | planned | Skill source tracking |
| `slidewrite` | `stick-media::slidewrite` | 6 | implemented (pending cargo test) | Pure-Rust `.pptx` writer (max 200 slides, round-trips via `docread` and `docedit`) |
| `smoke` | `stick` (`src/main.rs`) | 7 | implemented (pending cargo test) | `stick smoke` CLI opening temp SQLite store, checking FTS5, `user_version == 7`, and `app_outbox` round-trip |
| `soak` | `stick::ops::soak` | 3 | planned | Long-run fake-backed leak/RSS soak test |
| `sources` | `stick-agent::sources` | 3 | implemented (pending cargo test) | Source attribution footer for grounded replies & research |
| `store` | `stick-store` | 0 | partial | Exact Python `SCHEMA`, WAL, migrations 1..=7, kv, messages, tasks, turns, delivery, pool state done; full memory/recall/respell/supersede/people/decisions/schedules/watches in Phases 1-2 |
| `style` | `stick-telegram::style` | 1 | planned | No praise openers, no uninvited emoji, no machinery narration |
| `summ` | `stick-agent::summ` | 2 | planned | Rolling chat summary |
| `sysprompt` | `stick-agent::sysprompt` | 1 | planned | Prompt window fitting |
| `telegram` | `stick-telegram` | 0 | partial | Long poll, `STICK_TG_API`, allowlist, offset commit, `forward_origin`, HTML/plain send, UTF-16 split, obligation rows, `may_have_landed`, `/start`+`/help` menu done; media/voice/albums/group buffer/status indicator/outbox flush loop in Phases 1-2 |
| `telemetry` | `stick::ops::telemetry` | 4 | deferred | Optional OTLP export; off unless `telemetry.otlp_endpoint` set |
| `threatscan` | `stick-core::threatscan` | 3 | implemented (pending cargo test) | Invisible/lookalike/TAG/variation-selector/base64/rot13 scanner & write-time memory guard (`V36`) |
| `threads` | `stick-store::threads` | 2 | planned | Weekly owed-threads review |
| `timeline` | `stick-store::timeline` | 2 | planned | Time-window memory queries |
| `tools` | `stick-tools` | 1 | planned | Tool dispatch, `READ_ONLY_TOOLS`/`WRITE_TOOLS`, deny globs, core file/memory/history/task/schedule tools |
| `toolsearch` | `stick-tools::toolsearch` | 2 | planned | BM25/keyword tool discovery |
| `translit` | `stick-media::translit` | 6 | implemented (pending cargo test) | `has_devanagari` exact; `to_latin` pass-through (no `indic-transliteration` crate in offline workspace) |
| `tts` | `stick-media::tts` | 6 | implemented (pending cargo test) | `primary_engine == voice_plan("en")[0]`, `policy` matrix, Devanagari-safe `speakable`, chunk caps, `/audio/speech` client + optional `ffmpeg` helper |
| `turnreview` | `stick-agent::turnreview` | 2 | planned | Post-turn quote-grounded tentative memory review |
| `unconfined` | `stick-agent::unconfined` | 4 | implemented (pending cargo test) | Default-deny floor when no proven sandbox wraps a shell command (`unconfined_refuse`) |
| `unitrecord` | `stick::ops::unitrecord` | 3 | planned | systemd unit exit-status reader |
| `unreadable` | `stick-media::unreadable` | 6 | implemented (pending cargo test) | Explicit `Unreadable` error separating missing files from unparseable files |
| `untrusted` | `stick-safety::untrusted` | 4 | implemented (pending cargo test) | Pure-Rust ZIP central-directory + PDF active-action + magic-byte sniffer; heavy subprocess doc extraction deferred to `stick-media` |
| `update` | `stick::ops::update` | 3 | planned | Card-gated self-update |
| `upgrade` | `stick::ops::upgrade` | 3 | planned | Upgrade + rollback orchestration |
| `usage` | `stick-store::usage` | 5 | implemented (pending cargo test) | Token/cost ledger, finite cap validation, 80%/cap once/day notices, blind-cap warning, zero-LLM weekly digest, fixed yesterday in `report()` (V66) |
| `userbot` | `stick-integrations::userbot` | 4 | deferred | Off by default (`userbot.enabled`); MTProto client out of scope |
| `vault` | `stick-store::vault` | 2 | planned | Markdown entity vault + `vault_fts` |
| `vaultgate` | `stick-safety::vaultgate` | 4 | implemented (pending cargo test) | Host- and origin-scoped secret fill approval gate |
| `verify` | `stick-agent::verify` | 2 | planned | Proof check before sealing `DONE` |
| `vision` | `stick-media::vision` | 6 | implemented (pending cargo test) | Magic-byte `sniff`, lossless EXIF/IPTC/COM/XMP/text strip (JPEG/PNG/GIF/WebP, refuses unparseable), album budget caps |
| `visible` | `stick-safety::visible` | 4 | implemented (pending cargo test) | `scrub_ids` + placeholder stripping |
| `waimport` | `stick-store::waimport` | 3 | planned | Resumable WhatsApp chat export import |
| `walcompare` | `stick-store::walcompare` | 3 | planned | Parked-WAL diff |
| `walimport` | `stick-store::walimport` | 3 | planned | Parked-WAL fact recovery |
| `waonboard` | `stick-integrations::whatsapp::onboard` | 4 | deferred | Off by default (`whatsapp.enabled`) |
| `wasm` | `stick-tools::wasm` | 4 | deferred | Optional WASM tool sandbox (`wasmtime` too heavy unless requested) |
| `watch` | `stick::ops::watch` | 3 | planned | Health watcher |
| `webread` | `stick-web::webread`, `stick-agent::web_tools` | 6 | implemented (pending cargo test) | Wired guarded `read_page` + `passages` into `web_fetch` tool with untrusted wrapper |
| `whatsapp` | `stick-integrations::whatsapp` | 4 | deferred | Off by default (`whatsapp.enabled`) |
| `why` | `stick-agent::why` | 2 | planned | Answer `"why did you say that"` from `said`/`turns` |
| `windowcheck` | `stick-llm::windowcheck` | 2 | planned | Context-window floor enforcement |
| `words` | `stick-core::words` | 7 | implemented (pending cargo test) | Strips exception/error type prefixes so owner-facing failure lines stay in plain words (VISION V42) |
| `workerd` | `stick-agent::workerd` | 2 | planned | Worker subprocess entry (single `stick --worker <id>` mode) |
| `worktree` | `stick-tools::worktree` | 3 | planned | Per-worker git worktree isolation |
| `world` | `stick-web::world`, `stick-web::dates`, `stick-agent::web_tools` | 6 | implemented (pending cargo test) | Wired offline unit conversion, date math, and relative-date resolution into `world_facts` tool |

**Summary:** 242 modules mapped — **0 silently dropped**.
- **Implemented / partial through Phase 7** (note: Phases 3–7 await the external `cargo test` run): core agent loop, tools, safety/sandbox/`shellgate`, memory/recall/decisions/compaction, 17-guard evidence chain, schedules/quiet/heartbeat/brief/mempressure/usage/budget/backup/doctor/health, media/PDF/OOXML/vision/receipts/ASR/TTS, Google Workspace/IMAP/MCP/CDP browser/`stick-web` wiring & watches, Phase 7 loopback `appapi` + SSE + read-only `/dashboard` + consent pages, `goals`, `checkpoint`, `settings`, `firstrun`, `offline`, `access` (V77–V79), `atomicwrite`, `buildinfo`/`runningbuild`, `elide`, `labels`, `words`, `kanban`, `smoke`, plus `deploy/stick-rust.service` and `deploy/install-rust.sh`.
- **Still missing / `planned` (not yet ported)**:
  - Operations & self-update: `boxreport`, `configguard`, `crashdump`, `crashnote`, `diskguard`, `envcheck`, `generations`, `installcheck`, `releases`, `soak`, `unitrecord`, `update`, `upgrade`, `watch`, `windowcheck`.
  - Background & tooling helpers: `approvals_suggest`, `bgjob`, `bgtasks`, `channels`, `cmdhist`, `codecheck`, `conventions`, `conventionsfile`, `diffreview`, `dirlock`, `diskfull`, `downloads`, `filefind`, `filelinks`, `fixbatch`, `gitrun`, `hygiene`, `hygienegate`, `pageparse`, `patchfile`, `prepush`, `procs`, `projindex`, `retrycmd`, `review`, `reviewfix`, `rows`, `runstate`, `shellquotes`, `toolsearch`, `workerd`, `worktree`.
  - Memory, skills & multi-channel polish: `contextfiles`, `curator`, `deadmark`, `dream`, `export`, `groups`, `memfiles`, `messaging`, `modelcaps`, `onboarding`, `outbound`, `pairing`, `people`, `periods`, `plan`, `prompts`, `providerenv` (standalone HTTP/UI route beyond `firstrun` file write), `reacts`, `receipts`, `recipes`, `refresh`, `silence`, `skillhub`, `skillimport`, `skillledger`, `skilllint`, `skillprovenance`, `style`, `summ`, `sysprompt`, `threads`, `timeline`, `turnreview`, `vault`, `verify`, `waimport`, `walcompare`, `walimport`, `why`, `hook`, `hook_coalesce`, `hooks`, `index`.
  - Minor Phase 7 gaps: `POST /v1/provider` pinning in `stick/src/main.rs::DaemonAppHooks` returns `pinned: null` instead of pinning a provider; `appapi::MAX_BODY` is capped at 20 MB (below Python's 4 × 50 MB) for 1c/2GB safety; Android/app UI remains last priority per V84.
- **Explicitly deferred / off-by-default**: `a2a`, `embed`, `embedding`, `gateway`, `home`, `hook_mcp_events`, `mcp_server`, `mirror`, `phone` (excluded per owner 19 Dec 2026), `plugins`, `telemetry`, `userbot`, `waonboard`, `wasm`, `whatsapp` (plus `skipped`: `lookup_asks`, `lookup_devset`, `lookup_exam`, `lookup_metrics`, `mcp_sdk`, `rehearsal`, `scoreboard`, `scoreline`).

---

## 3. Parity Test Strategy

1. **Schema & migration round-trip (Python <-> Rust):**
   - Open a fresh Rust-created `stick.db` with Python `Store` (verify zero pending
     migrations, identical table/column/index/FTS5 definitions, `user_version == 7`).
   - Open Python's `OLD_SCHEMA` fixture (`backend/tests/fixtures/store-before-depth.db`
     and hand-built v0 DBs) with Rust `SqliteStore`: assert every row survives,
     backfills (`delivered=1`, `ack_sent=1`, `watches.created`) match, backup is
     taken and integrity-checked, `TooNew` refuses higher versions untouched, and
     1-step `downgrade` matches `NeedRestore` past one step.
2. **End-to-end fake-server harness (Phase 0 delivered):**
   - Spin up real loopback TCP fake Telegram Bot API (`STICK_TG_API`) and fake
     OpenAI-compatible `/chat/completions` servers inside `cargo test` using
     `tokio::net::TcpListener`.
   - Drive the full `stick-agent` loop against them: allowlist filtering
     (stranger silently ignored, no model call, no reply), stop-word preemption
     (zero model calls, running task cancelled, confirmed reply), provider 429
     failover + cooldown skip on next turn, `/help` plain-word reply with no
     commands, `/tasks` slash-stripping, offset committed only after handling,
     message persistence in SQLite.
3. **Behavioral port of `backend/tests/` invariants (Phases 1–3):**
   - `test_no_commands.py` -> menu is only `start`/`help`, slash stripped, no
     reply hints at slash commands (with planted-string self-check).
   - `test_the_chain_order_is_a_rule.py` -> exact 17-guard `EVIDENCE_ORDER`,
     missing guard refused, nothing added withdrawn later.
   - `test_stop_stops_the_work.py` + `test_stop_covers_the_start_window.py` ->
     stop cancels live work and self-kills commands started across the stop race.
   - `test_a_steer_is_split_by_overlap.py` -> zero-overlap ask never hits judge.
   - `test_one_ask_one_reply.py` -> one whole message, no duplicate or
     contradictory ack, ambiguous send never retried.
   - `test_shellgate_corpus.py`, `test_secret_leak_table.py`,
     `test_injection_redteam.py`, `test_recall_respell.py`,
     `test_memory_standing_migration.py`.
4. **Resource & soak checks (Phase 3):**
   - Run `stick --soak` on fake servers under a 1-core / 2 GB memory ceiling;
     assert bounded RSS, no unbounded SQLite table growth, zero leaked tasks,
     and clean WAL checkpoints.
5. **Differential parity replay (Phase 3):**
   - Replay scripted `VISION.md` acceptance conversations through both Python
     and Rust against the same mock responses and diff observable outputs:
     outbound messages, DB rows, task states, approval cards, and redacted logs.

---

## 4. Skipped / Dead Weight

Modules deliberately not ported because they do not serve the owner at runtime
or are outside `docs/VISION.md`:

- **Dev-only scoring & board tooling**: `scoreboard`, `scoreline`, `lookup_asks`,
  `lookup_devset`, `lookup_exam`, `lookup_metrics` — development eval and parity
  board scripts with no runtime role in `stick`.
- **Rehearsal scaffolding**: `rehearsal` — release-rehearsal harness; replaced
  by real `cargo test` suites and `stick doctor` / `stick backup-check`.
- **Excluded by `docs/VISION.md`**: `phone` (owner excluded phone/desktop
  control on 19 Dec 2026).
- **Off-by-default / deferred modules** (updated through Phase 7; `appapi`,
  `browser*`, `mcp`, `mcp_auth`, and `mcpshape` were ported in Phases 4–7):
  `a2a`, `embed`, `embedding` (no ONNX/vector DB on 1c/2GB box by default),
  `gateway`, `home`, `hook_mcp_events`, `mcp_server`, `mirror`, `plugins`,
  `telemetry`, `userbot`, `waonboard`, `wasm`, `whatsapp`.
- **Separate crate boundary**: redaction, risk scoring, and shell-gate checks
  are owned by `stick-safety` (not duplicated in Phase 5; `stick doctor` reports
  `safety` as `skip`).
- **Phase 4 skips**: macOS seatbelt sandbox backend (Linux VPS target only);
  Python-in-process subprocess document extraction inside `untrusted` (deferred
  to `stick-media`; pure-Rust magic-byte/ZIP/PDF sniffing is implemented);
  Python monkeypatch tests for missing optional modules.
- **No external crates added in Phase 4**: pure-safe-Rust SHA-256/SHA-1/HMAC-SHA1/Base32/TOTP
  in `stick-safety::crypto`, strict minimal YAML parser in `shellrun::require_sandbox_state`,
  and Linux-only minimal `extern "C"` syscalls in `landlock.rs`, `shellrun.rs`, and `privatefs.rs`.
  `secrets.rs` uses 0600 plaintext storage (no encryption crate linked).
- **Phase 6 skips & external-crate constraints**: `mcp_sdk` skipped (no official
  Rust SDK crate in offline lockfile; JSON-RPC stdio + HTTP/SSE implemented
  directly in `stick-integrations::mcp`); `indic-transliteration` absent so
  `translit::to_latin` returns input unchanged; Pillow/OpenCV absent so
  `photo_pdf` omits automatic deskew and embeds stripped JPEGs directly;
  `tokio-rustls` absent so `imap::PlainImapTransport`/`PlainSmtpTransport`
  fail closed for non-loopback plaintext hosts (use a local TLS tunnel or add
  `tokio-rustls` later); `docgen` uses Helvetica/Bold WinAnsi core fonts (no
  bundled Noto TTF); `zip_pure` writes method-0 `STORE` ZIPs while reading both
  `STORE` and RFC 1951 `DEFLATE`; `StdioClient` uses `Child::kill` under
  `#![deny(unsafe_code)]` instead of `unsafe pre_exec` pgid kill; `stick-web`
  was left completely untouched while another agent reviews it.
- **Phase 7 skips & constraints**: `deploy/install-rust.sh` and
  `deploy/stick-rust.service` sit alongside Python's untouched `deploy/install.sh`
  and `deploy/stick.service` (with `--upgrade`/`--rollback`/`--uninstall`/
  `STICK_DRY_RUN=1`/`STICK_ROOT=...`). `appapi::MAX_BODY` is capped at 20 MB
  (vs Python's 4 × 50 MB) to bound memory on a 1c/2GB VPS while keeping the
  50 MB per-attachment check. `POST /v1/provider` pinning in
  `stick/src/main.rs::DaemonAppHooks` returns `pinned: null` (provider list
  works; runtime pinning not yet wired). No new external crates were added in
  Phase 7; `secrets.rs` remains 0600 plaintext fallback.

---

## 5. Improvements over Python

Every change preserves `docs/VISION.md` rules and drop-in compatibility with
existing `config.yaml` and `stick.db`:

1. **`usage::report()` yesterday bug fixed**: Python `backend/stick/usage.py::report()`
   called `today(-1)` where `today(offset_days)` subtracted `offset_days`,
   silently displaying *tomorrow*'s spend as *Yesterday*. Rust calls
   `tz::day_offset(tz_name, now, 1)` for yesterday and `day_offset(..., -1)` for
   the reset date (`VISION V66`), with exact reset time in owner timezone.
   Test: `stick-store/tests/phase5.rs::usage_caps_unpriced_notices_digest_and_yesterday_fix_v66`.
2. **`budget::enforce_memory()` protects `standing=1` and unindexes `memory_fts`**:
   Python `budget.py::_memory` filtered `pinned=0` only (exposing undated
   money/obligation/quantity facts required by `VISION V35` to compaction) and
   deleted rows from `memory` without removing them from `memory_fts`. Rust
   excludes `pinned=0 AND standing=0` and executes FTS5 external-content delete
   with the full row `text` before `DELETE FROM memory`.
   Test: `stick-store/tests/phase5.rs::budget_dry_run_rollups_memory_standing_protection_fts_and_logs`.
3. **Unified strict timezone handling (`stick_core::tz`)**: Python `quiet.py::hour_in`
   silently fell back to box local time on unknown zones while `dates.py::day_in`
   raised. Rust routes every zone lookup through a single pure-safe-Rust RFC 8536
   TZif (v1/v2/v3) + POSIX TZ rule parser with no external crates, no `unsafe`,
   and no process-global `TZ` mutation; unknown non-empty names return `Err`.
   Raw POSIX rules without path separators (e.g. `EST5EDT,M3.2.0,M11.1.0`) also
   work directly while traversal paths are rejected.
   Tests: `stick-core::tz::tests::*`,
   `stick-agent/tests/phase5.rs::cron_names_aliases_clamping_dst_and_cadence_words`,
   `stick-agent/tests/phase5.rs::quiet_hours_hold_flush_urgent_and_missing_clock`.
4. **Backup naming, UTC stamps, and read-only verification (`stick_store::backup`)**:
   Python `backupcheck.py` only recognized `solus-*.db` and parsed stamps with
   local `mktime`. Rust recognizes `solus-*.db`, `stick-*.db`, and
   `pre-migration-<tag>-<stamp>.db`, parses stamps in UTC, checks snapshots
   strictly read-only without copying multi-GB DBs into `/tmp`, and uses SQLite's
   online Backup API.
   Test: `stick-store/tests/phase5.rs::backups_classify_verdicts_rotate_restore_and_boot_line`.
5. **Doctor stale-PID check when `stick.lock` is missing**: `stick doctor` now
   flags and `--fix` removes a dead `stick.pid` whether `stick.lock` is `free`
   or `missing` (matching the Rust daemon's pidfile lifecycle).
   Test: `stick/src/ops/doctor.rs::tests::check_and_repair_dry_run_vs_fix_and_safety_skipped`.
6. **ASCII slice guard in cron name parsing**: `cron::parse_named` guards
   `tok.is_ascii()` before slicing `&low[..3]` so non-ASCII tokens never panic.
   Test: `stick-agent/tests/phase5.rs::cron_names_aliases_clamping_dst_and_cadence_words`.
7. **Zero-`unsafe` Linux probes**: `mempressure` (`/proc/self/limits` -> cgroup
   v2 -> `/proc/meminfo`) and `health` (`/proc/locks` inode match +
   `/proc/<pid>/cmdline` + read-only SQLite URI) enforce `#![deny(unsafe_code)]`.
   Tests: `stick-agent/tests/phase5.rs::mempressure_hysteresis_blocks_delegate_and_resumes_v54_v55`,
   `stick/src/ops/health.rs::tests::reports_down_missing_key_loops_and_never_leaks_secret`.
8. **Phase 4 draft bug fixes (`stick-safety`)**: Fixed negative-lookahead regex
   panic in `secretpaths::is_inside_secret`, inverted `other_high_matches` check
   and UTF-8 byte-slice panic in `risk::skeleton()`, `segments()` separator typo,
   `unknown_verb` ignoring `script_of`, `(*pos).min(n)` precedence and `<<<`
   heredoc handling in `shellgate::ast_view`, `pathutil::normpath` `//` handling,
   and hoisted hot-path regexes via `OnceLock` in `risk.rs` and `shellmask.rs`.
   Tests: `stick-safety/tests/test_risk.rs`,
   `stick-safety/tests/test_shellgate_corpus.rs`,
   `stick-safety/tests/test_row48_masking_order.rs`,
   `stick-safety/tests/test_row48_shell_resolver.rs`.
9. **Pure-Rust `shellgate` + race-free `Config::resolve_substitutions`**: Avoids
   a C `tree-sitter-bash` dependency on a 1c/2GB box and replaces Python's
   process-global substitution toggle with a per-call field so parallel tests
   and turns cannot race.
   Test: `stick-safety/tests/test_shellgate_corpus.rs`.
10. **Precomputed async-signal-safe `pre_exec` + `landlock::probe_wall`**:
    `landlock::prepare()` allocates all `CString` paths in the parent;
    `shellrun::run()` precomputes `task_count()` and all rlimits before `spawn()`.
    `pre_exec` applies `PreparedWall::restrict()` *before* lowering
    `RLIMIT_NOFILE` (fixing Python's 12-23 CI failure). `landlock::probe_wall`
    uses `Command::new("/bin/sh")` + `pre_exec` instead of raw `fork()`.
    `landlock.rs` uses `*const std::ffi::c_char` for x86_64/aarch64 portability.
    Test: `stick-agent/tests/phase4.rs::test_shell_env_scrub_reroute_timeout_and_stop_gen`.
11. **Zero-dependency crypto, strict minimal YAML, and central-dir ZIP sniff**:
    `stick-safety::crypto` implements SHA-256, SHA-1, HMAC-SHA1, Base32, and
    constant-time compare in pure safe Rust; `shellrun::require_sandbox_state`
    parses JSON + strict minimal YAML failing closed on tabs/malformed lines;
    `untrusted::sniff` scans ZIP central directories and PDF active actions
    without inflating payloads; `codepatch`/`checkpoints` append temp suffixes
    instead of `with_extension` to prevent cross-extension collisions.
    Tests: `stick-safety/tests/test_phase4_safety.rs::crypto_matches_known_vectors`,
    `stick-safety/tests/test_phase4_safety.rs`,
    `stick-agent/tests/phase4.rs::test_codepatch_editset_checkpoints_and_codeexec`.
12. **Plain-word rule-revoke guard avoids swallowing memory forgets**:
    `handle_message` only dispatches `approvals::parse_revoke_plain` when the
    message explicitly names a rule/approval/allow term, so `"forget that I like tea"`
    still flows to memory/front chat instead of returning `"No saved approval rule"`.
    Test: `stick-agent/tests/phase4.rs::test_approval_cards_standing_rules_secondfactor_and_revoke`.
13. **Phase 6 `stick-media` zero-dependency Office/PDF/image stack + exact decimal receipts**:
    Pure-safe-Rust RFC 1951 DEFLATE inflate (`zip_pure::inflate` + `zlib_decompress`)
    reads real compressed `.docx`/`.xlsx`/`.pptx`/PDF FlateDecode files offline;
    `receipt::Dec` uses exact `i128` scaled integer arithmetic (zero `f64` drift
    on `0.1 + 0.2 == 0.3`), EU/US decimal detection, and `money_of` prefix
    stripping; `vision::strip_metadata` losslessly removes EXIF/XMP/IPTC/COM/text
    metadata from JPEG/PNG/GIF/WebP and refuses unparseable containers.
    Tests: `stick-media/tests/phase6_media.rs::zip_inflate_store_and_safety_checks`,
    `docs_pdf_xlsx_pptx_roundtrip_and_docedit`, `vision_metadata_stripping_photo_pdf_and_photocache`,
    `receipt_exact_decimals_merge_and_csv`.
14. **Phase 6 `gauth` pooled HTTP client, `gcal` `externalOnly` fix, `gdocs` marker spacing**:
    Reuses one `reqwest::Client` (lower RAM/TLS overhead on 1c/2GB) with
    `stick-web::netpolicy::Policy`, fixes lowercase `"externalonly"` -> `"externalOnly"`
    in `gcal::normalize_notify`, keeps `FREQ=` in `cut_rule`, and keeps leading/trailing
    spaces outside `**`/`*` in `gdocs::render_structure`.
    Test: `stick-integrations/tests/phase6_integrations.rs::google_workspace_units_and_loopback_mocks`.
15. **Phase 6 `imap` host-scoped secrets + RFC 2047 full addresses + read-only guard**:
    Resolves mailbox passwords through `stick_safety::secrets::resolve` scoped to
    `imap://host` / `smtp://host` (fixing Python's raw `_load()` bypass), decodes
    RFC 2047 encoded words in full `From`/`Subject` headers, refuses mutating IMAP
    commands and `BODY[]` without `.PEEK[]`, and fails closed for non-loopback
    plaintext connections.
    Test: `stick-integrations/tests/phase6_integrations.rs::imap_read_only_invariants_rfc2047_and_approval_gate`.
16. **Phase 6 `tts` engine agreement + `asr` strict retry/cap gating**:
    Fixes `primary_engine(cfg) == voice_plan("en", cfg)[0]`, enforces 408/429/5xx-only
    retries (never retrying other 4xx), checks size/duration caps before upload,
    and preserves Devanagari combining marks in `speakable`.
    Test: `stick-media/tests/phase6_media.rs::asr_retries_caps_seams_and_tts_policy`.
17. **Phase 6 `delivery::spoken_safe` scrubs relative paths (VISION V61)**:
    Strips both absolute (`/tmp/x/y.pdf`) and relative (`out/w34/r.md`) paths from
    spoken lines without breaking `guard::clean_visible`'s existing test.
    Test: `stick-agent/tests/phase6.rs::delivery_rules_v59_v60_v61_v62`.
18. **Phase 6 `mcp` HTTP redirect refusal + egress pinning + env/header-name fingerprint**:
    Sets `max_hops: 0` on MCP POST requests through `stick-web::egress`, rebuilds
    schemas via allowlist, pins configs via SHA-256, and hashes env/header *names*
    (never values) into the 8-hex standing-rule key.
    Test: `stick-integrations/tests/phase6_integrations.rs::mcp_security_pins_schema_allowlist_and_http_client`.
19. **Phase 7 zero-cycle `AppEventSink` + pure-safe-Rust loopback `appapi`**:
    Avoids adding `stick-store`/`stick-agent` deps to `stick-integrations` by
    putting `AppEventSink` and default `Store` methods in `stick-core`, SQLite
    backing in `stick-store::appstore` (keeping `PRAGMA user_version = 7`),
    pure-safe-Rust HTTP/1.1 + SSE in `stick-integrations::appapi`, and wiring in
    `stick/src/main.rs` (`LateAppSink`). Reuses `stick-safety` (`crypto`,
    `privatefs`, `consent`, `secondfactor`, `secrets`, `visible`, `redact`) and
    enforces `#![deny(unsafe_code)]`.
    Tests: `stick-agent/tests/phase7.rs::appapi_auth_lockout_origin_and_dashboard`,
    `appapi_message_probe_dedupe_sse_deltas_and_whole_telegram`,
    `appapi_files_settings_secrets_memory_board_and_consent`.
20. **Phase 7 structured `access_manifest` & grant-resume (VISION V77–V79)**:
    Python's `need_access` only logged a plain blocker string; Rust's
    `NeedAccessTool` writes a structured `AccessRecord` (`done_so_far`,
    `unblock_hint`, `original_brief`) into `kv["access_manifest"]`, keeps
    unblocked sibling jobs running, and `Agent::grant_access` confirms in one
    line while resuming the full original brief.
    Test: `stick-agent/tests/phase7.rs::settings_firstrun_offline_and_access_v53_v76_v77_v78_v79`.
21. **Phase 7 dependency-free `atomicwrite`, `buildinfo`, `elide`, `words`**:
    Uses `pid + nanos + seq` sibling temp files (no RNG crate), compile-time
    `option_env!("STICK_BUILD_SHA")` + `/proc/<pid>/stat` parsing anchored on
    the last `)` (handles parens in `comm`), and regex-free `elide` / `words`.
    Tests: `stick-core::{atomicwrite,buildinfo,elide,labels,words}::tests::*`,
    `stick-agent/tests/phase7.rs::settings_firstrun_offline_and_access_v53_v76_v77_v78_v79`.
22. **Phase 7 `deploy/install-rust.sh` atomic binary swap + preflight**:
    Swaps `stick.new -> stick` keeping `stick.prev` for `--rollback`, runs
    `stick --check` before restarting systemd, handles `SOLUS_* -> STICK_*`,
    and fixes unset `STICK_TG_TOKEN` emitting empty YAML (`enabled: false`).

---

## 6. From jcode

Evaluated `ref/jcode` (`docs/SWARM_ARCHITECTURE.md`, `docs/MEMORY_ARCHITECTURE.md`,
`crates/jcode-swarm-core`, `crates/jcode-compaction-core`) strictly against
`docs/VISION.md` on a **1 core / 2 GB VPS** (read as data only; edition-2024
syntax avoided to keep MSRV 1.75 / edition 2021):

**Adopted:**
- **`jcode-swarm-core`** -> `stick-agent/src/loops.rs`: typed lifecycle states
  (`LoopStatus`: `Running`, `RunningStale`, `Stopped`, `Failed`, `Crashed`),
  lock-free bounded snapshot model (`LoopSnapshot` persisted to
  `kv["loops_state"]`), `derive_task_label` (clean 1-line label), and
  `recent_output_tail` (UTF-8-safe tail within 4-bytes/token budget).
- **`jcode-compaction-core`** -> `stick-agent/src/compact.rs`:
  `safe_compaction_cutoff_by_id` (ID-matched backward walk preserving
  assistant/tool pairs across interleaved steering messages, returning `0` if
  unmatched) and `truncate_tool_result_head_tail` (50% head + 25% tail on UTF-8
  boundaries so trailing errors stay intact), wired into `split_worker`,
  `split_front`, and `render_middle`. Phase 6 added flat `IMAGE_TOKEN_COST = 1600`,
  `is_image_rejection_error`, `strip_all_images_in_values`,
  `emergency_strip_large_images`, and VPS-scaled `decay_old_tool_images`
  (4 MiB trigger / 2 MiB keep instead of jcode's 48 MiB / 24 MiB) to keep free-tier
  photo turns from poisoning chat sessions or triggering triple compactions.
- **`jcode-compaction-core`** -> `stick-llm/src/lib.rs`:
  `is_context_limit_error` and `is_payload_too_large_error` with standalone
  status-code check (`contains_independent_status_code`) and `has_rate_limit_marker`
  guard so `"exceeded by 413 tokens"` is never misclassified as HTTP 413 or 429.
- **`docs/MEMORY_ARCHITECTURE.md`**: validated keeping local embeddings, ONNX,
  and vector DBs out of default builds on a 1 core / 2 GB host.

**Rejected (and why):**
- **Jev remote Decisions recall**: sends private owner memories off-box and
  needs separate/paid credentials, violating V06/V32/V35/V71.
- **Multi-agent swarm DMs, `ChannelIndex` topic channels, `VersionedPlan` DAG,
  Worktree Managers, `MAX_SWARM_MEMBERS = 1000`**: heavyweight team orchestration
  unneeded for a single-owner 1c/2GB assistant (violates V03/V04/V06/V94).
- **`SYSTEM_OVERHEAD_TOKENS = 18_000`, `DEFAULT_TOKEN_BUDGET = 200_000`,
  48 MiB / 24 MiB image decay thresholds, semantic embedding cache, OpenAI
  encrypted compaction blobs**: sized for desktop/paid coding models, not free
  tiers and a 2 GB VPS.
- **Phase 4 review**: no extra safety/sandbox primitives adopted from
  `jcode-swarm-core` or `jcode-compaction-core` (Stick's `bwrap` -> `landlock` ->
  `firejail` -> `unconfined` ladder, `shellgate`, `deny`, `egress`, `consent`,
  and `secondfactor` already enforce stricter single-owner VPS isolation than
  desktop swarm workers).
- **Phase 7 review**: kept the single-process loopback HTTP/1.1 + SSE `appapi`
  over SQLite `app_outbox` instead of adopting jcode's multi-client Unix daemon
  IPC, swarm coordinator, or remote Decisions memory layer (better fit for one
  owner on 1 core / 2 GB and matches `docs/APP_INTERFACE.md` + `VISION V03/V04/V06/V84`).
