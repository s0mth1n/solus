# The score, audited against the merged tree

Generated. Do not hand-edit: every figure below is printed by `backend/scripts/score_audit.py`, which refuses to write this file if the numbers in it do not close.

Computed at `884eec6b7be39f1b92776289e15acfd288878ff1`. Recompute at that commit and these figures must match; if they do not, this file describes a different tree. That commit may be behind `main`: the stamp says which tree these figures describe, not that it is the newest one.

**Every row below was proved or found wanting on this run.** The figures are an audit of the commit above: each row's claim was resolved against the tree and each named test was run, and the audited number is the one that counts only what the tree backs.

## What the number is

At `884eec6b7be39f1b92776289e15acfd288878ff1`: **122.5** points over **106** scored rows carrying weight 227, which is **54.0** out of 100 (100 x 122.5 / 227). Solus ahead 11, tie 92, another agent ahead 3.



The points are the count that matters: a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none. The percentage is derived from them, and it moves when the rows being counted move even if no point does.

Reproduce the figures above, at the commit they are stamped with, with:

    cd backend && python3 scripts/score_audit.py

Run on any other tree, that same command answers a different question and prints a different number, and its output says which mode it ran in. A run with `--no-tests --no-prove` resolves markers and states only: it is not an audit, because a resolve-only pass proves nothing, so its figure is not comparable to the audited one here. A test-only change provably moves nothing either: the same machinery run on a tree and on that tree plus a test branch prints an identical line.

The run that wrote this file resolved every row's claim against the tree, checked every "this is missing" claim for the absence it asserts, and ran the test a row names, one file at a time. The audited number from that run, which counts a row as not there when its code is not on the tree, was **54.0** over 106 rows carrying weight 227.

When the audited number and the published number disagree, that is a finding and not a rounding: a row claims something this tree does not have, or a test it names fails here. Each such row is listed under "Verdicts that moved" with the reason the resolver gave, and it is fixed by changing the row or the tree, never by editing the figure.

## The arithmetic

- 106 scored rows, total weight 227, points 122.5 (a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none).
- 54.0 = 100 x 122.5 / 227.
- The row count moves only when a row's weight or verdict moves. Rows 11, 87, 102 and 112 went to weight 0 in eca2df45: the count is 104 rather than 108 and the figure 45.5 rather than 44.7, with the points unchanged at 101.5. That is a re-score, not this audit's fix: the fix changes no row and no count. Commit 371ab375's message says the old audit produced the 104-row count, and it did not.
- 0 behind rows carry a `missing=` marker, weight 0. Closing every one of them to a tie would add +0.0 points, from 54.0 to 54.0.

## Verdicts that moved, and what each rests on

No row moved on this run.

## What each row's named test actually proves

54 rows carry a claim marker; 42 of them name a test. The rest name no test at all, so nothing in the repository ties them to one.

A named test is evidence only if it fails when the code it covers is broken. Each row below ran green, then a literal from its own `code=` marker was broken in place, then the test ran again, on the box this pass ran on: a red that depends on an optional package being installed is not reproducible by a reader who has not installed it, so a skipped test is not a red. 31 of the 42 go red. 0 stay green with their own code broken and are not evidence for their row. 0 name no code literal to break, and 0 name a test that already fails here. A mutation that breaks the import rather than the behaviour counts as red here and proves less than a failing assertion, so on 12-16 the rows were re-run by hand with the module left parseable: 15 of the 18 fail as assertions; rows 45 and 124 red only at collection because a rename is the only literal they name, and row 63 does not red at all, because its test skips without the mcp SDK installed. The proofs cost 548.7 seconds of test time in total, which is why this command is slow and why the proof is not skipped.

