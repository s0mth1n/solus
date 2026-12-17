# The score, audited against the merged tree

Generated. Do not hand-edit: every figure below is printed by `backend/scripts/score_audit.py`, which refuses to write this file if the numbers in it do not close.

**This file states no current score.** Computed at `8e415583f7a646b9ed7be48f43148b69dd862045`. Recompute at that commit and these figures must match; if they do not, this file describes a different tree. It was last computed at that commit, where it read 117.5 points over weight 225, 52.2 out of 100. The tree has moved a long way since - `main` is past that commit, rows have been added and re-weighted - and the machinery at the current head gives a different figure. That figure is being recomputed with the proof pass and is deliberately not written here until it exists: a stale number reads as a fact and a reader would report it in good faith. Until then every number and every table below is the `8e415583` snapshot, not a description of today's tree.

Two things to keep straight when the new figure lands. A resolve-only run (`--no-tests --no-prove`) is not an audit: it resolves markers and states and proves nothing, so its score is a published figure wearing an audit's clothes. And a test-only change provably moves nothing: gate 6 ran the machinery on `main` and on a test branch and got an identical line.

## What the number is

At `8e415583`: **117.5** points over **106** scored rows carrying weight 225, which is **52.2** out of 100 (100 x 117.5 / 225). Solus ahead 11, tie 86, another agent ahead 9. These are the last computed figures and they describe that commit, not the tree today.

At `8e415583`, audited: **116.5 points, 51.8 out of 100.** The figure above counts every row's own verdict; this one counts only what the tree backs. 1 row(s) differ (72), and each is named with its reason in the table below.

The points are the count that matters: a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none. The percentage is derived from them, and it moves when the rows being counted move even if no point does.

Reproduce the figures above, at `8e415583`, with:

    cd backend && python3 scripts/score_audit.py

Run on any later tree, that same command answers a different question and prints a different number. Run on 2026-12-17 it resolved markers and states only, which is not an audit: a resolve-only pass proves nothing, so its output is not comparable to the 51.8 above and is deliberately not quoted here. The audited figure is the one the proof pass produces, and only a run whose output says which mode it ran in is comparable to a run of the other mode.

The run at `8e415583` resolved every row's claim against the tree, checked every "this is missing" claim for the absence it asserts, and ran the test a row names, one file at a time. The audited number from that run, which counts a row as not there when its code is not on the tree, was **51.8** over 106 rows carrying weight 225.

When the audited number and the published number disagree, that is a finding and not a rounding: a row claims something this tree does not have, or a test it names fails here. Each such row is listed under "Verdicts that moved" with the reason the resolver gave, and it is fixed by changing the row or the tree, never by editing the figure.

## The arithmetic of the last computation (`8e415583`)

- 106 scored rows, total weight 225, points 117.5 (a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none).
- 52.2 = 100 x 117.5 / 225.
- The row count moves only when a row's weight or verdict moves. Rows 11, 87, 102 and 112 went to weight 0 in eca2df45: the count is 104 rather than 108 and the figure 45.5 rather than 44.7, with the points unchanged at 101.5. That is a re-score, not this audit's fix: the fix changes no row and no count. Commit 371ab375's message says the old audit produced the 104-row count, and it did not.
- 1 behind rows carry a `missing=` marker, weight 1. Closing every one of them to a tie would add +0.2 points, from 52.2 to 52.4.

## Verdicts that moved, and what each rests on

| Row | Feature | W | Was | Is | Why |
|---|---|---|---|---|---|
| 72 | Image generation and vision input | 2 | Tie | not in integ | edges.py is not in the tree (token absent, not capability absent) |

## What each row's named test actually proves

35 rows carry a claim marker; 18 of them name a test. The rest name no test at all, so nothing in the repository ties them to one.

A named test is evidence only if it fails when the code it covers is broken. Each row below ran green, then a literal from its own `code=` marker was broken in place, then the test ran again, on the box this pass ran on: a red that depends on an optional package being installed is not reproducible by a reader who has not installed it, so a skipped test is not a red. 18 of the 18 go red. 0 stay green with their own code broken and are not evidence for their row. 0 name no code literal to break, and 0 name a test that already fails here. A mutation that breaks the import rather than the behaviour counts as red here and proves less than a failing assertion, so on 12-16 the rows were re-run by hand with the module left parseable: 15 of the 18 fail as assertions; rows 45 and 124 red only at collection because a rename is the only literal they name, and row 63 does not red at all, because its test skips without the mcp SDK installed. The proofs cost 192.3 seconds of test time in total, which is why this command is slow and why the proof is not skipped.

