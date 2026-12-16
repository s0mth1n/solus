# The score, audited against the merged tree

Audited 2026-12-16 on `main` (ae4df67, the same commit as `solus/integ`).
The comparison file said **40 out of 100**; its own prose said 40.4 over 109
rows carrying weight 228. Neither reproduced from the matrix.

## What the number is now

**41.9** over 108 scored rows carrying weight 227: Solus ahead 9, tie 68,
another agent ahead 31. Reproduce it with:

    cd backend && python3 scripts/score_audit.py

That run resolves every row's claim against the tree **and runs the test a
row names**, one file at a time.

## What moved, and what each change rests on

Seven rows were marked behind on a matrix written before the work landed.
Each was checked against the code on main; each now carries a marker naming
the artefact, and each named test passes on main.

| Row | Was | Is | W | Rests on |
|---|---|---|---|---|
| 41 Schedule management | Hermes ahead | Tie | 2 | `store.py::CREATE TABLE IF NOT EXISTS schedule_runs`, `store.py::def schedule_runs`, the per-job `deliver` column; `tests/test_ops_runs.py` passes |
| 59 Egress inspection | goose ahead | Tie | 2 | `egress.py::def inspect`, called at two sites in `agent.py` before a tool call leaves; `tests/test_egress_scan.py` passes |
| 71 Code execution | Hermes ahead | Tie | 2 | `codeexec.py` (language check, path tokens, network gate) and the `execute_code` tool; `tests/test_code_exec.py` passes |
| 74 Email/calendar/drive/docs tools | Instinct ahead | Tie | 3 | `mail_*`, `calendar_*`, `drive_*`, `docs_*` tools in `tools.py`; `tests/test_drive_tools.py` passes. Messaging-app tools are still absent and the note says so |
| 99 Doctor / health | OpenClaw ahead | Tie | 2 | `doctor.py` with `--fix`, plus `/v1/doctor`; `tests/test_doctor.py` passes |
| 115 Photo understanding | Iva ahead | Tie | 2 | `vision.py` (sniff and re-encode) with `modelcaps.vision` choosing the provider that can see the image; `tests/test_vision.py` passes |
| 120 Google Workspace from chat | Iva ahead | Tie | 3 | `gmail.py`, `gcal.py`, `gdrive.py`, `gdocs.py` behind the tools, OAuth through `gauth.py`; `tests/test_mail_calendar_wiring.py` passes |

That is 16 weight moving from 0 to half: 38.3 -> **41.9**.

Two things this pass did **not** do. No row moved because a branch exists: the
branch chain that adds open threads, run history, the delivery ledger, the
unified search and the search index is **not on main**, and none of those rows
changed. And no row was moved on a stale cell alone: each of the seven had its
named test run here.

## Still behind, and what is missing

The 31 rows still scored as another agent ahead keep their verdict. The
largest, by weight: WhatsApp (no Cloud API adapter), shell risk classification
(no pipe-to-interpreter or base64-to-shell rule), tool breadth (196 tool files
against 70), in-turn context fitting for long tool loops, write-time dedupe of
reworded repeats, and recall rank fusion. Each row's own note names the gap.

## What this audit still cannot stand behind

87 of the 108 scored rows name nothing a machine can check. They are listed
below with what would make each one checkable. A row whose cell already says
the capability is absent needs no marker; it is scored as behind.

## What moved

| Row | Feature | W | Published | Audited | Why |
|---|---|---|---|---|---|
| - | nothing moved | - | - | - | - |

## Rows that claim nothing checkable

These keep their published verdict. They are not evidence for the number; they are the part of it this command cannot stand behind. The last column says what would make the row checkable: a named artefact for a row that claims something, and nothing for a row whose cell already says the capability is absent (absence needs no marker; it is scored as behind).

