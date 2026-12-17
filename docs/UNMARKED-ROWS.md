# The rows without a check

Read at main a2fb7c9a on 2026-12-18, from the recompute of the matrix, after the eight cells the network lane sent were applied.

**101 of the 140 rows carry a claim marker. 39 do not. 12 of those are scored, implemented and unmarked: they carry 27 of the table's 224 weight. The other 27 carry no weight and move nothing in the figure.**

A row is counted here only if it is scored, has no marker, and its Solus cell describes something that exists. A row whose cell is None or empty has nothing to mark, and its verdict is an honest absence rather than a gap in the evidence; inventing a marker for one would claim a check on a feature that is not there.

A marker is a claim the audit can follow to a symbol or a test. A row without one rests on prose, and prose has been wrong about this tree in both directions: it claimed built work was missing, and it claimed behaviour nothing proved.

This is the work queue. One lane takes one row, adds the check the row needs, and the fraction moves. A row leaves this list when its check exists and reds when the code it describes is reverted.

The assertion column says what the check has to prove, not what the row currently says. Where the two disagree, the row is wrong and the check will say so. Each line was written at ace82e40; a line marked **re-read** is one whose Solus cell has changed since, so read the cell again before trusting its wording.

## A. Scored, implemented, unmarked (12 rows, weight 27)

| Row | W | What the row claims | What a check would have to assert |
|---|---|---|---|
| 1 | 3 | One endless chat with rolling summary (versions, rebuild, restore) | the row names no mechanism, so the first job is to say what would prove it |
| 6 | 2 | Mid-task steering | the row names no mechanism, so the first job is to say what would prove it |
| 7 | 3 | Immediate stop / cancel | the row names no mechanism, so the first job is to say what would prove it |
| 8 | 1 | Slash commands | the row names no mechanism, so the first job is to say what would prove it |
| 9 | 2 | Persona / style | the row names no mechanism, so the first job is to say what would prove it |
| 10 | 2 | Prompt build: stable blocks first, volatile last, numbered rules, untrusted wrapper everyw | the row names no mechanism, so the first job is to say what would prove it |
| 31 | 2 | Background workers via delegate_task (cap, queue, per-task timeout, provider pin, toolset  | the row names no mechanism, so the first job is to say what would prove it |
| 52 | 2 | Outbound secret redaction + deliverable scan | the row names no mechanism, so the first job is to say what would prove it |
| 118 | 3 | Crash recovery and supervised restart | the row names no mechanism, so the first job is to say what would prove it |
| 121 | 2 | Tasks and daily brief | the row names no mechanism, so the first job is to say what would prove it |
| 123 | 2 | Honest worker reports with checked status | the row names no mechanism, so the first job is to say what would prove it |
| 125 | 3 | Telegram and WhatsApp in one chat agent | the row names no mechanism, so the first job is to say what would prove it |

## B. Rows that carry no weight (27 rows)

These move nothing in the figure: each is weight 0, not comparable, or a decision recorded rather than a behaviour claimed. They are listed so nobody reads the scored queue as the whole board.

| Row | Verdict | What the row records |
|---|---|---|
| 12 | Not comparable | Streaming replies |
| 13 | Not comparable | Side chats and session list/resume/rename/snooze |
| 29 | Tie | Pluggable memory providers / graph / vector stores |
| 37 | Hermes ahead | Orchestrator-style nested subagents |
| 46 | Tie | Inbound webhooks / event triggers |
| 57 | Moltis ahead | Sandboxed extension runtime (WASM tools) |
| 64 | Hermes ahead | MCP server mode (expose Solus to other clients) |
| 75 | OpenClaw ahead | Plugin and lifecycle-hook system |
| 79 | goose ahead | Agent-to-agent protocols (A2A / ACP) |
| 81 | Not comparable | Hardware, smart-home and IoT tools |
| 93 | OpenClaw ahead | Other channels (Discord, Slack, Signal, email, Matrix, Teams...) |
| 94 | Tie | Group chats |
| 97 | Not comparable | Tunnels and remote access |
| 105 | Tie | Onboarding |
| 109 | Hermes ahead | Multi-user, profiles, multi-agent routing |
| 110 | Not comparable | Web UI / dashboard |
| 126 | Not comparable | Opt-in Telegram userbot (act from the owner's own account) |
| 127 | Not comparable | Self-update check without model tokens |
| 130 | Tie | Projects and todos schema (split out of the old kanban row) |
| 133 | Open | A dropped fact is recorded and never spoken |
| 134 | Open | The parity gate cannot tell a stale fingerprint from a never-proved check |
| 135 | Open | A check that anchors on a literal reports a moved anchor as a vanished thing |
| 136 | Open | A stop count includes a command that was never killed |
| 137 | Open | A stop arriving before the subprocess registers stops nothing |
| 138 | Open | The installer's closing block contradicts its own health read |
| 139 | Tie | A background job that starts cleanly can end reported gone |
| 140 | Open | A process-wide umask set during an app turn leaks into whatever runs next |
