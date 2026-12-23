**Design notes, not behaviour.** The rules live in [VISION.md](VISION.md); this file holds the decisions behind the shape - parity, the WhatsApp import, deployment, the sandbox, environment parity.

# Solus design notes

Constraints that hold for everything below: free models and free tools only (NIM and OpenRouter free tiers), always on under systemd on a headless Linux VPS he runs himself, the live interface is a Telegram chat plus a WhatsApp Cloud API channel that is built and starts only once Meta's three credentials exist (docs/WHATSAPP.md; a dedicated number and Meta's free conversation allowance are the owner's to supply) - no web UI, no app, nothing device-side. Every capability (chat, worker reports, reminders, imports, approvals, memory review) must be reachable and usable through chat messages alone. No hardcoded provider rates (configured or learned), every behavior knob lives in config.yaml with a default, and secrets never go through chat. The Android tree stays in the repo but is not part of this product; the on-device deploy doc is docs/legacy/.

## 1. Capability parity

Target: everything the owner's Instinct can do, Solus can do, on the same free-only terms. Status is what the code and tests say today.

| Capability | Status | Notes |
| --- | --- | --- |
| Forever chat with layered memory | Landed | One continuous chat, rolling summary with versions and rebuild from archive, facts with trust tags, dated recall, daily notes, nightly pass, memory files (USER, MEMORY, PEOPLE, PROJECTS), standing rules kept outside the summary, forget that scrubs archive, summaries and files. | <!--claim: forever_chat | file=stick/store.py -->
| Fragment stitching and mid-task steering | In test | Merging a burst of short messages into one request and redirecting a running task from chat. | <!--claim: fragment_stitching | file=stick/agent.py -->
| Background workers with verification | Landed, one part queued | Uncapped worker pool, per-worker timeout, approval gates, tentative-fact gate. Queued: a verify step before a worker's final report, and stable worker names in delivery lines. | <!--claim: background_workers | file=stick/agent.py -->
| Web research with sources | Landed | web_search and web_fetch with untrusted-content wrapping and the weak-source gate. The source list landed 2026-12-16 (stick/research.py + stick/webread.py, the web_research tool: every excerpt carries the URL it was read from and the answer closes with 'Sources for the answer (the pages actually quoted)'). The cross-check for claims that rest on one page landed: research.check (stick/research.py:302, called at tools.py:6902) marks a claim carried by exactly one page as resting on one source rather than as verified, with tests/test_research_claims.py and tests/test_claims_are_earned.py on main. | <!--claim: web_research | file=stick/tools.py -->
| Scheduled reminders and follow-ups | Landed | Reminders, cron-style schedules, watches, the commitments ledger (promises with due dates, overdue ones surface in the heartbeat). | <!--claim: reminders_and_schedules | file=backend/stick/cron.py -->
| Notes and document saving | Landed | Daily notes, memory files the owner edits, write_file under out/, memory export to markdown. | <!--claim: notes_and_documents | file=stick/tools.py -->
| File ingest and export | Partly landed | read_document, pdf, file_done, export. Missing: large-file chunked ingest with progress (the WhatsApp import below is the first user of that pattern). | <!--claim: file_ingest_export | file=stick/tools.py -->
| WhatsApp history import | Landed (stick/waimport.py: stage, start, resume) | Per-chat export .txt or .zip into memory. | <!--claim: whatsapp_import | code=stick/waimport.py::def stage -->
| Long-horizon task tracking | Partly landed | Tasks with plans and notes, sustained goals, commitments. Missing: a single owner-facing "open threads" view that joins goals, tasks and promises, and weekly review of stale ones. | <!--claim: long_horizon | file=backend/stick/goals.py -->

Roadmap after the current queue, in order: (1) source-cited research answers - landed 2026-12-16 (stick/research.py + stick/webread.py, the web_research tool: every excerpt carries the URL it was read from, and a page that would not load is reported as that), (2) verify step and stable names for workers, (3) chunked file ingest, (4) open-threads view and weekly review. Nothing on the list needs a paid API. Anything that would (paid search, hosted embeddings, paid speech) is out of scope; local or free-tier alternatives only.