| Row | Test the row names | What breaking its code did |
|---|---|---|
| 2 | tests/test_compact_midturn.py | proven - breaking 'compact_midturn' in solus/agent.py turned tests/test_compact_midturn.py red |
| 14 | tests/test_fact_dedupe.py | proven - breaking 'def _remember' in solus/store.py turned tests/test_fact_dedupe.py red; breaking 'status = "tentative"' in solus/store.py turned tests/test_fact_dedupe.py red |
| 17 | tests/test_fact_dedupe.py | proven - breaking 'async def _auto_remember_call' in solus/agent.py turned tests/test_fact_dedupe.py red |
| 36 | tests/test_worker_verify.py | proven - breaking 'verify_step' in solus/agent.py turned tests/test_worker_verify.py red |
| 41 | tests/test_ops_runs.py | proven - breaking 'CREATE TABLE IF NOT EXISTS schedule_runs' in solus/store.py turned tests/test_ops_runs.py red; breaking 'def schedule_runs' in solus/store.py turned tests/test_ops_runs.py red; breaking "deliver TEXT NOT NULL DEFAULT 'chat'" in solus/store.py turned tests/test_ops_runs.py red |
| 45 | tests/test_people.py | proven - breaking 'def open_threads' in solus/people.py turned tests/test_people.py red |
| 48 | tests/test_risk.py | proven - breaking '_INTERP' in solus/risk.py turned tests/test_risk.py red |
| 59 | tests/test_tool_egress.py | proven - breaking 'def inspect' in solus/egress.py turned tests/test_tool_egress.py red |
| 63 | tests/test_mcp_oauth.py | proven - breaking 'InputRequiredResult' in solus/mcp_sdk.py turned tests/test_mcp_oauth.py red |
| 71 | tests/test_code_exec.py | proven - breaking 'def language_of' in solus/codeexec.py turned tests/test_code_exec.py red; breaking '"execute_code"' in solus/tools.py turned tests/test_code_exec.py red |
| 74 | tests/test_drive_docs_wiring.py | proven - breaking '"mail_search"' in solus/tools.py turned tests/test_drive_docs_wiring.py red; breaking '"drive_read"' in solus/tools.py turned tests/test_drive_docs_wiring.py red; breaking '"docs_read"' in solus/tools.py turned tests/test_drive_docs_wiring.py red |
| 77 | tests/test_kanban_board.py | proven - breaking 'def board' in solus/store.py turned tests/test_kanban_board.py red; breaking '/v1/board' in solus/appapi.py turned tests/test_kanban_board.py red |
| 92 | tests/test_whatsapp.py | proven - breaking 'def signature_ok' in solus/whatsapp.py turned tests/test_whatsapp.py red |
| 99 | tests/test_ops_doctor.py | proven - breaking 'repairs = repair(probe, cfg_path) if fix else []' in solus/doctor.py turned tests/test_ops_doctor.py red |
| 101 | tests/test_update_card.py | proven - breaking 'def state' in backend/solus/update.py turned tests/test_update_card.py red; breaking 'cmd == "/update"' in backend/solus/agent.py turned tests/test_update_card.py red |
| 115 | tests/test_vision.py, tests/test_modelcaps.py | proven - breaking 'def _png' in solus/vision.py turned tests/test_vision.py red; breaking 'def vision' in solus/modelcaps.py turned tests/test_modelcaps.py red |
| 120 | tests/test_mail_calendar_wiring.py | proven - breaking 'async def mail_search' in solus/gmail.py turned tests/test_mail_calendar_wiring.py red |
| 124 | tests/test_dream.py | proven - breaking 'def _quote_ok' in solus/dream.py turned tests/test_dream.py red |

## The rows still behind, with a machine-checked gap

1 behind rows carry a `missing=` marker: the token whose appearance would close the gap. The audit checks that the token really is absent, so a row that claims a gap it does not have is caught.

| Row | W | Gap, as a checkable token |
|---|---|---|
| 78 | 1 | `solus/index.py::` - Document RAG / knowledge base |

## Rows whose gap has closed and needs a re-score

0 rows carry a `missing=` marker naming a token that is now in the tree. They are not counted as gaps: the capability arrived. Until each is re-scored it keeps the verdict it was published with, which understates it.

| Row | W | Feature | The token that is now there |
|---|---|---|---|
| - | - | nothing behind has closed its gap | - |

## Rows that claim nothing checkable

These keep their published verdict. They are not evidence for the number; they are the part of it this command cannot stand behind. The last column says what would make the row checkable: a named artefact for a row that claims something, and nothing for a row whose cell already says the capability is absent (absence needs no marker; it is scored as behind).

| Row | W | Verdict | What would make it checkable |
|---|---|---|---|
| 6 | 2 | Tie | a file, symbol, route or test in the tree that implements "Mid-task steering" |
| 7 | 3 | Tie | a file, symbol, route or test in the tree that implements "Immediate stop / cancel" |
| 9 | 2 | Tie | a file, symbol, route or test in the tree that implements "Persona / style" |
| 12 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Streaming replies" |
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
| 40 | 2 | Tie | a file, symbol, route or test in the tree that implements "Missed-slot catch-up, skip-if-overlap, one-shot completion" |
| 42 | 3 | Tie | a file, symbol, route or test in the tree that implements "URL/topic watches with baseline, content hash, backoff" |
| 43 | 2 | Tie | a file, symbol, route or test in the tree that implements "Heartbeat self-review with quiet hours" |
| 51 | 3 | Tie | a file, symbol, route or test in the tree that implements "Untrusted-content wrapping and injection neutraliser" |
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
| 79 | 0 | goose ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 80 | 0 | goose ahead | a file, symbol, route or test in the tree that implements "Reusable parameterised workflows (recipes)" |
| 81 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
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
| 126 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 127 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Self-update check without model tokens" |
| 128 | 2 | Tie | a file, symbol, route or test in the tree that implements "Web search provider choice" |
| 129 | 1 | Iva ahead | a file, symbol, route or test in the tree that implements "Rich Telegram formatting (tables, checklists)" |
| 130 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Projects and todos schema (split out of the old kanban row)" |

## Rows whose cell and verdict disagree

| Row | Verdict | The cell says |
|---|---|---|
| 76 | Tie | none |
