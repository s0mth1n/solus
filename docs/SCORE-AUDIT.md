# The score, audited against the merged tree

Generated. Do not hand-edit: every figure below is printed by `backend/scripts/score_audit.py`, which refuses to write this file if the numbers in it do not close.

Computed at `7f4bcb7e1fb05374eb73d81a938350c7cf6d432e`. Recompute at that commit and these figures must match; if they do not, this file describes a different tree.

## What the number is

**110.0** points over **106** scored rows carrying weight 225, which is **48.9** out of 100 (100 x 110.0 / 225). Solus ahead 11, tie 78, another agent ahead 17.

The points are the count that matters: a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none. The percentage is derived from them, and it moves when the rows being counted move even if no point does.

Reproduce it with:

    cd backend && python3 scripts/score_audit.py

That run resolves every row's claim against the tree, checks every "this is missing" claim for the absence it asserts, and runs the test a row names, one file at a time. The audited number, which counts a row as not there when its code is not on the tree, is **48.7** over 106 rows carrying weight 225.

When the audited number and the published number disagree, that is a finding and not a rounding: a row claims something this tree does not have, or a test it names fails here. Each such row is listed under "Verdicts that moved" with the reason the resolver gave, and it is fixed by changing the row or the tree, never by editing the figure.

## The arithmetic

- 106 scored rows, total weight 225, points 110.0 (a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none).
- 48.9 = 100 x 110.0 / 225.
- The row count moves only when a row's weight or verdict moves. Rows 11, 87, 102 and 112 went to weight 0 in eca2df45: the count is 104 rather than 108 and the figure 45.5 rather than 44.7, with the points unchanged at 101.5. That is a re-score, not this audit's fix: the fix changes no row and no count. Commit 371ab375's message says the old audit produced the 104-row count, and it did not.
- 9 behind rows carry a `missing=` marker, weight 16. Closing every one of them to a tie would add +3.6 points, from 48.9 to 52.5.

## Verdicts that moved, and what each rests on

| Row | Feature | W | Was | Is | Why |
|---|---|---|---|---|---|
| 108 | Internationalisation | 1 | Tie | not in integ | test_reply_language.py is not in the tree; tests/test_reply_language.py does not exist |

## What each row's named test actually proves

40 rows carry a claim marker; 16 of them name a test. The rest name no test at all, so nothing in the repository ties them to one.

This pass did not run the proofs (`--no-prove`). The arithmetic above was computed from the table; no row's test was broken to see whether it goes red, so nothing here is evidence that any row's test can fail. The table below says so row by row rather than leaving it to this paragraph.

| Row | Test the row names | What breaking its code did |
|---|---|---|
| - | - | not run on this pass (--no-prove) |

## The rows still behind, with a machine-checked gap

9 behind rows carry a `missing=` marker: the token whose appearance would close the gap. The audit checks that the token really is absent, so a row that claims a gap it does not have is caught.

| Row | W | Gap, as a checkable token |
|---|---|---|
| 2 | 3 | `solus/agent.py::compact_midturn` - In-turn context fitting (long tool loops) |
| 8 | 1 | `solus/agent.py::"/retry"` - Slash commands |
| 60 | 1 | `solus/providerenv.py::def rotate` - Credential proxy outside the agent process |
| 62 | 3 | `solus/tools.py::"image_generate"` - Tool count and breadth |
| 63 | 1 | `solus/mcp.py::oauth` - MCP client |
| 72 | 2 | `solus/tools.py::"image_generate"` - Image generation and vision input |
| 78 | 1 | `solus/index.py::` - Document RAG / knowledge base |
| 95 | 2 | `solus/delivery.py::` - Durable outbound delivery |
| 107 | 2 | `backend/evals/scenarios.py::PARITY` - Test suite and evals |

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
| 40 | 2 | Tie | a file, symbol, route or test in the tree that implements "Missed-slot catch-up, skip-if-overlap, one-shot completion" |
| 42 | 3 | changedetection.io ahead | a file, symbol, route or test in the tree that implements "URL/topic watches with baseline, content hash, backoff" |
| 43 | 2 | Tie | a file, symbol, route or test in the tree that implements "Heartbeat self-review with quiet hours" |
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