| Row | Test the row names | What breaking its code did |
|---|---|---|
| 2 | tests/test_compact_midturn.py | proven - breaking 'async def compact_midturn(self, msgs: list, win: int) -> list:' in solus/agent.py turned tests/test_compact_midturn.py red |
| 3 | tests/test_burst_redirect.py | proven - breaking 'self.trace("chain_hold", n=len(self._burst))' in solus/agent.py turned tests/test_burst_redirect.py red; breaking 'self._flush_burst(getattr(self.cfg, "chain_hold", 14.0)))' in solus/agent.py turned tests/test_burst_redirect.py red |
| 5 | tests/test_approval_turn.py | uncollectable - 'cap_t = max(5.0, min(120.0, float(getattr(' made tests/test_approval_turn.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 14 | tests/test_fact_dedupe.py | uncollectable - 'def _remember' made tests/test_fact_dedupe.py uncollectable; 'status = "tentative"' made tests/test_fact_dedupe.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 15 | tests/test_fact_dedupe.py | proven - breaking 'def _owner_merge(self, live_row, new_text: str):' in solus/store.py turned tests/test_fact_dedupe.py red |
| 17 | tests/test_fact_dedupe.py | uncollectable - 'async def _auto_remember_call' made tests/test_fact_dedupe.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 18 | tests/test_recall_rank.py, tests/test_recall_by_chat.py, tests/test_recall_lane_share.py, tests/test_recall_pin.py | uncollectable - 'def _rank_recall(self, rows: list, lexical_n: int, limit: int,' made tests/test_recall_rank.py uncollectable; 'def _rank_recall(self, rows: list, lexical_n: int, limit: int,' made tests/test_recall_by_chat.py uncollectable; 'def _rank_recall(self, rows: list, lexical_n: int, limit: int,' made tests/test_recall_lane_share.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 19 | tests/test_day_fact_correction.py | proven - breaking 'def _day_fact_refuse(cls, text: str) -> bool:' in solus/agent.py turned tests/test_day_fact_correction.py red |
| 24 | tests/test_turns_are_redacted.py | proven - breaking 'def redact_text' in solus/store.py turned tests/test_turns_are_redacted.py red |
| 34 | tests/test_resume_no_replay.py, tests/test_resume_refuses_bad_checkpoint.py | proven - breaking 'def check' in solus/checkpoint.py turned tests/test_resume_no_replay.py red; breaking 'def check' in solus/checkpoint.py turned tests/test_resume_refuses_bad_checkpoint.py red |
| 36 | tests/test_worker_verify.py | proven - breaking 'def _verify_kind(fname: str, args: str, files: list) -> str:' in solus/agent.py turned tests/test_worker_verify.py red |
| 39 | tests/test_cron_gate.py | proven - breaking 'async def _run_precheck(self, cmd: str) -> tuple:' in solus/agent.py turned tests/test_cron_gate.py red |
| 41 | tests/test_ops_runs.py | proven - breaking 'CREATE TABLE IF NOT EXISTS schedule_runs' in solus/store.py turned tests/test_ops_runs.py red; breaking 'def schedule_runs' in solus/store.py turned tests/test_ops_runs.py red; breaking "deliver TEXT NOT NULL DEFAULT 'chat'" in solus/store.py turned tests/test_ops_runs.py red |
| 42 | tests/test_cron_manage.py | proven - breaking 'async def _watch_action(self, w: dict, why: str) -> bool:' in solus/agent.py turned tests/test_cron_manage.py red |
| 45 | tests/test_people.py | proven - breaking 'def open_threads' in solus/people.py turned tests/test_people.py red |
| 47 | tests/test_carddisplay.py | proven - breaking 'sanitize_command_for_display' in solus/carddisplay.py turned tests/test_carddisplay.py red |
| 48 | tests/test_risk.py | uncollectable - '_INTERP =' made tests/test_risk.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 50 | tests/test_redact_breadth.py | proven - breaking 'redact_credentials' in solus/redact.py turned tests/test_redact_breadth.py red |
| 51 | tests/test_docs_tools.py | proven - breaking 'def wrap_untrusted(text: str, source: str = "") -> str:' in solus/tools.py turned tests/test_docs_tools.py red; breaking 'def neutralize_untrusted(text: str) -> str:' in solus/tools.py turned tests/test_docs_tools.py red |
| 56 | tests/test_second_factor.py | proven - breaking 'def verify' in solus/secondfactor.py turned tests/test_second_factor.py red |
| 59 | tests/test_tool_egress.py | proven - breaking 'def inspect(name: str, args, cfg=None)' in solus/egress.py turned tests/test_tool_egress.py red |
| 62 | tests/test_count_tools.py | proven - breaking '_fn("weather"' in solus/tools.py turned tests/test_count_tools.py red |
| 63 | tests/test_mcp_oauth.py | uncollectable - 'from mcp.client.auth import OAuthClientProvider' made tests/test_mcp_oauth.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 65 | tests/test_search_chain.py | proven - breaking 'async def chain_search(query: str, cfg: Config) -> tuple[list[str], str]:' in solus/search.py turned tests/test_search_chain.py red |
| 66 | tests/test_search_chain.py | proven - breaking 'async def _web_fetch(args, ctx, app):' in solus/tools.py turned tests/test_search_chain.py red |
| 68 | tests/test_skill_lint.py | proven - breaking 'def why_broken' in solus/skilllint.py turned tests/test_skill_lint.py red |
| 70 | tests/test_phone_control.py | uncollectable - 'the phone did not perform the tap' made tests/test_phone_control.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 71 | tests/test_code_exec.py | proven - breaking 'def language_of' in solus/codeexec.py turned tests/test_code_exec.py red; breaking 'async def _execute_code(args, ctx, app):' in solus/tools.py turned tests/test_code_exec.py red |
| 74 | tests/test_drive_docs_wiring.py | proven - breaking '_fn("mail_search",' in solus/tools.py turned tests/test_drive_docs_wiring.py red; breaking '_fn("drive_read",' in solus/tools.py turned tests/test_drive_docs_wiring.py red; breaking '_fn("docs_read",' in solus/tools.py turned tests/test_drive_docs_wiring.py red |
| 77 | tests/test_kanban_board.py | proven - breaking 'def board' in solus/store.py turned tests/test_kanban_board.py red; breaking '/v1/board' in solus/appapi.py turned tests/test_kanban_board.py red |
| 78 | tests/test_documents_answer.py | uncollectable - 'def answer(store, question: str, claims: list' made tests/test_documents_answer.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 83 | tests/test_learned_pace.py | proven - breaking 'def _learn_429(self, p: Provider) -> None:' in solus/llm.py turned tests/test_learned_pace.py red; breaking 'def _learn_ok(self, p: Provider) -> None:' in solus/llm.py turned tests/test_learned_pace.py red |
| 84 | tests/test_llm_provider.py | uncollectable - 'async def _hedged(self, p1: Provider, p2: Provider, messages: list,' made tests/test_llm_provider.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 92 | tests/test_whatsapp.py | proven - breaking 'def signature_ok' in solus/whatsapp.py turned tests/test_whatsapp.py red |
| 99 | tests/test_ops_doctor.py | uncollectable - 'repairs = repair(probe, cfg_path) if fix else []' made tests/test_ops_doctor.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 101 | tests/test_update_card.py | proven - breaking 'def state' in backend/solus/update.py turned tests/test_update_card.py red; breaking 'cmd == "/update"' in backend/solus/agent.py turned tests/test_update_card.py red |
| 115 | tests/test_vision.py, tests/test_modelcaps.py | proven - breaking 'def _png' in solus/vision.py turned tests/test_vision.py red; breaking 'def vision' in solus/modelcaps.py turned tests/test_modelcaps.py red |
| 116 | tests/test_the_guard_judges_our_own_words.py | proven - breaking 'def _strip_injected(self, reply: str) -> str:' in solus/agent.py turned tests/test_the_guard_judges_our_own_words.py red |
| 120 | tests/test_mail_calendar_wiring.py | proven - breaking 'async def mail_search' in solus/gmail.py turned tests/test_mail_calendar_wiring.py red |
| 122 | tests/test_learned_pace.py | uncollectable - 'async def _hedged(self, p1: Provider, p2: Provider, messages: list,' made tests/test_learned_pace.py uncollectable - a file that does not import is not a test that failed, so this proves nothing |
| 124 | tests/test_dream.py | proven - breaking 'def _quote_ok' in solus/dream.py turned tests/test_dream.py red |
| 129 | tests/test_telegram_rich.py | proven - breaking 'def _structure' in solus/telegram.py turned tests/test_telegram_rich.py red |