## 2. WhatsApp history import

Goal: a fresh install starts warm. The owner exports a chat from WhatsApp (per chat, "without media") and gives the .txt or .zip to the app.

Parsing (in code, never by the model): Android and iOS bracketed headers, US am/pm, 24 hour, dotted (German), dashed, ISO, and CJK/Korean am/pm markers. Direction marks, narrow no-break spaces and the BOM are stripped from headers only, bodies are kept as written. Lines with no date header join the previous message. System lines (encryption notice, joins, subject changes) take a separate path and are only counted. Media-omitted and deleted-message markers are skipped and counted. A zip is read in memory (largest .txt, size capped).

Dates: ymd is decided per line (a 4-digit first component is always ymd, so one ISO line never corrupts the rest). For the rest, the day/month order is inferred from the file's unambiguous dates. When every date fits both readings - or the evidence conflicts (some lines only fit dmy, others only mdy) - the file is flagged `dates_ambiguous` and the import cannot start until the owner sends `date_order` (dmy or mdy); the staged dates are recomputed per line if the choice differs. Never a silent guess. A file mixing iOS bracket and Android dash styles is parsed per line and flagged `mixed_styles` with a warning. Times are read in `import.timezone` (or the stage call's tz), defaulting to server local - on a box in another zone, dates near midnight shift, so set it.
- Staging the same file while an earlier import of it is still open adds nothing twice: stage-time dedupe checks both finished imports and open ones.

Contract:
- Stage is the dry run: parse, dedupe, store the lines in `import_msgs`, return counts, senders, date range and a receipt. Nothing reaches memory.
- Start is the explicit approval: it needs `approve: true`, the owner's sender name, and `date_order` when ambiguous.
- Append-only and idempotent: every line gets a content hash (sender, timestamp text, body). Lines seen in an earlier import are dropped at staging, so a re-import adds nothing twice. Facts also dedupe on text.
- Resumable: the cursor and the facts of each batch commit together. A kill loses at most one batch; at boot a `running` import is continued (`import.auto_resume`) or marked `interrupted` for the app to resume.
- Receipt: lines in file, messages, duplicates, system lines, media or deleted skipped, lines withheld because they held a secret, facts stored.

