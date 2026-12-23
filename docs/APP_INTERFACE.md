# App <-> agent interface (v1, design)

Every behavioural sentence in this file is executed by a test: the seven that read as
specification are in `backend/tests/test_app_interface_claims.py`, named there by the
sentence they hold. A sentence added here without a test is prose, and should say so.

Transport: the agent runs a small HTTP server on 127.0.0.1:8787 (stdlib
asyncio, no new deps). Loopback only. Every request carries
`Authorization: Bearer <token>`; the token lives in the agent data dir and is
entered once in the app settings. Compared in constant time; 5 bad tries
lock the caller out for 60s. Requests with a browser Origin header are
rejected. The app also keeps the Telegram path working: the app is a second
front door to the same agent loop, same chat id, same store.

## Endpoints (JSON, UTF-8)
- POST /v1/message  {"text": str, "attachments": [{"name","mime","b64"}]?}
  -> 202 {"ok": true, "msg_id": <history id of the owner bubble>}. Replies arrive through the event stream, so slow
  tasks do not hold a connection.
- GET /v1/events?since=<seq>  Server-sent events. Each event:
  {"seq": int, "type": "reply"|"react"|"file"|"approval"|"approval_resolved"|
   "progress"|"proactive"|"turn_start"|"turn_end"|"tool_call"|"stop"|
   "paused"|"delta",
   "text": str?, "emoji": str?, "file": {"name","mime","url"}?,
   "approval": {"id","summary","risk","status","choice","reason"}?}
  An "approval" opens a card; "approval_resolved" closes the card with that id
  and a status of approved, denied, timeout or cancelled, whatever answered it
  - the app, Telegram, a one-time link, a timeout or a stopped task. A card is
  open until its own resolved event arrives, and the stream replays from seq 0
  after a reconnect, so a client folds both kinds in order rather than keeping
  the last "approval" it saw.
  Events are stored in a sqlite outbox with a seq, so the app replays
  missed events with `since` after a reconnect (nothing is lost while the app
  is closed). Same rules as Telegram: reaction first, plain text, no internal
  ids in text. When there is nothing to send the stream writes an SSE comment
  `: keepalive` every 15 s (appapi.KEEPALIVE), so a client can treat a
  stream silent for much longer (the app uses 45 s) as dead and reconnect
  with `since` (12-19).
- POST /v1/approval {"id": str, "decision": "yes"|"no"}  answers a gate
  prompt (spec M). The approval id is opaque and never shown in text.
- GET /v1/file/<name>  Bearer-protected download of an agent output file.
- POST /v1/phone  {"id","method","params"} agent -> app direction is not
  HTTP: see below.
- GET /v1/health -> {"ok": true, "version": str, "build": git sha, "paused": bool}
- Telegram (opt-in, off unless telegram.enabled is true): the bot token goes
  in the env STICK_TG_TOKEN (never the main config), optional
  STICK_TG_ALLOWED_USERS csv. An unknown person who messages the bot gets
  a pairing code; the owner approves it. Once an owner exists, strangers
  get one "this bot is private" decline per day instead of a code, and
  button taps from anyone not allowed are answered with a refusal toast:
  GET /v1/telegram -> {"enabled": bool, "pending": [{"user","name","age_min"}], "approved": n}
  POST /v1/telegram/approve {"code": "ABCD2345"} -> same plus "ok": bool, "error"
  POST /v1/telegram/revoke {"user": id}. In chat: /pair CODE.
- POST /v1/stop  cancel everything running -> {"ok": true, "stopped": n};
  also emits a "stop" event.
- POST /v1/pause, POST /v1/resume  emergency stop for NEW automatic work
  (schedules, watches, check-ins). Work in flight, reminders and the
  owner's own messages continue. Emits {"type": "paused", "paused": bool}.
- POST /v1/tool {"name": "browser_open", "args": {...}} runs one browser
  tool with no model, returns {"ok": true, "result": str}. Only browser_*
  names. For checking the tools on a device apart from the agent.
- GET /v1/history?before=<id>&limit=<n>  persistent chat log for the history
  screen. Default limit 50, max 200. Without `before` it returns the newest
  page; pass the previous page's `oldest_id` as `before` to page back.
  -> {"ok": true, "messages": [{"id": int, "role": "user"|"agent",
  "type": "message"|"reply"|"file"|"proactive", "text": str?, "ts": float,
  "file": {"name","mime","url"}?, "attachments": [{"name","mime"}]?}],
  "has_more": bool, "oldest_id": int|null, "last_seq": int}
  Messages inside a page are oldest first. `last_seq` is the newest event
  seq at read time: open /v1/events?since=<last_seq> after loading history
  so nothing is shown twice or missed. Unlike the event outbox (replay
  buffer, pruned), history is kept until /v1/chat/clear. Owner messages from
  Telegram are logged too. Reactions, tool calls and turn events are not.
- GET /v1/history/search?q=<words>&before=<id>&limit=<n>  full-text search
  over the same stored chat log (SQLite FTS5). Every word in q must match
  (AND); q is required, missing or blank -> 400. Hits come back newest
  first; pass the page's `oldest_id` as `before` to page back. Default
  limit 50, max 200.
  -> {"ok": true, "q": str, "messages": [<same message shape as
  /v1/history>], "has_more": bool, "oldest_id": int|null}
  Results are the same stored, id-scrubbed text the history screen shows:
  searching can never reveal anything /v1/history would hide.
- Sustained goals: long-running goals the agent keeps working in bounded
  passes, one per heartbeat tick (and never in quiet hours or while
  paused). Each pass is a normal worker task: its report arrives like any
  task result, and every approval gate still applies.
  POST /v1/goal {"text": str, "steps"?: int, "minutes"?: number} sets a
  goal -> {"ok": true (in "goal"), "goal": {"id", "text", "status",
  "created", "updated", "steps_left", "minutes_left", "task_id",
  "note"}}. Budgets cap the TOTAL work across all passes (defaults
  goal_max_steps / goal_max_minutes from config; per-goal values are
  clamped to them; each pass runs under the goal's REMAINING budget,
    never past the worker caps). 400 on missing/overlong text or bad
  budgets (steps must be a whole number, minutes finite and >= 1). The
  goal carries a "warning" when the heartbeat is off, since passes only
  start on heartbeat ticks. Passes appear as tasks titled "Goal #<id>:
  ..." and an approval left unanswered ends the pass at its time cap.
  GET /v1/goal -> {"ok": true, "goals": [...]}, active first.
  DELETE /v1/goal?id=<n> (or JSON {"id": n}) stops a goal and cancels its
  running pass -> {"ok": true, "goal": {...,"status": "stopped"}};
  unknown id -> 404.
  A goal whose budget runs out becomes "done" and the owner gets one
  wrap-up message with its last progress note.