| Row | W | Verdict | What would make it checkable |
|---|---|---|---|
| 2 | 3 | Hermes ahead | a file, symbol, route or test in the tree that implements "In-turn context fitting (long tool loops)" |
| 5 | 3 | Tie | a file, symbol, route or test in the tree that implements "Front never blocks while work runs" |
| 6 | 2 | Tie | a file, symbol, route or test in the tree that implements "Mid-task steering" |
| 7 | 3 | Tie | a file, symbol, route or test in the tree that implements "Immediate stop / cancel" |
| 8 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Slash commands" |
| 9 | 2 | Tie | a file, symbol, route or test in the tree that implements "Persona / style" |
| 11 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Provider prompt-cache control" |
| 12 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Streaming replies" |
| 15 | 3 | ZeroClaw ahead | a file, symbol, route or test in the tree that implements "Write-time dedupe of reworded repeats" |
| 16 | 2 | Tie | a file, symbol, route or test in the tree that implements "Write-time supersede with history (valid_to, old row kept)" |
| 17 | 3 | Instinct ahead | a file, symbol, route or test in the tree that implements "Auto-remember extraction from owner turns, question guard" |
| 19 | 2 | Tie | a file, symbol, route or test in the tree that implements "Stale-vs-current date handling in recall" |
| 23 | 2 | Tie | a file, symbol, route or test in the tree that implements "Forget that scrubs everything, tombstones, no re-learn" |
| 24 | 3 | Tie | a file, symbol, route or test in the tree that implements "Secrets never stored, echoed or summarised" |
| 25 | 1 | Tie | a file, symbol, route or test in the tree that implements "Core memory block (agent-edited profile)" |
| 27 | 2 | Tie | a file, symbol, route or test in the tree that implements "History search over raw messages" |
| 29 | 0 | NullClaw ahead | a file, symbol, route or test in the tree that implements "Pluggable memory providers / graph / vector stores" |
| 31 | 2 | Tie | a file, symbol, route or test in the tree that implements "Background workers via delegate_task (cap, queue, per-task t" |
| 33 | 3 | Tie | a file, symbol, route or test in the tree that implements "Honest report status (DONE/PARTIAL/BLOCKED, code-validated, " |
| 34 | 2 | Tie | a file, symbol, route or test in the tree that implements "Checkpoint + boot resume of workers; durable result delivery" |
| 35 | 1 | Tie | a file, symbol, route or test in the tree that implements "Retry a finished task / task_status / list_tasks / stop_task" |
| 36 | 2 | Hermes ahead | a file, symbol, route or test in the tree that implements "Worker verify step before 'done'" |
| 37 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Orchestrator-style nested subagents" |
| 38 | 3 | Tie | a file, symbol, route or test in the tree that implements "One-shot reminders, timezone-correct" |
| 39 | 3 | Tie | a file, symbol, route or test in the tree that implements "Recurring schedules in plain words" |
| 40 | 2 | Tie | a file, symbol, route or test in the tree that implements "Missed-slot catch-up, skip-if-overlap, one-shot completion" |
| 42 | 3 | Instinct ahead | a file, symbol, route or test in the tree that implements "URL/topic watches with baseline, content hash, backoff" |
| 43 | 2 | Tie | a file, symbol, route or test in the tree that implements "Heartbeat self-review with quiet hours" |
| 45 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Open-threads view joining goals, tasks, promises" |
| 46 | 0 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 47 | 3 | Tie | a file, symbol, route or test in the tree that implements "Approval cards with standing 'always' rules" |
| 51 | 3 | Tie | a file, symbol, route or test in the tree that implements "Untrusted-content wrapping and injection neutraliser" |
| 53 | 2 | Tie | a file, symbol, route or test in the tree that implements "SSRF and network policy" |
| 54 | 3 | Tie | a file, symbol, route or test in the tree that implements "Owner identity and pairing" |
| 55 | 1 | Tie | a file, symbol, route or test in the tree that implements "Audit and trace" |
| 56 | 1 | ZeroClaw ahead | a file, symbol, route or test in the tree that implements "Emergency stop / OTP / WebAuthn gating" |
| 57 | 0 | Moltis ahead | a file, symbol, route or test in the tree that implements "Sandboxed extension runtime (WASM tools)" |
| 58 | 2 | NullClaw ahead | a file, symbol, route or test in the tree that implements "Filesystem deny rules and path policy" |
| 61 | 2 | Tie | a file, symbol, route or test in the tree that implements "Toolset gating (front sees only what it needs)" |
| 62 | 3 | Hermes ahead | a file, symbol, route or test in the tree that implements "Tool count and breadth" |
| 64 | 0 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 65 | 3 | Tie | a file, symbol, route or test in the tree that implements "Web search chain" |
| 66 | 3 | Tie | a file, symbol, route or test in the tree that implements "web_fetch with extraction and weak-source gate" |
| 67 | 2 | Tie | a file, symbol, route or test in the tree that implements "Documents in and out" |
| 68 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Skills: bundled, learned, imported, curated" |
| 72 | 2 | Hermes ahead | a file, symbol, route or test in the tree that implements "Image generation and vision input" |
| 75 | 0 | OpenClaw ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 76 | 1 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 77 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Kanban / projects / todo" |
| 78 | 1 | AstrBot ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 79 | 0 | goose ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 80 | 0 | goose ahead | a file, symbol, route or test in the tree that implements "Reusable parameterised workflows (recipes)" |
| 81 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 85 | 3 | Tie | a file, symbol, route or test in the tree that implements "Light-model routing for casual chat" |
| 89 | 3 | Hermes ahead | a file, symbol, route or test in the tree that implements "Credential pool / multi-key rotation per provider" |
| 90 | 2 | Tie | a file, symbol, route or test in the tree that implements "Reasoning-effort handling" |
| 94 | 0 | Tie | a file, symbol, route or test in the tree that implements "Group chats" |
| 95 | 2 | Hermes ahead | a file, symbol, route or test in the tree that implements "Durable outbound delivery" |
| 96 | 2 | Tie | a file, symbol, route or test in the tree that implements "Message formatting per channel" |
| 97 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Tunnels and remote access" |
| 98 | 2 | Tie | a file, symbol, route or test in the tree that implements "Inbound debounce and per-sender routing" |
| 100 | 2 | Tie | a file, symbol, route or test in the tree that implements "Backups, verify, off-host copy, auto-restore" |
| 101 | 1 | nanobot ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 102 | 1 | ZeroClaw ahead | a file, symbol, route or test in the tree that implements "Logging and observability" |
| 103 | 3 | Tie | a file, symbol, route or test in the tree that implements "Boot recovery / restart persistence" |
| 104 | 1 | Tie | a file, symbol, route or test in the tree that implements "Config model" |
| 105 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Onboarding" |
| 106 | 2 | Tie | a file, symbol, route or test in the tree that implements "Hosted deploy" |
| 107 | 2 | Nod ahead | a file, symbol, route or test in the tree that implements "Test suite and evals" |
| 108 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Internationalisation" |
| 109 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Multi-user, profiles, multi-agent routing" |
| 110 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 111 | 2 | Tie | a file, symbol, route or test in the tree that implements "Layered memory: day, week, month, year rollups plus a small " |
| 112 | 1 | Iva ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 113 | 1 | Tie | a file, symbol, route or test in the tree that implements "Decision log with dated history" |
| 116 | 3 | Tie | a file, symbol, route or test in the tree that implements "Injection screen on forwarded text and transcripts" |
| 117 | 1 | Tie | a file, symbol, route or test in the tree that implements "Quiet hours for proactive messages" |
| 118 | 3 | Tie | a file, symbol, route or test in the tree that implements "Crash recovery and supervised restart" |
| 119 | 1 | Tie | a file, symbol, route or test in the tree that implements "Usage report inside chat" |
| 121 | 2 | Tie | a file, symbol, route or test in the tree that implements "Tasks and daily brief" |
| 123 | 2 | Tie | a file, symbol, route or test in the tree that implements "Honest worker reports with checked status" |
| 124 | 3 | Tie | a file, symbol, route or test in the tree that implements "Memory correctness: trust tags and quote-verified nightly pa" |
| 125 | 3 | Bryti ahead | a file, symbol, route or test in the tree that implements "Telegram and WhatsApp in one chat agent" |
| 126 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 127 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Self-update check without model tokens" |
| 128 | 2 | Tie | a file, symbol, route or test in the tree that implements "Web search provider choice" |
| 129 | 1 | Not comparable | a file, symbol, route or test in the tree that implements "Rich Telegram formatting (tables, checklists)" |
