**The behaviour rules this lists are in [VISION.md](VISION.md).** What stays here is the map: what the files are, what was studied, and the limits of this version.

# stick architecture

One Python asyncio process. SQLite for all state. Three pip dependencies.
Target: runs next to other apps on a 6-8 GB Android phone under Termux.

```
Telegram (long poll)
      |
      v
  front agent ---- delegate_task ----> task ledger (SQLite)
  (chat loop)                            |
      |                                  v
      |                          worker pool (semaphore=2)
      |                            tools: shell, files, web, pdf, memory
      |                                  |
      <--------- results queue <---------+
      |
  delivery: one short line + sendDocument per file
```

## Ideas studied, code original

From **Nod** (n8n-io/nod, Apache-2.0, docs read, no code reused):

- One thread per owner; every piece of work is a turn; a task ledger keeps
  each background job in its own session while results return to the same
  chat. stick: `chat` session + `tasks` table + per-task worker runs.
- Policy in code, not only in the prompt (Nod's "turn guard"). stick
  enforces in Python: short-ack structure, no streaming (so no narration can
  leak), result trimming, secret refusal in `remember`, path jail for file
  and shell tools.
- External content reaches the model wrapped as untrusted data. stick
  prefixes all web results with an untrusted-data banner.

From **Hermes Agent** (running on the target phone, audited for weeks):

- Rules alone drift; structure holds. The always-reply fix came from moving
  work out of the chat loop, not from better prompting. Workers here are
  real asyncio tasks behind a semaphore.
- Two-line result delivery (one short sentence, then the file) came from
  watching a bare path arrive as an untappable message.
- Free-tier chains need per-provider cooldowns, not just retry: a shared
  NIM key 429s under load.
- Boot autostart via Termux:Boot plus a restart loop; Android's phantom
  process killer must be disabled in Developer Options.

From **HKUDS/nanobot** (MIT): the shape proof that a single small Python
gateway (~150 MiB) can serve many sessions. stick aims for the same
footprint with far fewer features.

## Files

| file | role |
| --- | --- |
| `agent.py` | front loop, worker pool, result delivery, commands |
| `llm.py` | provider chain, cooldowns, failover, context-length trim signal |
| `telegram.py` | Bot API long polling, messages, documents, typing |
| `store.py` | SQLite: messages, task ledger, memory (FTS5), reminders |
| `tools.py` | tool schemas + implementations; secret guard; untrusted wrapping |
| `docgen.py` | fpdf2 brief layout: title bar, pick box, tables, sources |
| `prompts.py` | front and worker system prompts |
| `config.py` | YAML config; secrets only from environment |

## Hard rules enforced in code (not prompt)

1. Nothing streams: only final assistant text is ever sent.
2. A worker result is delivered as one trimmed line plus the file itself.
3. `remember` refuses anything matching key/password/PIN/card patterns.
4. File and shell tools cannot leave the data directory.
5. Only `allowed_users` get answers; everyone else is ignored.
6. A provider in cooldown is skipped until the cooldown ends.

## Ported from Nod (docs studied Dec 2026, code original)

| Nod idea | Stick port |
| --- | --- |
| Task ledger, one thread per owner | `tasks` table, one Telegram chat, per-task workers |
| Policy in code, not prompt | secret refusal, path jail, no streaming, risky-shell gate |
| Approvals with standing rules | `/approve <id> [always]` / `/deny <id>`; `rules` table checked before any ask, so no approval spam |
| Untrusted-data wrapping | web results and learned skills enter the model marked UNTRUSTED |
| Turns never overlap a session | front lock; recurring schedule fire skips while its previous run lives |
| Memory areas + statuses | memory kinds + `tentative` for anything not from the owner's own words |
| Notes only from owner messages | worker `remember` saves tentative; secret-pattern refusal on both |
| `history_search` over the thread | `history_search` tool + FTS memory recall |
| Skill library, progressive disclosure | bundled guides in `skills/`, catalog in worker prompt, `skill_read` |
| Learned skills written after tasks | `skill_save` (secret-scrubbed, untrusted on read, 40-cap) |
| Schedules | `schedule_task` (in / every / daily), `/schedules`, `/unschedule` |
| Channel never stays dead | poll backoff + persisted update offset across restarts |
| Tracing | `data/log.jsonl` event stream (tasks, approvals, schedules) |

Skipped, and why: Docker/Postgres/browser containers (no Docker on Termux,
RAM), Composio app connections (paid-ish, heavy), the proactivity observer
(needs connected apps), two-model memory selection (extra model calls cost
RAM and free-tier quota; word-match + FTS is the phone version), Gmail style
learning (no Gmail on device yet), WhatsApp (Telegram only for now),
embeddings memory (FTS5 instead; ai-memory MCP is the upgrade path).

Nod tracker bugs this design must not repeat (from n8n-io/nod issues):
- #1635 approval asked on every read despite a standing rule -> standing
  `rules` are checked BEFORE any approval ask; "always" never asks again.
- long replies cut off -> `_split` wraps at 4000 with hard-wrap, never
  truncates silently.
- WhatsApp disconnected with no reconnect -> poll loop backs off and
  reconnects forever; offset survives restarts, so no message is answered
  twice and none is lost after a crash.
- Gmail draft writes failing opaquely -> every failed tool returns its error
  to the model as data, and a task failure is reported to the owner with the
  reason.

## Known limits (v0.1)

- No voice-note transcription (needs a free ASR; roadmap).
- No approval flow for risky shell commands yet; workers are jailed to the
  data dir instead.
- No WhatsApp; Telegram only.
- Memory is FTS, not embeddings (ai-memory MCP hook is the upgrade path).