- POST /v1/chat/clear, or POST or DELETE /v1/clear (same thing)  wipes the stored chat history -> {"ok": true}.
- GET /v1/memory?q=<words>&kind=<kind>&limit=<n>&before=<id>  stored
  memories, pinned first then newest. Each: {"id", "kind", "status",
  "text", "source", "created", "last_used", "pinned"}. source is where
  the fact came from (chat|dream|tool|null for legacy rows); last_used
  is set when recall surfaces the row. q is a word search over the FTS
  index; page back with before=<oldest id>. Default limit 50, max 200.
- POST /v1/memory/edit {"id": int, "text"?: str, "kind"?: str,
  "status"?: "confirmed"|"tentative"}  edits a memory; the search index
  follows. Blank text/kind -> 400, unknown id -> 404.
- POST /v1/memory/pin {"id": int, "pinned": bool}  pins a memory to the
  top of the list and out of the dream pass's reach (it can never drop a
  pinned row).
- DELETE /v1/memory?id=<id>  forgets one memory -> {"ok": true, "id"}.
- GET /v1/memory/notes?days=<n>&q=<text>&limit=<n>  daily session notes,
  newest first, default 30 days. Each: {"id", "day", "text", "created"}.
- POST /v1/memory/notes/edit {"id": int, "text": str}  edits a note.
- DELETE /v1/memory/notes?id=<id>  deletes a note.
- GET /v1/memory/export -> {"ok": true, "markdown": str}: everything
  stored, grouped by kind with provenance, then daily notes by day.
- POST /v1/memory/forget {"topic": str}  "forget everything about X",
  step 1: returns what would go (memories + notes whose text matches
  every word of the topic) plus a single-use token good for 5 minutes.
  Nothing is removed yet. -> {"topic", "token", "expires_in": 300,
  "memories": [...], "notes": [...]}
- POST /v1/memory/forget/confirm {"token": str}  step 2: removes exactly
  the previewed set -> {"ok": true, "removed_memories": n,
  "removed_notes": n}. Unknown, used or expired token -> 404.
  Body may carry "purge_history": true to also blank matching chat
  messages, archived sessions, task briefs/results and task notes up to
  the preview moment; the result then has purged_history/purged_detail,
  otherwise history_kept. The preview lists history_detail per table.
- GET /v1/memory/tombstones -> {"tombstones": [{"id","label","kind":
  "text"|"topic","created"}]}; DELETE /v1/memory/tombstones?id=<id>
  re-allows a forgotten fact. Deleting a memory in the app or forgetting
  a 2+ word topic leaves a tombstone (90 days) so chat extraction, the
  dream pass and the remember tool don't re-add it. The model's own
  forget tool leaves none.
- GET /v1/sessions -> {"ok": true, "sessions": [{"id", "title",
  "created", "last_ts", "message_count", "live"}]}. The live chat (id
  "chat", live: true) is first, then archived sessions newest first.
  /new files the current chat as an archived session before starting
  fresh. Old archives made before sessions existed appear once under the
  id "chat-archive".
- POST /v1/sessions/resume {"id": str}  moves an archived session back
  into the live chat so the agent answers with that context. The live
  chat is archived first when it holds at least one owner message (its
  id comes back in `archived_current`, with an owner's rename kept), and
  the whole move is one transaction. The response carries
  "history_changed": true: /v1/history was rebuilt from the resumed
  session, so clear the history screen and reload. The rebuild shows the
  resumed session's own messages: app-only rows (approval cards, errors,
  usage notices) are not part of a session and are dropped from the
  history screen on resume. 409 while a reply is being written, a
  rate-limited message is queued, a task is running, or an approval is
  waiting for an answer.
  Unknown id -> 404; missing/blank id -> 400. -> {"ok": true, "resumed":
  {"id","title","message_count"}, "archived_current": {...}|null,
  "history_changed": true}
- POST /v1/sessions/snooze {"id": str, "minutes": n | "until": epoch |
  "clear": true}  hides a session from GET /v1/sessions until the wake
  time (404 unknown id, 400 past time or over a year). GET
  /v1/sessions?snoozed=1 lists them too, each with "snoozed_until". A
  new user message in the session, resuming it, or the wake time passing
  clears the snooze.
- POST /v1/sessions/rename {"id": str, "title": str}  sets a session's
  title (blank title -> 400, unknown id -> 404).
- DELETE /v1/sessions?id=<id>  soft-deletes an archived session: its
  messages rest in a trash, undo for 7 days (expired trash is purged at
  startup, by the nightly prune, and on every delete). -> {"ok": true,
  "id", "removed", "restorable_until": epoch, "note": "undo for 7
  days"}. Add &purge=1 to skip the trash and delete permanently ("note":
  "deleted permanently"). The live chat is refused (400, use
  /v1/chat/clear); unknown id -> 404. Separate from /v1/history/<id>,
  which removes single messages.
- POST /v1/sessions/restore {"id": str}  undoes a session delete while
  it rests in the trash -> {"ok": true, "id", "restored": n}. Nothing to
  restore -> 404.
- GET /v1/provider -> {"ok": true, "pinned": str|null,
  "providers": [{"name","model","state","light","pinned","served_last"}]}.
  state is "ready"|"cooldown"|"no_key"|"disabled".
- MCP servers: GET /v1/mcp -> {"ok": true, "servers": [{"name","transport",
  "enabled","state","error","target","tools","risky_default","safe_tools"}],
  "problems": [str]}. state is "ready"|"error"|"disabled"|"starting";
  tools are the names the worker sees (mcp__<server>__<tool>); target is the
  command's file name or the URL without credentials, query or fragment.
  Servers come from data/mcp.json (or services.mcp_config), stdio or HTTP:
  {"servers": {"name": {"transport": "stdio", "command": "...", "args": [],
  "env": {"K": "${ENVVAR}"}} | {"transport": "http", "url": "...",
  "headers": {"Authorization": "Bearer ${ENVVAR}"}}, plus optional
  "enabled", "timeout" (2-120 s), "allow", "deny", "safe_tools"}}.
  ${NAME} reads the process environment, so the file holds no secrets.
  stdio servers get only PATH/HOME/LANG/TMPDIR plus the configured env.
  Every MCP tool needs the owner's approval (same card and "Always" rule
  as risky shell, key mcp:<server>:<tool>) unless listed in safe_tools.
  Results are wrapped as untrusted text and truncated to 6000 chars; call
  arguments are never written to the audit log or trace; credentials never
  appear in /v1/mcp, errors or logs. Discovery runs in the background at
  boot; a failing server is shown as "error" and never stops the agent.
- POST /v1/provider {"name": str|null}  pins the provider chain to one
  provider (every call goes to it, failover off) or, with null, back to the
  normal failover order -> {"ok": true, "pinned": str|null, "providers": [...]}.
  Unknown name -> 404. The pin is by provider NAME and persists across
  restarts; renaming an entry in the config does not move the pin (the
  stale name is dropped at boot, so a rename means re-pinning), and if
  the old entry still exists the pin keeps serving it.