## The rows still behind, with a machine-checked gap

0 behind rows carry a `missing=` marker: the token whose appearance would close the gap. The audit checks that the token really is absent, so a row that claims a gap it does not have is caught.

| Row | W | Gap, as a checkable token |
|---|---|---|
| - | - | nothing behind names a checkable token |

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
| 23 | 2 | Tie | a file, symbol, route or test in the tree that implements "Forget that scrubs everything, tombstones, no re-learn" |
| 25 | 1 | Tie | a file, symbol, route or test in the tree that implements "Core memory block (agent-edited profile)" |
| 27 | 2 | Tie | a file, symbol, route or test in the tree that implements "History search over raw messages" |
| 29 | 0 | NullClaw ahead | a file, symbol, route or test in the tree that implements "Pluggable memory providers / graph / vector stores" |
| 31 | 2 | Tie | a file, symbol, route or test in the tree that implements "Background workers via delegate_task (cap, queue, per-task t" |
| 33 | 3 | Tie | a file, symbol, route or test in the tree that implements "Honest report status (DONE/PARTIAL/BLOCKED, code-validated, " |
| 35 | 1 | Tie | a file, symbol, route or test in the tree that implements "Retry a finished task / task_status / list_tasks / stop_task" |
| 37 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Orchestrator-style nested subagents" |
| 40 | 2 | Tie | a file, symbol, route or test in the tree that implements "Missed-slot catch-up, skip-if-overlap, one-shot completion" |
| 43 | 2 | Tie | a file, symbol, route or test in the tree that implements "Heartbeat self-review with quiet hours" |
| 54 | 3 | Tie | a file, symbol, route or test in the tree that implements "Owner identity and pairing" |
| 55 | 1 | Tie | a file, symbol, route or test in the tree that implements "Audit and trace" |
| 57 | 0 | Moltis ahead | a file, symbol, route or test in the tree that implements "Sandboxed extension runtime (WASM tools)" |
| 61 | 2 | Tie | a file, symbol, route or test in the tree that implements "Toolset gating (front sees only what it needs)" |
| 64 | 0 | Hermes ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 67 | 2 | Tie | a file, symbol, route or test in the tree that implements "Documents in and out" |
| 75 | 0 | OpenClaw ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 79 | 0 | goose ahead | nothing: the cell says the capability is absent, and an absent capability needs no marker |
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
| 117 | 1 | Tie | a file, symbol, route or test in the tree that implements "Quiet hours for proactive messages" |
| 118 | 3 | Tie | a file, symbol, route or test in the tree that implements "Crash recovery and supervised restart" |
| 119 | 1 | Tie | a file, symbol, route or test in the tree that implements "Usage report inside chat" |
| 121 | 2 | Tie | a file, symbol, route or test in the tree that implements "Tasks and daily brief" |
| 123 | 2 | Tie | a file, symbol, route or test in the tree that implements "Honest worker reports with checked status" |
| 126 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 127 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Self-update check without model tokens" |
| 128 | 2 | Tie | a file, symbol, route or test in the tree that implements "Web search provider choice" |
| 131 | 3 | NullClaw ahead | a file, symbol, route or test in the tree that implements "Confinement when the sandbox cannot prove itself" |

## Rows whose cell and verdict disagree

| Row | Verdict | The cell says |
|---|---|---|
| 63 | Tie | missing |
| 76 | Tie | none |
| 78 | Tie | missing |
| 130 | Tie | missing |