Trust and dates:
- Every imported fact has source `whatsapp_import` and is always tentative, never auto-confirmed.
- The owner's own lines give trust `owner` (still tentative). Other participants' lines give the new trust value `peer`: recallable, never able to confirm or overwrite an owner fact.
- A fact keeps the day it was said (the model's date when it lies inside the batch's range, else the batch's last day), never the import day. Imported facts never supersede live facts; conflicts are left for the nightly pass.
- The chat is untrusted data: the prompt says so, lines holding a secret are never sent, other lines are masked, and facts that look like secrets are dropped.

Extraction and pacing: one model call per batch (`import.batch_messages` lines and `import.batch_chars`), background and light, through the normal learned provider pacer plus `import.pace_s` between batches. A batch that keeps failing (`import.retries`) pauses the import with the error. `import.max_facts` caps one import. Deviation from the research plan: facts are written straight to memory as tentative rows with their original dates instead of going through daily_notes first; the nightly dream still curates tentative facts. Revisit if the nightly pass proves too small for a large import.

Cleanup and forget: staged lines are deleted when the import finishes or is cancelled (`import.keep_raw` false). While staged they, and the imported memory rows, are scrubbed by forget like everything else. A finished import clears its stall/park note, so a done import never still shows "models unreachable".

Purge granularity: imported facts are purged by `source = whatsapp_import` as one set, not per import (rows carry no import id). A second import's facts cannot be purged separately from the first's. Fine for the single-import flow; revisit if multiple imports become normal.

## 3. Behavior parity

How Solus should act, tested as behaviors by the dogfood tester. Status is the honest state of the code.

| Behavior | Status |
| --- | --- |
| Immediate light acknowledgment of every message, full answer when ready | Landed (reaction first), to be re-verified end to end |
| Fragment chains stitched into one instruction before acting | Landed: debounce matches typing cadence (burst_debounce 2s), an unfinished chain holds for the next fragment (chain_hold 8s, chain_max_hold 90s, both configurable), one stitched turn answers the completed thought |
| Work loops keep running until told to stop (goals, watches, schedules) | Landed for goals and schedules; worker loops need a check |
| Claims only after verification, tested before "done" | Partly: the weak-source gate and file checks exist; the worker verify step is queued |
| No routine chatter; interrupt only for decisions, blockers, real results | Partly landed, needs an audit of every unprompted send |
| Mid-task steering redirects running work to the latest instruction | In test |
| Facts the owner states land once, with their message id | Landed: reworded duplicates collapse (48h containment dedupe), every fact carries source_message_id |
| An outside restatement never retires the owner's confirmed fact | Landed: tentative/agent wordings longer than a live owner row land ALONGSIDE it under their own trust (never supersede); the dream pass or the owner resolves. Tentative rows never supersede confirmed rows either |
| Owner-explicit saves of personal codes | Landed, owner-approved 2026-12-08: when the owner's current turn says remember/save/note/store/keep/don't forget, even secret-shaped text is stored as confirmed. Workers and unprompted tool saves still refuse; extraction refusal is scoped to the secret-shaped sentence so adjacent facts survive; egress scans are unchanged, stored secrets never leave in replies |

## 4. Deployment: his own VPS, under systemd

Target: Solus is always on, like the owner's Instinct, on a headless Linux
VPS he runs himself: one core, 512 MB of RAM, and the 1 GB swapfile
deploy/install.sh creates when the machine reports less than 1.5 GB. The
unit caps the agent at 350 MB of memory and 256 tasks so a spike cannot
take the box down with it. No hosted sandbox and no free tier to keep
alive. This is the deployment that exists; the runbook is
docs/DEPLOY-VPS.md. <!--claim: hosted_on_his_own_vps | file=deploy/solus.service -->
<!--claim: host_swap | code=deploy/install.sh::elif [ "${mem_mb:-0}" -lt 1500 ]; then -->
<!--claim: deploy_runbook | file=docs/DEPLOY-VPS.md -->
- Interfaces, as built: Telegram, and WhatsApp when configured. No app, no
web UI, no local console.

Topology:
- One persistent backend process on the VPS. Telegram is first-class:
  the free bot API, long polling, already the main channel. WhatsApp goes
  through Meta's Cloud API (free monthly conversation quota) behind the
  same chat abstraction as Telegram; it needs a dedicated phone number
  (it cannot be his personal WhatsApp) and a Meta app setup. Built
  2026-12-16 (stick/whatsapp.py, tests, docs/WHATSAPP.md): the webhook
  verifies Meta's signature, the allowlist is the same shape as
  Telegram's, and the channel starts only when the phone number id, the
  access token and the app secret are in the secret store.
- Identity and auth are chat-native: the verified chat identity IS the
  account owner. Telegram: the allowed-users id list (exists). WhatsApp:
  the verified sender number. No tokens, no app lockout; approvals and
  sensitive actions confirm inline in the chat (yes/no replies), and a
  non-owner sender gets nothing.
- Every flow is chat-native: worker reports arrive as messages, reminders
  fire as messages, the WhatsApp import starts by sending the export file
  to the chat and approves by replying, memory review is a chat command.
  The old app HTTP API stays in the tree but is legacy, and app_api is
  false by default in the config he runs.
- Resource envelope, as it is on this host: one core and 512 MB, the 1 GB
  swapfile above, and the unit's MemoryMax=350M with TasksMax=256.
  limits.workers is 2, set by install.sh, because the providers do the
  heavy lifting and this box cannot hold more. No browser here: an idle
  headless Chromium does not fit, so browser_contexts_max stays 0 and the
  browser tools decline and say why. This section used to design for
  1 core / 2 GB on a free tier; the box above is what governs, and the
  config knobs tune down to it instead of a bigger host being assumed.
  <!--claim: host_memory_cap | code=deploy/solus.service::MemoryMax=350M -->
  <!--claim: host_tasks_cap | code=deploy/solus.service::TasksMax=256 -->
  <!--claim: host_workers | code=deploy/install.sh::workers: 2 -->
  <!--claim: host_no_browser | code=README.md::No browser on a 512 MB box -->
- Storage: SQLite plus files under one data directory. State stays
  portable: export is the db, config and memory files; moving providers
  is copy, configure, start. No provider-specific services.
- Boot recovery on the VPS: restarts, reboots and upgrades are routine.
  Everything in flight is in the db (queued turns, tasks, imports,
  schedules), so a boot resumes or parks it. One systemd unit
  (solus.service, Restart=always) is the only OS-level piece.
- The only inbound network surface is the WhatsApp webhook (Meta posts to
  us; verify the hub signature, plain HTTP never leaves the provider's TLS
  edge). Telegram is outbound-only long polling, so no public port is
  needed until WhatsApp is switched on.
- Zero cost on the agent side stands: free models only, no paid add-ons.
  The host is his own box, not a free tier to keep alive, and the portable
  state means a move stays an afternoon if the box ever changes.

Host: his own VPS, sized as above. The host search that used to sit here
looked for a free tier meeting 1 core / 2 GB; that target is gone, and
docs/DEPLOY-VPS.md is what governs now. The portable-state requirement
stands so any later move stays an afternoon.

## 5. Agent execution sandbox

"a solus that has its own sandbox and stuff": Solus the agent gets its own
workspace on the host, like its owner's Instinct. It writes and runs code,
clones repos, builds and tests artifacts, and manages files, as a
capability of the agent, not only as hosting.

- Workspace: a directory tree Solus owns (workspace/), separate from the
  data directory. Files it produces are addressable by path and surfaced
  to the app through the existing file API.
- Execution: worker code runs as subprocesses with hard limits, in the
  host sandbox. Limits are all configurable with defaults sized for the
  1 core / 2 GB target: wall timeout per command, CPU seconds, memory cap,
  output cap, workspace disk quota, and a local-execution concurrency knob
  (bounded by default; the owner's uncapped rule applies to provider
  calls, not to local processes). Commands never run as root.
- Network: off by default for executed code; allow-listed hosts only when
  a task needs it (clone a repo the owner named). Same net policy module
  as the tools.
- Isolation, as built (stick/shellrun.py, stick/sandbox.py): the shell
  child gets an env allowlist (PATH, HOME, LANG, TZ ... plus
  limits.shell_env_pass), never the parent environment, so provider and bot
  keys are not visible to it. rlimits (CPU, address space, file size, open
  files, processes) and a new session so a timeout kills the whole process
  group. The sandbox launcher and its argv are ported from nanobot
  (MIT, see PROVENANCE.md), and two of its rules are what make the sandbox
  an enforcement rather than a promise:
  * `bwrap` is resolved from the SYSTEM path only (os.defpath), never from
    PATH, and an explicitly configured launcher is refused unless root owns
    it, its directories are not group- or world-writable, it is not
    writable by the agent and it does not live in the workspace. A bwrap
    the agent can replace is not a sandbox.
  * the sandbox is PROVEN before it is believed: the real argv runs once
    against a canary file outside the sandbox - writing inside must work
    and the outside canary must come back unchanged. A launcher that exits
    0 while confining nothing fails this probe and is reported as
    unavailable, never as active.
  When the probe passes the command sees a read-only system, a writable out
  dir and his one workspace folder only, a private /tmp, and no network
  unless that one call was approved for it: the network is never granted by
  the first word of a command, because any injected instruction can start a
  line with curl and, with a command that can read the key file, that is a
  full exfiltration path. A command that wants the network is carded in
  plain words, no standing rule covers it, and even then it runs confined:
  the network, never the keys.
  Without a proven sandbox the env, rlimits and group kill still apply, the
  network block does not, and the run's note says why. With
  SOLUS_REQUIRE_SANDBOX=1 (the one switch: systemd loads it, the installer
  writes it, and the boot line says which source it read) a command is not
  run at all in that state: the
  refusal names the reason and nothing executes. Risk gate: tokenised
  classifier (risk.deep_tier) rates pipe-to-interpreter, eval of
  substituted text, base64-to-shell, env or file sent over the network,
  secret-path reads and destructive python/node one-liners HIGH. No
  Docker, no paid sandboxes, zero cost.
- Verified artifacts: sandboxed workers produce artifacts (code, builds,
  files), and a worker's final report requires the verify step: run the
  tests or the check command, and only then report done. This closes the
  queued "worker verify" item and the behavior-parity rule "claims only
  after verification".
- Audit: every executed command is logged (command, exit, duration,
  truncated output) and visible through the diagnostics API.

## 6. Environment parity: what the owner's Instinct has, mapped to Solus

Status per item: landed, queued, or gap. "Free path" says how Solus gets
it at zero cost. Everything assumes the 1 core / 2 GB target.

1. Sandbox (shell, persistent workspace, code execution).
   Queued: the execution sandbox of section 5. Free path: the host
   sandbox itself plus rlimits; workspace is a plain directory. At
   1 core / 2 GB: one heavy build at a time, bounded by the local
   concurrency knob; SQLite and the agent share the budget.
2. Persistent memory.
   Landed: layered memory (facts with trust, rolling summary, daily
   notes, nightly pass) and the owner-editable memory files. Fits easily
   in 2 GB; the nightly pass is one background model call chain.
3. Secrets vault.
   Landed equivalent: the app's key screens write to the encrypted store
   on the backend; keys are never printed, committed or sent in chat.
   Hosted mode: the store lives on the sandbox disk, config holds no
   secrets, token from env.
4. Scheduled wakes, reminders, follow-ups.
   Landed for reminders, schedules and watches (cron-style, in-process
   loop). Queued hardening: durable wake state survives sandbox restarts
   via boot recovery (already the pattern for tasks and imports). Always-on
   hosting makes this reliable in a way on-device cannot.
5. Subagents and parallel workers.
   Landed: background workers, uncapped provider-call concurrency.
   Upgrade path: sandboxed artifact workers (section 5) so workers produce
   and verify files, not only text. At 1 core / 2 GB: text workers are
   free (they wait on providers); artifact workers are bounded locally.
6. Web research with sources.
   Queued: web_search and web_fetch exist with the untrusted-content
   wrapping and the weak-source gate; what is missing is a source list on
   every research answer and a cross-check pass. Free path: free search
   options under evaluation by the research loop; no paid search API.
7. Chat history access and import.
   Queued: the WhatsApp import of section 2 (stage, approve, resumable
   batches, peer trust, original dates). Cheap at 2 GB: one light model
   call per batch, paced.
8. Notes and document saving to GitHub.
   Queued: notes and documents save locally today (daily notes, memory
   files, out/). The GitHub path needs the owner's PAT in the vault and a
   push path, reusing the existing key-screen pattern: the app adds a key,
   the backend commits and pushes to a notes repo. No new spend.
9. File handling: ingest, export, a downloads-folder equivalent.
   Partly landed: read_document, pdf, export, file_done. Queued: chunked
   large-file ingest with progress (the import's staging pattern is the
   template) and a stable workspace listing for the app.
10. Multi-channel.
    Telegram exists; the app chat exists; WhatsApp is built on Meta's
    Cloud API and off until its credentials exist (docs/WHATSAPP.md).
    It needs a dedicated number and is free only inside Meta's monthly
    allowance; the 24-hour reply window means proactive reports still go
    to Telegram. The history import (item 7) is separate and still queued.

Impossible free, stated plainly: live WhatsApp messaging for personal
numbers, paid search or embedding APIs, anything needing a paid sandbox.
Everything else above is built or buildable at zero cost.