- More event types: "turn_start" and "turn_end" bracket every owner message
  turn (show a typing state between them); "tool_call" {"name": str,
  "ok": bool, "args": str, "result": str} is one line per tool the agent
  used; args/result are short summaries (200/300 chars) with secrets
  redacted and typed text (phone_text, browser_type, browser_fill) replaced
  by "(typed text hidden)"; "stop"; "paused".
  tool_call extras (all optional, older apps ignore them):
  "call_id": str, shared by a started event and its completed event. The
  started event is {"type":"tool_call","name","ok":null,"call_id","args"}
  sent before the tool runs; the completed event has ok true/false and the
  same call_id. For the shell tool: "args" is the full command line (up to
  1000 chars, redacted), "result" up to 2000 chars redacted, "exit_code":
  int (0 on success when no exit line). Other tools keep 200/300 chars.
  "truncated": bool is true when result was cut. Loading a skill is emitted
  as name "skill_load" with "title" (the skill name) and no result.
  turn_start and turn_end carry "ts_ms" (epoch ms); turn_end also carries
  "turn_ms" (duration of the turn) for "Worked for Ns".
- Streaming drafts: between turn_start and turn_end the agent emits
  "delta" events {"text": str}, one per provider chunk, for the front
  chat reply. Render them appended as a draft bubble; the final "reply"
  event carries the authoritative text and replaces the draft. Deltas
  can pause while tools run and resume after; they are drafts, never
  final. Deltas replay through the outbox like any other event, so a
  reconnect with ?since= re-renders an in-flight reply. Every event
  carries its outbox `seq` as the SSE `id:` line, so a browser
  EventSource reconnect sends Last-Event-ID and the stream resumes
  after it: each delta is delivered exactly once.
- Interrupting a stream: POST /v1/stop cancels the in-flight front turn
  mid-draft. No further "delta" events arrive after the "stop" event;
  the partial draft is kept in chat history (suffixed "[stopped]") so
  the next turn knows what was already said, a "stop" event with
  {"partial": true} marks the cut, and "turn_end" closes the turn as
  usual. Render the partial draft as the final (interrupted) text.
- Skill curator: after a finished multi-step task (4+ successful tool
  calls over 2+ tools) the agent drafts a reusable skill into
  data/skills/drafts. Drafts hold only tool names and short hints (search
  query, host), never typed text; anything that looks like a secret stops
  the draft. Max 20 drafts. The owner reviews them:
  GET /v1/skills -> {"ok": true, "skills": [{"name","state","source",
  "description","broken","uses","last_used"}]}. state is "draft"|
  "approved"|"bundled" (bundled is read-only). source is "curator" (drafted
  by the agent), "worker" (skill_save or skill_manage in a task), "owner"
  (created in the app) or "bundled". uses counts skill_read calls and
  context offers to workers; last_used is a unix time or null. Drafts
  always show 0 / null.
  GET /v1/skills/<name> -> {"ok": true, "skill": the same fields plus
  "body"}; 404 if unknown.
  POST /v1/skills {"name","description","body"} creates an approved
  learned skill (source "owner"); name is lowercase letters, digits and
  hyphens (max 64), description 1-1024 chars, body up to 6000 chars, max 40
  learned skills. -> {"ok": true, "name", "state"}; 409 name taken, 400
  invalid or secret-looking text.
  PUT /v1/skills/<name> {"description"?, "body"?} replaces those fields on
  a draft or learned skill (404 unknown or bundled, 400 nothing to change
  or secret-looking).
  PATCH /v1/skills/<name> {"find","replace"} swaps one exact, unique piece
  of the body (409 when find is missing or matches more than once).
  POST /v1/skills/<name>/edit {"description"?, "body"?} edits through the
  same size, secret and injection checks as import. A draft is edited in
  place; an approved skill is never changed in place: the edit becomes a
  draft marked as an update that replaces it only when approved.
  POST /v1/skills/<name>/update re-runs the same import pipeline against
  the skill's recorded origin (an imported skill only; 404 otherwise). A
  changed file lands as a DRAFT marked as an update; the approved skill is
  replaced only when the owner approves that draft, never automatically.
  -> {"ok", "name", "state", "changed", "origin"}; an unchanged file gives
  "changed": false and no draft. A file that renamed itself is refused (409).
  Valid import sources: a raw SKILL.md URL (raw.githubusercontent.com and
  similar) or a raw file from a skills repo such as zeroclaw-skills. Foreign
  frontmatter is tolerated: tags as inline [a, b] or a block list become
  clean lowercase-hyphen tags.
  POST /v1/skills/import {"url": str, "name"?: str} fetches a SKILL.md
  (name and description frontmatter) and saves it as a DRAFT with source
  "import" and "origin" host/path; the owner approves it like any draft.
  https on port 443 only, no userinfo, no localhost/.local/.internal names,
  every resolved address must be public (the connection goes to the checked
  address; redirects, max 3, are followed by hand and re-checked at each
  hop), 20 KB cap, text files only, body max 6000 chars, and the secret
  checks plus a prompt-injection check (ignore-instructions, reveal-secrets,
  dangerous commands, hidden markup, invisible characters, encoded blobs).
  The injection check also runs on create/edit/patch and again on approve.
  -> {"ok": true, "name", "state": "draft", "origin"}; 400 refused, 409
  name taken or too many drafts, 502 the host failed.
  POST /v1/skills/<name>/enable and /disable -> {"ok": true, "name",
  "enabled"}. A disabled approved or bundled skill leaves the worker
  catalog, skill_read and context offers; nothing is deleted. Drafts can't
  be toggled (400). Items in GET /v1/skills now carry "enabled" (null for
  drafts) and "origin".
  Every write runs the secret check (api keys, passwords, PINs, card and
  long id numbers); the same rules apply to the worker tool skill_manage
  (action create|edit|patch).
  POST /v1/skills/<name>/approve moves a draft into data/skills/learned
  -> {"ok": true, "name", "state": "approved"}; 404 not a draft, 409 name
  already used, 400 broken or secret-looking.
  DELETE /v1/skills/<name> removes a draft or an approved skill
  -> {"ok": true}; 404 if unknown.
  Approved skills whose name or description shares 2+ words with a task are
  added to that worker's prompt as untrusted hints (max 2).
