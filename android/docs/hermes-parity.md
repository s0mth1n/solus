# Hermes Mobile parity inventory

Reference: Hy4ri/hermes-mobile e747365 (Apache-2.0; adapted files carry headers and NOTICE entries).
Owner order (2026-12-07): "take everything from hermes" — full parity, filtered by the standing
Stick rules (no analytics, no update checker, no relay/Feishu, no Termux, one local agent).

Legend: [x] has · [~] partial · [ ] lacks · [—] not applicable to Stick (excluded by rule or architecture)

## Main chat page
- [x] Message list: user right bubble, agent left bubble, markdown answers
- [x] Tool bubbles (collapsed, tap to expand preview)
- [x] Inline approval cards with choices (once/session/always/deny as advertised)
- [x] Auto-scroll on new messages; jump-to-bottom FAB when scrolled up
- [x] In-chat search bar with match navigation + highlights
- [x] Empty state with suggestion chips
- [x] Working indicator + streaming drafts (delta events)
- [x] Connection banner + reconnect; paused banner
- [x] Task progress chip
- [x] Long-press message: Copy; Read aloud (TTS)
- [x] Keep-awake toggle in overflow
- [ ] Context-window meter: UI in (aee1fdb), needs core context tokens in /v1/status
- [ ] Provider usage chip (account/session token+cost above composer) — needs core endpoint
- [ ] Slash-command suggestions in composer (needs core command catalog)
- [ ] Reasoning rows (backend done: `reasoning` events, batched ~300 ms, redacted, front chat only, live-only, never in history)
- [ ] Chat title in header with rename/archive actions (came with feat/sessions; wire title)
- [ ] Pending-send recovery UI (offline queue markers per message)
- [ ] Undo-send / edit-last-message actions
- [ ] Image viewer parity: zoom/pan (current: fit dialog)

## Composer
- [x] One floating card: borderless input + toolbar row
- [x] Action morph: send only with draft / mic when empty / stop while replying
- [x] Flat mic beside send; stop moves to flat slot with a draft
- [x] Hermes placeholder states (not connected / queued / waiting / type)
- [x] Attach chips with preview, remove, send-original, EXIF strip
- [x] "+" tray: Camera (FileProvider + permission), Photos, File
- [x] Model chip opens picker sheet (providers, search, pin/automatic)
- [x] Hardware Enter sends, Shift/Alt+Enter newline; IME send action
- [x] Mic dictation (RecognizerIntent)
- [ ] Voice notes (hold-to-record, slide-cancel, lock, amplitude) — big; needs recorder + backend audio path
- [ ] Reasoning-level menu in the pill (backend done: GET/POST /v1/models reasoning_level)
- [ ] Fast-mode toggle (backend done: POST /v1/models {fast:true|false}, GET /v1/models returns fast)
- [ ] Paste images into the input (contentReceiver)
- [ ] Per-provider model lists, free/paid hints in picker (needs core endpoints)

## Approvals
- [x] Card: kind titles, raw command code block, choices, always-confirm, final-state record
- [x] Notification: once/deny actions, auth-required, private, high-risk opens app
- [x] Outcome note after shade action; direct answer when card not in memory
- [ ] Deny reason dialog (UI ready to add; needs core reason support)
- [ ] Folder/site (sandbox) approval kinds (needs core fields)
- [ ] Pending-approval replay after restart (needs core pending endpoint)
- [ ] Approval expiry event (core times out at 600s silently)

## Sessions / history
- [x] Sessions screen: live first, resume/rename/delete (soft + Undo), 409 busy note
- [x] History screen: search, paging, delete exchange + Undo
- [~] Header chat title with long-press actions (rename/archive) — sessions API exists, not wired
- [ ] Session live-status indicator (typing/needs-approval dot in the list)

## Tasks (subagents)
- [x] Tasks screen: list with live status/progress/current step, report view, cancel/retry (TasksScreen.kt + /v1/subagents client; compile unverified at push time, CI pending)

