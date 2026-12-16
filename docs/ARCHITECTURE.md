
## Telegram features batch (ported from hermes-agent's Telegram adapter)

Original implementation in `solus/telegram.py` + `solus/agent.py` (no code copied; feature ideas from NousResearch/hermes-agent `plugins/platforms/telegram/adapter.py`):

Done:
- Inline-keyboard approvals: worker approval cards get ✅/❌ buttons (`ap:<tid>` / `ap:<tid>:always` / `deny:<tid>`); "always" writes a standing rule and confirms by editing the card ("never asking again").
- Bot command menu via `setMyCommands` at startup (`/model`, `/stop`, `/ps` (background processes and how they ended), `/tasks`, `/new`, /memory etc.).
- Instant 👀 reaction on inbound messages; typing keepalive loop during work (fire-and-forget like Hermes).
- Album (media group) debounce 1.5s so a multi-photo message is handled once with all photos.
- Burst-text merging 1.2s: rapid consecutive texts are merged into one turn instead of spawning multiple.
- Edited-message handling (edit re-evaluates the message), callback_query answering (no stuck spinners).
- Delivery of worker results replies to the origin message; ✅/❌ reaction marks outcome; produced files sent as tappable documents/photos (photos as photos, not file blobs).
- Group mention gating: in groups, only respond when mentioned or replied to.
- Optional ASR provider (config `asr:`): voice notes transcribed then handled as text; absent → graceful "no ASR configured" reply.
- MarkdownV2 with plain-text fallback on send, hard-wrap `_split` for 4096-char limit.
- send() returns message_id so agent tracks `_current_msg_id` for reply-to-origin.

Worker anti-loop hardening (for small models that loop on tool calls, e.g. nemotron-3.5-lightning-30b-a3b):
- Repeat-call detection: same tool name + same args twice in a task → returns "already ran" stub result instead of re-executing.
- Terminal-file nudge: after a tool produces a deliverable file (pdf/docx/...), a system nudge says the deliverable exists and the worker should write the final report.
- Step exhaustion: instead of "ran out of steps", the worker runs a forced tool-free final report and delivers any produced files plus a human line (status done-with-caveat).

Skipped (deliberate):
- Streaming reply edits (violates the one-ack rule: Solus sends short final messages, never narrates progress).
- Forum topic/thread support (Solus targets one personal DM + at most a group; threads add session complexity for no gain here).
- Per-user/chat allowlists and rate budgets (single-owner phone agent; config allowlist already exists in the front).

## Multi-agent survey batch (see docs/PROVENANCE.md)

- Crash recovery: on boot, tasks left running by a restart are marked interrupted and announced with an offer to retry (idea: OpenFuse SQL leases).
- URL watches: `watch` tool + `watches` table; mode `changed` (hash compare) or `contains` (one-shot substring). Rule-based checks, no model calls; dedup alerts, exponential failure backoff, auto-disable after 5 failures, minimum interval 30 min. /watches lists them (idea: OpenFuse Goals & Tracking).
- Light-model routing: providers can set `light: true`; casual messages (<=160 chars, no heavy hints, no photo) try light providers first, heavy ones remain fallback (idea: picoclaw smart routing).
- Secret redaction: tool outputs pass through redact_secrets before reaching the model or logs (idea: picoclaw sensitive-data filtering). Memory/profile writes refuse secrets outright.
- Core memory block: small agent-curated profile (kv `core_memory`, <=1200 chars) injected into every front prompt; the `memory_update` tool maintains it (idea: Letta core memory).
- Heartbeat: opt-in `heartbeat_minutes`; periodic self-review that only messages the owner when something needs attention (idea: kern heartbeat).
- /wyd: one-line "what are you doing" status (idea: kern).

## Known gap: tentative facts outside the recall tool
The trust gate (consequential action resting on a tentative fact always goes to the owner) is marked only when the recall tool returns a tentative fact. A tentative fact that reaches a prompt another way (a prompt-injected line, or one placed in the front prompt) does not set the mark; such actions are covered by the ordinary approval gates only. Facts from the web are always stored tentative and the model is told to treat notes as data.