- Secrets (write-only): POST /v1/secret {"name": str, "value": str,
  "hosts": [str]} stores a secret the model never sees; the agent fills it
  where the model wrote {{secret:NAME}}, only on those hosts (subdomains
  included). GET /v1/secret returns [{"name","hosts"}] only, never a value.
  DELETE /v1/secret?name=NAME removes one. Names are 1-40 chars of
  letters, digits, _ . -; at least one host is required. New secret values
  must be at least eight characters. Legacy values shorter than eight
  characters are not covered by the registered-value masking filter if they
  appear in Telegram or WhatsApp output. The app uses a different output
  path, so this statement does not cover app output. Existing entries are
  not migrated or deleted. At rest the file is
  a Fernet envelope ({"v":2,"alg":"fernet","data":...}) opened by
  data/secrets.key (0600, generated on first use). A copy of the encrypted
  credential file alone does not include its key. A backup, snapshot, or
  copy of the entire data directory can include both the file and the key
  and must be protected as sensitive. A legacy plaintext
  secrets.json is encrypted and replaced the first time it is read. Keep
  secrets.key with the data dir and out of backups you would not want to
  hand out: without it the store cannot be read.
- Secret links (one-time, no bearer token): the agent's `request_secret`
  tool asks for a secret by NAME; the owner gets
  <public_base_url>/s/<token>, types the value there, and it goes straight
  into the store above. The page works once, expires (consent_ttl_minutes,
  default 15) and never echoes the value; the model only ever sees the
  name. An existing name, or a link already open for it, is refused.
- Show-once links (one-time, no bearer token): the agent's
  `generate_password` tool makes a password, saves it in the store under
  NAME (a change replaces the old value), and sends the owner
  <public_base_url>/r/<token>. GET shows only the item's name and a "Show
  the password" button, so a chat app's link preview does not spend it;
  POST shows the value once. A second open, the TTL, or a later change to
  the same item leaves the link showing nothing. The tool result and the
  chat carry only the name; the value is never in consent.db.
- Approval links (one-time, no bearer token): every approval card also
  opens a gate in data/consent.db when public_base_url is set, and the card
  text carries <public_base_url>/c/<token>. GET renders the exact action
  and Approve/Deny; POST answers it once. The answer is bound to the
  card's action digest, the first answer from any channel (button,
  /approve, app, link) wins, the agent that asked cannot clear its own
  gate, and an unanswered gate expires rather than becoming a yes.
  Cross-site form posts are refused. data/consent.db holds only sha256 of
  each token, the action digest, who answered (source + identity) and the
  append-only ledger: requested / approved / denied / timed_out / used /
  refused.
- Vault use on another site (same /c/ page, issue 100): a fill of a saved
  item on an origin it is not saved for types nothing and opens one
  approve gate naming the item and that origin; the owner is sent its
  /c/ link. GET renders Allow once (decision=approve, choice=once),
  Always allow (decision=approve, choice=always) and Deny. Allow once lets
  the next fill of that item on that origin through, once. Always allow
  stores the origin on the item as allowed_by_tap (listed by GET
  /v1/secret and browser_vault list) until browser_vault action=revoke
  removes it. Every answer and every use is a ledger row with item=,
  origin= and choice= (granted and revoked rows too). No public_base_url
  means no gate and a refusal that says so.

## Phone control (agent -> app)
The app already serves a loopback JSON-line socket on 127.0.0.1:7788
(ping, tree, tap, swipe, text, global, screenshot, launch, stop, awake).
The agent calls it directly with its own token, as a tool family `phone_*`.
Risky taps (send, pay, order, delete) go through the same approval event
and are blocked until the app answers.