## Settings / other screens
- [x] Provider page (pin, states)
- [x] Secrets page (write-only, host scopes)
- [x] Behavior page (heartbeat etc.)
- [x] About page
- [x] Services page (phone control, locked ops, browser)
- [x] Telegram pairing page (optional, master-switched)
- [x] Theme presets + accent + appearance
- [x] Usage screen (today, budget, by-day/provider/task)
- [x] App lock (PIN, Keystore)
- [x] /v1/status + /v1/doctor screens (feat/doctor): Doctor settings page - status card, checks with fixes, diagnostics share (compile unverified at push, CI down)
- [x] Cron screen (feat/cron-manage): CronScreen drawer tab - list with next-due/last-run, pause/resume switch, full-tools mark, delete confirm, create with confirm dialog (compile unverified at push, CI down)
- [-] Toolsets screen: feat/toolsets has NO app management API - toolsets are per-task pins via /v1/message args only; nothing to build a screen against. Needs a core /v1/toolsets endpoint if the owner wants this.
- [x] Skills screen (Settings > Skills): catalog with state pills, approve drafts, enable/disable, delete confirm; create/edit/import stay agent-side (compile unverified at push, CI down)
- [x] MCP servers screen (Settings > MCP servers): server states/tools, problems, locked-config approve (compile unverified at push, CI down)
- [ ] Goals screen (sustained goals: /v1/goal exists)
- [ ] Notification reliability extras (persistent "connected" notice, reply actions on message notifications)
- [—] Connection profiles / multi-gateway switcher (Stick has one local agent)
- [—] Billing, achievements, analytics, update checker (owner rules)
- [—] Hosted bots/channels/webhooks/kanban/projects/plugins (gateway-client features, no Stick counterpart)
- [—] Relay, Feishu (owner rules)

## Backend contract needs (consolidated, for core)
1. Approval event: choices[], allow_permanent, smart_denied, kind, path/access/host/label; honor
   choice=session/always and deny reason on POST /v1/approval. (App parses + sends tolerantly today.)
2. Approval pending/resolved state: GET /v1/approval/pending; expiry event on timeout (600s).
3. Context tokens per chat in /v1/status: context {used_tokens, full_tokens} (chip is wired, hidden).
4. Provider usage totals (account + per-session) for the usage chip.
5. Model lists per provider + free/paid hint; set model within a provider; per-chat model default.
6. Reasoning level: levels per model, set per chat; fast mode flag.
7. Command catalog for slash suggestions (names + which are mobile-safe).
8. task_status events in /v1/events for live Tasks screen updates (feat/subagent-api emits them).
9. Vision/audio path: attachments reach the agent as b64; confirm image understanding works and
   define a voice-note upload (audio file attachment) if the chain can transcribe.

## Backend notes (integ/hermes-core)
- `GET /v1/models` -> models (price free|paid, reasoning_levels, context), default, fast, reasoning_level.
  `POST /v1/models {default?, reasoning_level?, fast?}`; 400 on a bad level (allowed levels returned), 404 on an unknown model.
- Scope of the per-chat settings (HC-2): the reasoning level and fast mode apply to the front chat's own streamed
  calls only. Workers, delegates, heartbeat and dream use the provider default and never send reasoning_effort.
  The default model is a global pin (the same pin as `/v1/provider`; the two share one stored setting), so workers,
  heartbeat and dream follow it too, and there is no failover to another provider while a model is pinned (a down
  pinned provider fails the call). Decision: documented as global, not scoped to front calls.
- Fast mode: front calls prefer light-flagged providers and send no reasoning level. A pinned model still wins.
- `reasoning` events: front chat only, redacted, batched, kept in their own 200-row replay ring, never written to history.
- `GET /v1/commands`: `mobile_safe` is enforced; commands not marked safe are refused when sent from the app
  (so `/new` and `/resume` as text are refused). Use `POST /v1/session/new` for a new chat and `POST /v1/resume`
  to resume automatic work.
- `POST /v1/session/new` -> `{ok, archived}`: archives the current chat when it has real content, then starts empty.
- Usage totals are in-memory since boot (not persisted). Item 9 (vision/audio) is not part of this branch.
