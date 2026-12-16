# The score, audited against the merged tree

Audited 2026-12-16 on `solus/integ` at ae4df67, then again with the rows that
claim a lead carrying their own evidence (solus/row-evidence). The comparison
file said **40 out of 100**; its own prose said 40.4 over 109 rows carrying
weight 228. Neither number reproduces from the matrix on this tree.

## What the number is now

**38.3** over 108 scored rows carrying weight 227. Reproduce it with:

    cd backend && python3 scripts/score_audit.py --no-tests

## Checkable now against before

| | Before this pass | Now |
|---|---|---|
| Rows that name something the tree can be checked for | 10 | **37** |
| Rows that name nothing checkable | 98 | **92** |
| Rows whose named artefact is missing | 0 | **0** |
| Rows claimed ahead that carry their own evidence | 0 of 9 | **9 of 9** |

The nine rows where Solus is claimed ahead now each carry a `claim` marker
naming the code that implements them: the stitching windows and the config
knobs for row 3, `reacts.py::pick` and the reaction table for row 4, the
commitment and constraint tables plus their tools for row 26, the probe flag
and the `/v1/memory/probe` route for row 28, `waimport.stage` and
`waimport.start` for row 30, `agent._delegate_group` and the briefcase tool
for row 32, `llm._learn_429`/`_learn_ok` for row 83, `llm._hedged` for row
84, and rows 83 and 84's markers for row 122, which is a summary of them.
Every marker resolves on this tree, so no ahead verdict was lost: each of the
nine claims something that is actually here.

**The number did not move, and that is the finding**: all nine ahead rows had
their code; what they lacked was a way to check it. Making a claim checkable
does not make it worth more, it makes it falsifiable.

## What moved in the matrix (earlier pass, same branch chain)

| Row | Was | Is | Why |
|---|---|---|---|
| 48 | counted by nobody | OpenHands ahead, weight 3 | A stray pipe inside the peers cell made the row ten cells wide, so no parser could read it and the published counts silently left it out. Escaped now; the row scores. |
| 89 | Solus ahead, weight 3 | Hermes ahead, weight 3 | The row is "Credential pool / multi-key rotation per provider" and its own cell says "One key per provider entry". Hermes and OpenClaw keep pools, auth profiles and rotation. |
| 49 | Tie | Tie, cell corrected | The cell said "no rlimits"; `shellrun.py` sets RLIMIT_CPU, RLIMIT_AS, RLIMIT_FSIZE and RLIMIT_NOFILE. |
| 114 | Tie | Tie, cell corrected | The cell said "None"; `asr.transcribe` exists and is wired into the voice-note path. |

Net since the published number: 40 (40.4 by its own arithmetic) -> 39.6 once
the matrix parses and every row is counted -> **38.3** with row 89 corrected.
The number went **down**, and not because the code regressed.

## What this audit still cannot stand behind

92 of the 108 scored rows name nothing a machine can check. They are listed
below with what would make each one checkable. A row whose cell already says
the capability is absent needs no marker; it is scored as behind, which is
what absence means. The rest need a named artefact.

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
| 59 | 2 | goose ahead | a file, symbol, route or test in the tree that implements "Egress inspection of outbound tool calls" |
| 61 | 2 | Tie | a file, symbol, route or test in the tree that implements "Toolset gating (front sees only what it needs)" |
| 62 | 3 | Hermes ahead | a file, symbol, route or test in the tree that implements "Tool count and breadth" |
| 64 | 0 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 65 | 3 | Tie | a file, symbol, route or test in the tree that implements "Web search chain" |
| 66 | 3 | Tie | a file, symbol, route or test in the tree that implements "web_fetch with extraction and weak-source gate" |
| 67 | 2 | Tie | a file, symbol, route or test in the tree that implements "Documents in and out" |
| 68 | 1 | Hermes ahead | a file, symbol, route or test in the tree that implements "Skills: bundled, learned, imported, curated" |
| 71 | 2 | Hermes ahead | a file, symbol, route or test in the tree that implements "Code execution / dev environment" |
| 72 | 2 | Hermes ahead | a file, symbol, route or test in the tree that implements "Image generation and vision input" |
| 74 | 3 | Instinct ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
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
| 115 | 2 | Iva ahead | a file, symbol, route or test in the tree that implements "Photo understanding in chat" |
| 116 | 3 | Tie | a file, symbol, route or test in the tree that implements "Injection screen on forwarded text and transcripts" |
| 117 | 1 | Tie | a file, symbol, route or test in the tree that implements "Quiet hours for proactive messages" |
| 118 | 3 | Tie | a file, symbol, route or test in the tree that implements "Crash recovery and supervised restart" |
| 119 | 1 | Tie | a file, symbol, route or test in the tree that implements "Usage report inside chat" |
| 120 | 3 | Iva ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 121 | 2 | Tie | a file, symbol, route or test in the tree that implements "Tasks and daily brief" |
| 123 | 2 | Tie | a file, symbol, route or test in the tree that implements "Honest worker reports with checked status" |
| 124 | 3 | Tie | a file, symbol, route or test in the tree that implements "Memory correctness: trust tags and quote-verified nightly pa" |
| 125 | 3 | Bryti ahead | a file, symbol, route or test in the tree that implements "Telegram and WhatsApp in one chat agent" |
| 126 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 127 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Self-update check without model tokens" |
| 128 | 2 | Tie | a file, symbol, route or test in the tree that implements "Web search provider choice" |
| 129 | 1 | Not comparable | a file, symbol, route or test in the tree that implements "Rich Telegram formatting (tables, checklists)" |