## Browser backend (agent -> app WebView)
The app hosts the browser as a headless WebView (the device has no
Chromium for the app's user) behind a loopback bridge on 127.0.0.1:7789.
Same wire shape and token as the phone socket: one JSON line per request
{"token","id","method","params"}, reply {"id","ok":true,"result":{...}} or
{"id","ok":false,"error":str}. The token is the arc_token file.

  open {url, timeout_ms?}   -> {final_url, title, text, timed_out}
  click {selector}|{text}   -> {clicked}
  type {selector, text}     -> {typed}
  screenshot {}             -> {png_base64, width, height}
  eval {js}                 -> {value}
  wait {ms}                 -> {waited}

Click, type and wait do not return page state, so the agent re-reads the
page with eval (url, title, visible text) after them, and collects links
with eval. The agent refuses non-public URLs before open and re-checks
final_url after every step. Config: services.browser true and
services.browser_bridge "127.0.0.1:7789" (then the app bridge is used);
services.browser_backend "auto", "app" or "cdp" overrides.

## Proactive messages
Heartbeat and schedule results are events of type "proactive". The app
shows them as notifications through a foreground service; the agent never
needs the app to be open.

## Open for the app author
Notification channel names, attachment size cap (agent side: 50MB), and
whether the app wants a /v1/history?before=<seq> page endpoint. Ask and I
add it.

## Approval modes and risk tiers

Config key `approval_mode`: smart (default), manual, off. Shell commands are
tiered: low (reads), medium (local, reversible), high (force push, installs,
rm -r outside scratch, pipe to shell), block (wipe home or root, raw disk
writes). Smart asks only for high, manual asks for medium and high, off asks
for nothing, and block is refused in every mode without a prompt. Clearing
paths under the data dir or /tmp counts as medium. Approval events keep the
same shape; "risk" is "high".

## History delete, usage, reasoning

- DELETE /v1/history/{id} removes one message and returns
  {"ok": true, "removed": [message]}; 404 if it is gone. The search index
  is cleaned with it.
- DELETE /v1/history?day=YYYY-MM-DD removes every message of that local day
  (agent timezone) and returns the removed list.
- Undo: POST /v1/history/restore {"messages": [the removed list]} puts the
  rows back with their old ids; ids that exist again are skipped.
  Returns {"ok": true, "restored": n}. The agent keeps no undo state, so
  the app decides how long to offer it (suggested 10 s).
- A reply event and its history row may carry "usage": {"used", "prompt",
  "completion", "provider", "limit"?} (limit only when the provider's
  context window is configured) and "reasoning": the provider's thinking
  text, when it returns one (capped at 8000 chars). Both are optional.
- GET /v1/health gains "usage" (the latest model call's usage) once any
  reply has happened.


### MCP hardening
- `mcp.json` is never trusted on its own: until the owner approves it, `GET /v1/mcp` shows `locked: true` with `pending` (name, transport, command, args, url, env and header names, allow_local) and nothing starts. `POST /v1/mcp/approve {"config_hash": <config_hash from GET /v1/mcp>}` pins that exact file (409 if it changed since). A later edit locks it again. Existing installs approve once.
- write_file refuses config/secret/db files; a shell command naming one (or a glob that could match one) always asks. Best effort, not a guarantee.
- MCP approval cards list every argument; calls whose arguments do not fit are refused. No "Always" for MCP: the call path passes no action key, so nothing can be
remembered for it, and only `safe_tools` skip the prompt. safe_tools must be read-only and must not return third-party content.
- http servers on loopback or private addresses need `"allow_local": true` in their entry; link-local (cloud metadata), multicast and reserved addresses are never allowed. The file is read once, so the approved hash and the started servers come from the same bytes.
- Tool schemas are rebuilt from an allowlist, descriptions cut to 120 chars, max 40 tools; results and errors are wrapped as untrusted; replies capped at 2 MB.

### Usage and budget
- `GET /v1/usage?days=7` (1-90): `{today, budget, paused, by_day, by_provider, by_task (top 20, with title)}`; each row has calls, prompt, completion, tokens, cost (USD).
- Cost uses `price_in` / `price_out` (USD per 1M tokens) on each provider in config; unpriced providers cost 0.
- `GET/POST /v1/usage/budget` `{usd, tokens}`: daily cap, 0 = none. At the cap, work the owner did not start (background jobs, scheduled/heartbeat tasks; a task counts as the owner's when it came from one of their messages) gets "daily budget reached" and is paused; the owner's chat and tasks keep running. The cap resets with the local date.
- Usage notes: `/v1/usage` also returns `unpriced_calls`, `estimated_calls` (provider sent no usage; tokens estimated from text length) and `warnings` (a USD cap cannot see unpriced providers; use a token cap). The day follows config `timezone`. Rows older than 90 days are deleted. The cap is checked before each call, so calls already in flight can overshoot it by a few. The owner gets one notice at 80% and one at the cap, each once a day. A paused task ends as cancelled with "paused: daily budget reached"; a paused schedule shows last_status "paused".

### Status, doctor, diagnostics
All GET, read-only, bearer token like the rest.
- `/v1/status`: version, build, python, uptime_s, paused, providers (state per provider), queue (running_workers, waiting_for_slot, tasks_running, worker_slots, pending_approvals), storage (db_bytes, log_bytes, disk_free_bytes), heartbeat_minutes, last_errors (newest 10, redacted).
- `/v1/doctor`: `{ok, summary, checks[{id, level ok|warn|fail, message, fix}]}`. Checks: the data folder missing or one of its subfolders (`data_dir`, `dir:out`, `dir:backups`), the data-dir lock held/free/stale (`lock`), usable providers and missing key env vars, all providers cooling off, heartbeat off, no front door, app API not on loopback, Telegram token, accessibility service reachable (phone on), unapproved or changed mcp.json, token files readable by others, low disk, big database, paused, and config values the loader replaced with a default or that cannot work (`config:approval_mode`, `config:services.app_port`, `config:gateway.port`, `config:timezone`).
- `python -m stick doctor [config] [--fix] [--json]` prints the same checks without starting the agent (the database is opened read-only). `--fix` repairs only the checks whose fix cannot lose data: a missing data folder or subfolder, a mode loosened on the data folder or a secrets file, a stale `stick.pid` left by a dead process, and an invalid `approval_mode` / port written back to its default (one scalar edited in place; comments and every other line survive). It prints each change and re-checks. A config that does not load, a database and a backup stay report-only. Exit 0 when nothing fails.
- `/v1/diagnostics`: status + doctor + masked config + last 50 errors, for a bug report. Key values, tokens and message text are never included.
### Eval harness
`scripts/eval.sh` (or `python3 -m evals`) runs end-to-end scenarios against a scripted fake model and a fake phone, through the real app, tools, store and HTTP app API. Options: `--only NAME`, `--json FILE`, `--timeout S`. Prints PASS/FAIL/SKIP per scenario and exits 1 on any FAIL. Scenarios: chat round trip, own-number text with approval card (yes and no), schedule with approval (yes and no), skill import as draft (plus injection and http refused, then approve), history delete and undo (one message and a whole day), budget pause. A scenario needing a module the build lacks is SKIP with the reason. Add one by writing an `async def` in `evals/scenarios.py` with `@scenario`.

`scripts/behaviour.sh` (or `python3 -m evals.behaviour`, from `backend/`) is the
behaviour suite: real conversations through the front door - an owner message,
a scripted model, the real front loop, toolset gate, guards and send - and one
PASS/FAIL line per behaviour, on what he was actually told. It is the suite to
run before shipping a change, because it answers "did I break something he
would notice", and it runs in about ten seconds with no browser and no
sandbox. A failure is judged against `evals/behaviour_baseline.json`: a
behaviour that fails and is listed there is reported `PRE-EXISTING` with the
reason and never counted as a regression, a behaviour that fails and is not
listed is `FAIL` under a `NEW FAILURES` heading with exit 1, and a listed
behaviour that starts passing is reported `FIXED` so the list cannot rot. Add
a behaviour by writing an `async def b_...()` in `evals/behaviours.py` whose
docstring is the one line the report prints; add a baseline entry only for a
failure that is already on the tree you started from, with the reason.
`--only NAME`, `--list`, `--json FILE`, `--timeout S`, `--verbose` (the app's
trace lines).

`scripts/docs-check.sh` (or `python3 scripts/docs_truth.py`, from `backend/`)
checks the docs against the tree. A claim in README.md, COMPARISON.md,
DESIGN.md or PROGRESS.md that names a behaviour carries an HTML-comment marker
on its line tying it to the thing that makes it true:
`<!--claim: name | code=stick/agent.py::_worker_run -->`,
`test=tests/test_core.py::test_x`, `file=deploy/install.sh`,
`config=browser_enabled=False`, or `unverified=<why nothing can check it>`.
It fails, naming the doc and line, when a marked claim has lost its backing,
when the behaviour a test marker names is gone, when a marker cannot be
parsed, and when a COMPARISON.md row says a feature is built while its config
key defaults to off and the row does not say so. Unbacked claims print as
UNVERIFIED and are counted, never passed. Add a marker when you write a
claim, and fix the claim rather than marking it verified when it does not
hold. No network, under a second.

## Telegram onboarding

All calls need the app token. A pairing lives ten minutes.

- POST /v1/telegram/onboarding/start -> {pairing_id, qr_payload, deep_link, expires_at}. The link opens BotFather so the owner can make a bot.
- POST /v1/telegram/onboarding/{id}/token {"bot_token": "..."} -> {state:"confirmed"}. Write-only. 400 if it is not shaped like a token, 409 if expired.
- GET /v1/telegram/onboarding/{id} -> {state: waiting|confirmed|expired, detail?}. The bot token is never returned. 404 when unknown.
- POST /v1/telegram/onboarding/{id}/apply {"allowed_user_ids": ["123"]} -> {ok, allowed, restart:true}. Stores the bot (data/telegram.json, mode 0600) and enables Telegram on the next gateway start. 409 until a token was submitted.
- DELETE /v1/telegram/onboarding/{id} -> {ok:true}.

## Messaging settings

Six platforms: telegram, whatsapp, discord, slack, signal, email. Secret fields are write-only: they come back as set true/false, never the value.

- GET /v1/messaging -> {ok, platforms:[{id, name, enabled, configured, status, runs_here, missing, fields:[{key, label, required, secret, set, value?}]}]}. `value` is only there for non-secret fields (ids, hosts). status is off, needs setup, saved, restart to connect or connected. Only Telegram runs a gateway here (runs_here true); the others are saved and show "saved", not "connected".
- GET /v1/messaging/{id}: one platform.
- POST /v1/messaging/{id} {enabled?: bool, fields?: {key: text or list}, clear?: [key]} -> the platform view. A blank field keeps what is saved. Enabling needs every required field (400 "still needed: ..."). Ids fields are numeric.
- Stored in data/messaging.json, mode 0600.

## Provider API keys

- GET /v1/provider-env -> {ok, keys:[{env, label, group, set, hint, source}]}. hint is bullets for 8 characters or fewer, else first4...last4. source is app, environment or empty.
- POST /v1/provider-env {env, value} -> {ok, env, set, hint}. 404 for a name not in the list, 400 for text that is not shaped like a key.
- DELETE /v1/provider-env?env=NAME.
- Keys are stored in data/provider_env.json (mode 0600), put in the environment at once and at each start, and scrubbed by exact value from tool output and logs.

## Side chats (/v1/side)

Separate threads next to the main chat. Each has its own messages and its
own rolling summary; long-term memory and recall are shared. Nothing said
in a side chat enters the main chat's context, summary, history search or
/v1/history, and /v1/clear, /v1/chat/clear and /new touch only the main
chat. The main chat stays the default: POST /v1/message and /v1/events are
unchanged and never carry a thread id. Side chats are conversation only
(no tools); the agent says to use the main chat for actions. Thread ids
are opaque strings. These routes are separate from /v1/sessions, which
still lists archived /new sessions.

- GET /v1/side?limit=<1..200, default 50>&before=<cursor>&q=<text> ->
  {"ok": true, "threads": [{"id", "title", "title_source":
  "derived"|"llm"|"user", "created", "updated", "message_count"}],
  "next_before": cursor|null, "total": n} newest activity first. `q` is a
  case-insensitive title search; total counts the matches. Page on by
  passing next_before as `before` until it is null (stable under inserts:
  no repeats, no gaps for threads that did not change).
- POST /v1/side {"title"?: str} -> {"ok": true, "id", "title", "created"}.
  No title: "New chat" until the first message, then the title is the
  message's first line (derived: @file refs and attached-context footers
  removed, max 48 chars). A short time later one small free-model call
  upgrades it (llm: 3 to 7 words, owner's language, answer-shaped output
  over 12 words is rejected). Rename sets "user". A title is only ever
  replaced by a higher source (derived < llm < user), so poll GET /v1/side
  to see the upgrade.
- GET /v1/side/messages?id=<id>&limit=<1..500, default 100> ->
  {"ok": true, "id", "messages": [{"role": "user"|"assistant", "text",
  "ts"}]} oldest first.
- POST /v1/side/message {"id", "text"} -> {"ok": true, "id", "reply",
  "ts"}. The reply comes in this response (no SSE); the call takes as long
  as the model. 404 unknown id, 400 empty text, 503 model unavailable (the
  message is then not stored).
- POST /v1/side/rename {"id", "title"} -> {"ok": true, "id", "title"}.
- DELETE /v1/side?id=<id> -> {"ok": true, "id"}. Hard delete of the thread,
  its messages and its summary.

## Model settings pages (Main model, Fallback models, Subagents)

All values persist across restarts (kv `model_config`) and apply at once.
"Provider" below means a model entry of config.yaml (its `name`); the app
cannot add new entries or keys here (keys go through the key screens).

Main model
- GET /v1/models, POST /v1/models {"default": name|null, "reasoning_level":
  str|null, "fast": bool, "context_window": int}: unchanged, plus
  context_window (1000..2000000 tokens, 0 = detected from config) which
  sets the override for the current default model. Reasoning levels are
  those the model lists (`reasoning_levels`); a level the model lacks is 400.
- GET /v1/provider -> as before, and each provider gains "models": the model
  ids of the config entries on the same host. POST /v1/provider {"name",
  "model"?}: pins the entry; "model" also changes the model id that entry
  calls (validated string, no spaces; null name = failover again).
- GET /v1/model-config -> {"ok", "main": {"default","fast","reasoning_level",
  "reasoning_levels","context_window"}, "context_overrides": {name: tokens},
  "fallback": [names], "subagents": {...}, "models": [...]}. POST takes any
  of: default, reasoning_level, fast, context_window, context {name: tokens|0},
  models {name: model id|null}, fallback [names]|null, subagents {...}.
  Bad input is 400 with "error" and nothing changes.

Fallback models
- GET /v1/fallbacks -> {"ok", "fallbacks": [{"provider","model"}] in the order
  tried, "available": [{"provider","model"}] not in the list}.
- POST /v1/fallbacks {"fallbacks": [{"provider", "model"?}]} replaces the
  ordered list; {"add": {"provider", "model"?}} appends (409 if present);
  {"remove": "provider"} (404 if absent). Returns the new list. Models in
  the list are tried in that order; models not in it are never called.
  The pinned default model always stays callable. A reset: POST /v1/model-config
  {"fallback": null} goes back to config.yaml.

Subagents
- GET/POST /v1/settings/subagents {"max_workers": 1..10, "worker_max_steps":
  1..1000, "timeout": seconds 0..86400 (0 = no limit), "reasoning": level
  name|null, "model": provider name|null (null = inherit from main)} ->
  same keys. Values null go back to config.yaml. max_workers applies to
  tasks started afterwards; the others to the next sub-agent run. A model
  here is tried first by sub-agents, the rest of the chain stays as fallback.
  Reasoning is sent only to models that list that level.
- Other routes also exposed: GET/POST /v1/model-config (same data as above).

### Providers from the API keys page, and their model lists

- Every key saved on the API keys screen (/v1/provider-env) whose env var
  no config.yaml entry already uses becomes a provider entry in
  GET /v1/provider, named "key-<slug>": key-openrouter, key-nvidia,
  key-anthropic, key-openai, key-gemini, key-google, key-xai, key-mistral,
  key-deepseek, key-groq, key-together, key-fireworks, key-cerebras,
  key-huggingface, key-zai, key-moonshot, key-minimax, key-perplexity.
  The entry appears on the next GET /v1/provider after the key is saved
  and goes away when the key is deleted (a pinned one is unpinned).
- Each provider row now also has "label" (OpenRouter, NVIDIA NIM, ...),
  "base_url", "key_env" and "catalog": true for these entries. Config
  entries that already use a key keep their names; group them with the
  key page by "key_env".
- A key-* entry starts with "model": "" and is never part of the failover
  chain (so a paid model is never used by accident). It is called only
  while pinned, or when the owner adds it to /v1/fallbacks.
  POST /v1/provider {"name": "key-openrouter", "model": "<id>"} sets the
  model and pins it. Pinning one with no model is 400.
- GET /v1/provider/models?name=<provider name> -> {"ok": true, "models":
  [ids, sorted], "cached": bool}. Fetched from the provider's own
  <base_url>/models with the saved key, cached five minutes. Works for any
  provider entry, config or key-*. Errors: 404 unknown name, 400 no key
  saved, 502 {"error"} with a plain reason (key rejected, no model list,
  unreachable). The key never appears in an error.

## Event timestamps

Every event from GET /v1/events (stream and ?since replay) carries "ts":
seconds since the epoch as a float, the moment it was queued.

## Reasoning events

- Live thinking: SSE event {"type": "reasoning", "text": "..."} (this is the
  delta event; there is no separate reasoning_delta). Chunks are batched
  about 300 ms and redacted, not stored in history. Only models that stream
  thinking (reasoning_content) produce them. Start the "Thinking" UI on the
  first one, stop at the first "delta" or the "reply".
- The "reply" event (and its /v1/history row) carries "reasoning": the full
  thinking text, capped at 8000 chars, and "reasoning_ms": how long the
  model thought, in milliseconds (first thinking chunk to first answer
  text; streamed calls only, omitted when unknown). Show "Thought for N s".
  Both are absent for models that do not think.
- Side chats do not stream and carry no reasoning.

Side-chat title retries: the model title upgrade runs on each of the first
three user turns while the title is still "derived". A bare greeting gets
the placeholder "Friendly greeting" (still derived), so the first real
topic replaces it. A title that repeats the prompt's own examples is rejected.

### Many side chats

- Limit: 500 threads. POST /v1/side first removes empty threads older than
  a day; if it is still full the answer is 409 "500 chats is the limit;
  delete some first". Nothing is ever deleted without the app asking,
  apart from those empty threads. Messages follow the 365-day retention;
  a thread whose messages all expired stays until deleted or cleaned.
- POST /v1/side/delete {"ids": [1..200 ids]} -> {"ok": true, "deleted":
  [ids], "missing": [ids]}. Repeated ids count once; 400 for an empty or
  oversized list.
- POST /v1/side/cleanup {"min_age"?: seconds, default 600} -> {"ok": true,
  "deleted": [ids]}: removes threads with no messages that are older than
  min_age (so the one the owner just opened stays). Suggested: call it
  when the chat list screen opens.

### Provider labels

GET /v1/provider rows, GET /v1/models models, and GET /v1/fallbacks entries
(fallbacks and available) carry "label": the brand of the entry's key plus
its own suffix, e.g. nim-main -> "NVIDIA NIM · main", zai-45-flash ->
"Z.AI · 45 flash". A key-* entry or a name without a suffix is the brand
alone ("OpenRouter"); an unknown key falls back to the entry name. Display
only: always send "name" / "provider" back to the API.

### Subagent provider and model id

GET /v1/settings/subagents and POST or PUT (same body) now read and write:
{"max_workers", "worker_max_steps", "timeout", "reasoning", "provider",
"model_id"} and "model" (kept for old clients, always equal to "provider").
- provider: a provider entry name from GET /v1/provider (config entry or
  key-*), or null / "inherit" = use the main chat's chain. The app builds the
  Hermes brand dropdown from the "label" and "key_env" of those rows.
- model_id: the model id to call on that entry, "" = the entry's own model.
  The picker's list comes from GET /v1/provider/models?name=<provider>.
  Needs a provider (400 otherwise); choosing inherit clears it. No spaces,
  max 200 chars.
- The sub-agent runner calls that entry with that model id first, even when
  the main chat is pinned to another entry; the rest of the chain stays as
  fallback with each entry's own model. The main chat's model is untouched.
- A key-* provider (callable only on request) works here too.

### Fallbacks: model id per item

GET /v1/fallbacks -> {"fallbacks": [{"provider", "model_id", "model",
"label"}], "available": [{"provider", "model_id": "", "model", "label"}]}.
model_id "" = the entry's own model; "model" is what will be called.
"available" lists every entry (brands); the same entry may be added again
with another model_id.
POST /v1/fallbacks: {"fallbacks": [{"provider", "model_id"?}]} replaces the
list (plain names and the old "model" key still work, read as model_id);
{"add": {"provider", "model_id"?}} (409 if that exact pair is in);
{"remove": {"provider", "model_id"?}} or {"remove": "name"} (first match).
Nothing here changes an entry's own model any more (that is
POST /v1/provider "model"). /v1/model-config also returns "fallback_items".

### Auxiliary models (per background job)

GET /v1/settings -> {"ok", "settings": [{"key", "what", "kind", "value",
"takes"}]}: every setting he can change, read from where it lives. "kind" is
"limit" or "preference" (VISION rule 49), "value" is the value in force in
plain words ("23:00 to 07:00", "no cap"), "takes" what it accepts. Read only:
POST answers 405, and a change goes through his words or the setting's own
page, where the card and the undo are.

GET /v1/settings/auxiliary -> {"ok", "tasks": [{"task", "label", "provider",
"model_id"}]}. Tasks (all really used): title, compression (rolling and side
summaries), memory (remember, session notes, dreaming), heartbeat, watch
(page conditions), steering (steer judge, retitle). provider null = inherit
(the light-model chain), model_id "" = that entry's own model.
POST or PUT {"task", "provider", "model_id"?} sets one; {"tasks": {task:
{provider, model_id}}} sets several; provider null or "inherit" clears.
400 for an unknown task or provider. The job tries that entry with that
model id first; the rest of the chain follows. No vision task (nothing
calls a vision model on its own) and no Mixture of Agents (not in the
runner): the app should skip those pages. /v1/model-config also returns "aux".

### Long context

Nothing to wire. The trim that keeps a request inside the model window is
now linear (5000 turns: 3.4 s -> 37 ms) and cuts one giant result in the
current turn to head + tail instead of failing the request.

### Device state push

POST (or PUT) /v1/device/status {"battery": {"level": 0-100 int, "charging":
bool, "plugged": "ac"|"usb"|"wireless"|"none", "status": "charging"|
"discharging"|"full"|"not_charging"|"unknown", "ts": epoch seconds}} ->
{"ok": true}. Only level is required; 400 for bad values. A ts that is
missing, in the future or over a day old is replaced by server time.
/v1/device is the same route (also takes the flat {"battery": 95,
"charging": true}). GET returns the stored state. Push on every connect and
about every 5 minutes while running. device_status (time and battery
questions) uses the last value, adds "as of N min ago" after 2 minutes and
"stale" after 10; before the first push it says the battery is not known yet.

## All-files access report (POST /v1/device, /v1/device/status)

The app tells the backend whether Android "All files access" (MANAGE_EXTERNAL_STORAGE) is granted:

    POST /v1/device   {"all_files_access": true|false}
    (or inside the battery push: {"battery": 80, "all_files_access": false})

The nested form {"storage": {"all_files": bool}} is accepted too. Non-boolean values are 400. A push with only all_files_access is accepted (battery not required) and keeps the stored battery. GET /v1/device returns it as `all_files_access` (absent until reported). When it is false or unknown, shell listings of /sdcard or /storage get a note telling the worker the view is partial, and device_status says "all-files access not granted/unknown". The app should show the opt-in screen (off by default, with an explanation) and push the flag on launch and whenever it changes.

Side chat fork: POST /v1/side {"title"?: str, "fork_from": {"id": str, "upto": int}}
-> {"ok","id","title","created","copied": int}. Copies the first `upto`
messages (oldest first, roles and text) of side chat fork_from.id into the
new thread; they show in GET /v1/side/messages and are model context on the
next turn. upto over the length is clamped; unknown source id is 404; upto
not an int of 0 or more is 400. Without a title the fork is named
"<source title> (fork)".

Grouping by owner message: turn_start, turn_end, tool_call and reasoning
events carry "msg_id", the /v1/history id of the owner message whose work
they belong to (the same id POST /v1/message returned). A delegated task's
worker tool_call and reasoning events carry the msg_id of the message that
started the task, also after the front turn ended. Events outside any owner
message (heartbeat, schedules) have no msg_id. The id is kept in memory for
the last 200 owner messages, so after a backend restart older tasks'
events have no msg_id.

## Continuous chat, memory files, commitments (added)

### /new is a boundary, not a reset
`POST /v1/session/new` (and the `/new` command) no longer clears anything. It
stores one history row and emits one event, in order with the messages:
`{"type":"boundary","text":"New topic","ts_ms":<int>}` (`GET /v1/history` rows
carry `type:"boundary"`, `text`, `ts`). Draw it as a divider. Response:
`{"ok":true,"archived":false,"boundary":true}`.

### Memory files
`GET /v1/memory/files` lists every file plus settings. Per file:
`GET|POST|PUT /v1/memory/file/{soul|user|memory|people|projects}`.
Response `{ok,text,limit,used,mtime}`. POST body `{"text":"...","base_mtime":<float, optional>}`.
Over the cap: 413 `{ok:false,error,limit,used}`. Stale `base_mtime`: 409. Unknown name: 404.
Caps: soul 4000, user 2000, memory 4000, people 6000, projects 6000 chars.
Event `memory_file` fires when the agent edits one.

### Tentative facts
`POST /v1/memory/edit {"id":N,"status":"confirmed"}` confirms a tentative fact
(also `"tentative"`). 400 on any other status, 404 on an unknown id.

### Commitments
`GET /v1/commitments?status=open|done|cancelled|all` (default open) returns
`{ok, commitments:[{id,text,due,source_message_id,status,created_at}]}`.
`due` is epoch seconds or null. `source_message_id` is a history id or null.
Open ones sort by due date, undated last.
`POST /v1/commitments/status {"id":N,"status":"done|cancelled|open"}` returns
`{ok, commitment}`. 400 bad id or status, 404 unknown id.

### Queued task notice
Event `{"type":"queued","title":"...","position":N}` when a worker task waits
for a free slot. `GET /v1/status` already carries `queue.waiting_for_slot`.

## Standing rules, summary versions, trust, forget report

Standing rules (the owner's own words, kept out of the summary, appended last in every prompt):
- GET /v1/constraints -> {ok, constraints:[{id, text, origin:"owner"|"tool", created_at, active}]}
- POST /v1/constraints {text} -> {ok, constraint}. 400 on empty text or when 50 rules exist (remove one first). Duplicate text returns the existing row. Text is cut to 300 characters.
- POST /v1/constraints/remove {id} -> {ok}. 404 unknown id, 400 bad id. The model can only remove rules it added itself (origin "tool"); owner rules go only through this route.

Summary versions:
- GET /v1/summary/versions -> versions newest first: {id, upto, ts, kind:"roll"|"rebuild"|"restore", chars}
- POST /v1/summary/restore {id} -> {ok}
- POST /v1/summary/rebuild -> control action, folds the whole archive again.

Memory trust: /v1/memory list and get rows carry trust ("owner"|"agent"|"web") and source_message_id (null when unknown). Web trust is always tentative. Superseded rows are hidden.

Workers: POST /v1/settings/subagents max_workers accepts 0..1000, where 0 means no cap (the default). llm_max_concurrent 0 also means no cap.

Forget: POST /v1/memory/forget/confirm with purge_history=true now also removes the topic from the live summary, every saved summary version, the summary log and the memory files with their backups. The response adds derived_scrubbed {summaries, summary_versions, memory_files, memory_file_backups}. The model's forget tool does the same for a topic of two or more words and tells the owner what was removed and what stays (pinned facts, exported or copied files).

## WhatsApp history import

Flow: stage (dry run) -> owner reviews the preview and picks which sender is him -> start (approval) -> progress events -> receipt.

- POST /v1/import/whatsapp {data_b64 | text, name?, tz?} -> {ok, import}. tz is an IANA zone (Asia/Kolkata) the export's times are in; default is import.timezone in config, else server local. Dates near midnight shift with the zone, so pass it when the box is not in the owner's zone. data_b64 is the .txt or .zip of the per-chat export ("without media"). 400 on empty, bad base64 or no parseable messages. import = {id, status:"staged", name, total, done, facts, date_order:"dmy"|"mdy"|"ymd", dates_ambiguous, first_ts, last_ts, senders:[{name,count}], receipt:{lines_in_file, messages_in_file, duplicates, system_lines, media_or_deleted_skipped, withheld_secret, facts_stored, mixed_styles, tz}, owner_name:null, error:null, warning?}. Nothing is written to memory yet. total counts new messages after dedupe.
- POST /v1/import/start {id, owner_name, approve:true, date_order?} -> {ok, import} with status "running". 400 when approve is not true, owner_name is not one of the senders, or the dates are ambiguous and date_order ("dmy" or "mdy") is missing. 409 when it is already running, done or cancelled. 404 unknown id.
- POST /v1/import/pause {id}, /v1/import/resume {id, owner_name?, date_order?}, /v1/import/cancel {id} -> {ok, import}. Resume works from paused, interrupted or failed. Cancel deletes the staged lines and keeps facts already stored.
- GET /v1/import -> {ok, imports:[import...]} newest first. GET /v1/import?id=N -> {ok, import}; 404 unknown.
- SSE event import_progress {id, status, done, total, facts, error}. status is one of staged, running, paused, interrupted, done, cancelled. A failing provider pauses the import with error set; the app can show it and call resume.
- Imported facts appear in /v1/memory with source "whatsapp_import", status "tentative", trust "owner" (his own lines) or "peer" (other people's lines), and their original dates.
- Limits: the request body cap is the same as attachments. Tell the owner nothing is saved to memory until he approves.