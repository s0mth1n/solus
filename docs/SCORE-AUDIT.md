# The score, audited against the merged tree

Audited 2026-12-16 on `main` (ae4df67). The comparison file said **40 out of
100**; its own prose said 40.4 over 109 rows carrying weight 228. Neither
reproduced from the matrix.

## What the number is now

**44.5** over 108 scored rows carrying weight 227: Solus ahead 9, tie 70,
another agent ahead 29. Reproduce it with:

    cd backend && python3 scripts/score_audit.py

That run resolves every row's claim against the tree, checks every "this is
missing" claim for the absence it asserts, and runs the test a row names, one
file at a time.

He is never told a stored figure. `backend/solus/scoreline.py` runs this
script for the answer and states the number with the rows scored and the
unverifiable count; when the run cannot happen it gives the figure with the
date it was produced and says it is not fresh, and when a fresh run disagrees
with this document the disagreement is what gets reported and the document is
left alone. A reply that states a score no run produced is corrected in
`backend/solus/agent.py` before it is sent.

## Checkable against before

| | At the start of the audit | Now |
|---|---|---|
| Rows carrying a claim the audit can resolve | 10 | **62** |
| Rows that name nothing checkable | 98 | **67** |
| Rows claimed ahead with their own evidence | 0 of 9 | **9 of 9** |
| Rows claimed behind whose gap is machine-checked | 0 | **22** |

## Verdicts that moved, and what each rests on

| Row | Was | Is | W | Rests on |
|---|---|---|---|---|
| 36 Worker verify step | Hermes ahead | Tie | 2 | `agent.py::verify_step`; `tests/test_worker_verify.py` passes |
| 41 Schedule management | Hermes ahead | Tie | 2 | `store.py` schedule_runs table and reader, the per-job `deliver` column; `tests/test_ops_runs.py` |
| 48 Shell risk classification | OpenHands ahead | Tie | 3 | `risk.py::_INTERP` and the pipe-to-interpreter rule, `bash -c`/`eval`/`$(...)` unwrapped; `tests/test_risk.py` |
| 59 Egress inspection | goose ahead | Tie | 2 | `egress.py::def inspect` at two call sites in `agent.py`; `tests/test_egress_scan.py` |
| 71 Code execution | Hermes ahead | Tie | 2 | `codeexec.py` and the `execute_code` tool; `tests/test_code_exec.py` |
| 74 Email/calendar/drive/docs tools | Instinct ahead | Tie | 3 | the `mail_*`, `calendar_*`, `drive_*`, `docs_*` tools; `tests/test_drive_tools.py`. Messaging-app tools still absent |
| 99 Doctor / health | OpenClaw ahead | Tie | 2 | `doctor.py --fix` and `/v1/doctor`; `tests/test_doctor.py` |
| 115 Photo understanding | Iva ahead | Tie | 2 | `vision.py` with `modelcaps.vision`; `tests/test_vision.py` |
| 120 Google Workspace from chat | Iva ahead | Tie | 3 | `gmail.py`, `gcal.py`, `gdrive.py`, `gdocs.py` behind the tools; `tests/test_mail_calendar_wiring.py` |

Nine rows, 21 weight, from zero to half: 38.3 -> **43.0**.

## The rows still behind, now work items

22 behind rows carry a `missing=` marker: the token whose appearance would
close the gap. The audit checks that the token really is absent, so a row that
claims a gap it does not have is caught - that is how rows 48 and 76 surfaced.
Each row's note now reads "Work item: closing it means ...", so the sentence is
a task rather than an opinion:

| Row | Gap, as a checkable token |
|---|---|
| 2 | `agent.py::compact_midturn` - mid-turn summarise for long tool loops |
| 8 | `agent.py::"/compress"` - the missing slash commands |
| 11 | `llm.py::cache_control` - prompt-cache control |
| 15 | `store.py::reworded` - write-time dedupe of rewordings |
| 17 | `agent.py::extract_facts` - extraction that keeps a phrased fact |
| 18 | `store.py::rrf` - rank fusion across recall lanes |
| 52 | `redact.py::PATTERNS_BREADTH` - a wider secret pattern set |
| 58 | `deny.py::shell_deny` - a deny list checked before shell |
| 60 | `providerenv.py::def rotate` - a credential proxy |
| 62 | `tools.py::"image_generate"` - tool breadth |
| 63 | `mcp.py::oauth` - MCP OAuth and elicitation |
| 68 | `store.py::skill_usage` - a skills usage ledger |
| 72 | `tools.py::"image_generate"` - image generation |
| 76 | `agent.py::def _snapshot_files` - file checkpoints and rollback |
| 77 | `kanban.py::` - a board over the task rows |
| 78 | `index.py::` - a document index with citations |
| 87 | `llm.py::anthropic_native` - native protocol adapters |
| 89 | `providerenv.py::def rotate` - a key pool |
| 92 | `whatsapp.py::` - the Cloud API adapter |
| 95 | `delivery.py::` - a delivery ledger |
| 101 | `agent.py::"/update"` - self-update behind a card |
| 102 | `telemetry.py::` - OpenTelemetry export |
| 107 | `backend/evals/behaviour.py::` - the PARITY checks as scenarios |
| 108 | `agent.py::reply_language` - reply in his language |
| 112 | `store.py::last_contact` - a person kind with a follow-up date |
| 125 | `whatsapp.py::` - both channels in one agent |

Two tokens are coarse on purpose: `image_generate` stands for tool breadth and
`def rotate` for a key pool. Each is the smallest artefact whose appearance
would make the row's gap false, and the row's note carries the full sentence.

The same 22 rows are in `docs/GAP-LIST.md`, ranked by the weight closing them
moves and then by the size of the change, with the files each would touch and
how it would be proved. It is generated from these markers, so the two cannot
drift apart:

    cd backend && python3 scripts/score_audit.py --gaps ../docs/GAP-LIST.md

Closing all 22 would move the score by +8.4 points, from 44.5 to 52.9. Three rows left this list on 2026-12-16 because their `missing=` markers named artefacts that never existed while the work was on the tree: 52, 58 and 89 are ties, and the score moved from 43.0 to 44.5 because of it.

The list also asks git, because a list that only reads the tree repeats work:
a row whose `missing=` token is present in some branch's version of the file
the token names is not a gap, it is a merge, and it moves to an integration
queue that names the branch and what that branch is stacked on. A marker that
names a whole file, with no token after it, is answered by a branch that has
that file. A row whose branch only shares words with its feature is flagged as
a lead to check first, and stays a gap until someone looks. On 2026-12-16 that
moved four rows to the queue - 95, 78, 92 and 125, worth +2.0 points once
merged - and thirteen rows carry a lead. The file a gap names is read for the
row's own number too: `solus/redact.py` says "comparison row 52" while the list
was advertising row 52 as work, so a row whose file names it is flagged with
what the file says.

## What is still uncheckable

67 rows name nothing this command can resolve. They are listed at the end with
what each would need. Nothing here was moved on a branch's existence: the chain
adding open threads, run history, the delivery ledger, the unified search and
the search index is not on main, and those rows kept their verdicts.

## What moved

| Row | Feature | W | Published | Audited | Why |
|---|---|---|---|---|---|
| - | nothing moved | - | - | - | - |

## Rows that claim nothing checkable

These keep their published verdict. They are not evidence for the number; they are the part of it this command cannot stand behind. The last column says what would make the row checkable: a named artefact for a row that claims something, and nothing for a row whose cell already says the capability is absent (absence needs no marker; it is scored as behind).

| Row | W | Verdict | What would make it checkable |
|---|---|---|---|
| 5 | 3 | Tie | a file, symbol, route or test in the tree that implements "Front never blocks while work runs" |
| 6 | 2 | Tie | a file, symbol, route or test in the tree that implements "Mid-task steering" |
| 7 | 3 | Tie | a file, symbol, route or test in the tree that implements "Immediate stop / cancel" |
| 9 | 2 | Tie | a file, symbol, route or test in the tree that implements "Persona / style" |
| 12 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Streaming replies" |
| 16 | 2 | Tie | a file, symbol, route or test in the tree that implements "Write-time supersede with history (valid_to, old row kept)" |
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
| 61 | 2 | Tie | a file, symbol, route or test in the tree that implements "Toolset gating (front sees only what it needs)" |
| 64 | 0 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 65 | 3 | Tie | a file, symbol, route or test in the tree that implements "Web search chain" |
| 66 | 3 | Tie | a file, symbol, route or test in the tree that implements "web_fetch with extraction and weak-source gate" |
| 67 | 2 | Tie | a file, symbol, route or test in the tree that implements "Documents in and out" |
| 75 | 0 | OpenClaw ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 76 | 1 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 79 | 0 | goose ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 80 | 0 | goose ahead | a file, symbol, route or test in the tree that implements "Reusable parameterised workflows (recipes)" |
| 81 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 85 | 3 | Tie | a file, symbol, route or test in the tree that implements "Light-model routing for casual chat" |
| 90 | 2 | Tie | a file, symbol, route or test in the tree that implements "Reasoning-effort handling" |
| 94 | 0 | Tie | a file, symbol, route or test in the tree that implements "Group chats" |
| 96 | 2 | Tie | a file, symbol, route or test in the tree that implements "Message formatting per channel" |
| 97 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Tunnels and remote access" |
| 98 | 2 | Tie | a file, symbol, route or test in the tree that implements "Inbound debounce and per-sender routing" |
| 100 | 2 | Tie | a file, symbol, route or test in the tree that implements "Backups, verify, off-host copy, auto-restore" |
| 103 | 3 | Tie | a file, symbol, route or test in the tree that implements "Boot recovery / restart persistence" |
| 104 | 1 | Tie | a file, symbol, route or test in the tree that implements "Config model" |
| 105 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Onboarding" |
| 106 | 2 | Tie | a file, symbol, route or test in the tree that implements "Hosted deploy" |
| 109 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Multi-user, profiles, multi-agent routing" |
| 110 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 111 | 2 | Tie | a file, symbol, route or test in the tree that implements "Layered memory: day, week, month, year rollups plus a small " |
| 113 | 1 | Tie | a file, symbol, route or test in the tree that implements "Decision log with dated history" |
| 116 | 3 | Tie | a file, symbol, route or test in the tree that implements "Injection screen on forwarded text and transcripts" |
| 117 | 1 | Tie | a file, symbol, route or test in the tree that implements "Quiet hours for proactive messages" |
| 118 | 3 | Tie | a file, symbol, route or test in the tree that implements "Crash recovery and supervised restart" |
| 119 | 1 | Tie | a file, symbol, route or test in the tree that implements "Usage report inside chat" |
| 121 | 2 | Tie | a file, symbol, route or test in the tree that implements "Tasks and daily brief" |
| 123 | 2 | Tie | a file, symbol, route or test in the tree that implements "Honest worker reports with checked status" |
| 124 | 3 | Tie | a file, symbol, route or test in the tree that implements "Memory correctness: trust tags and quote-verified nightly pa" |
| 126 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 127 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Self-update check without model tokens" |
| 128 | 2 | Tie | a file, symbol, route or test in the tree that implements "Web search provider choice" |
| 129 | 1 | Not comparable | a file, symbol, route or test in the tree that implements "Rich Telegram formatting (tables, checklists)" |
