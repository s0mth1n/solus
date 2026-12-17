# The score, audited against the merged tree

Generated. Do not hand-edit: every figure below is printed by `backend/scripts/score_audit.py`, which refuses to write this file if the numbers in it do not close.

Computed at `411f755acaedc48ded800a673c0008d625ca2746`. Recompute at that commit and these figures must match; if they do not, this file describes a different tree. That commit may be behind `main`: the stamp says which tree these figures describe, not that it is the newest one.

**Every row below was proved or found wanting on this run.** The figures are an audit of the commit above: each row's claim was resolved against the tree and each named test was run, and the audited number is the one that counts only what the tree backs.

## What the number is

At `411f755acaedc48ded800a673c0008d625ca2746`: **123.5** points over **106** scored rows carrying weight 224, which is **55.1** out of 100 (100 x 123.5 / 224). Solus ahead 11, tie 94, another agent ahead 1.

At `411f755acaedc48ded800a673c0008d625ca2746`: **Audited: 121.5 points, 54.2 out of 100.** The figure above counts every row's own verdict; this one counts only what the tree backs. 2 row(s) differ (23, 43), and each is named with its reason in the table below.

The points are the count that matters: a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none. The percentage is derived from them, and it moves when the rows being counted move even if no point does.

Reproduce the figures above, at the commit they are stamped with, with:

    cd backend && python3 scripts/score_audit.py

Run on any other tree, that same command answers a different question and prints a different number, and its output says which mode it ran in. A run with `--no-tests --no-prove` resolves markers and states only: it is not an audit, because a resolve-only pass proves nothing, so its figure is not comparable to the audited one here. A test-only change provably moves nothing either: the same machinery run on a tree and on that tree plus a test branch prints an identical line.

The run that wrote this file resolved every row's claim against the tree, checked every "this is missing" claim for the absence it asserts, and ran the test a row names, one file at a time. The audited number from that run, which counts a row as not there when its code is not on the tree, was **54.2** over 106 rows carrying weight 224.

When the audited number and the published number disagree, that is a finding and not a rounding: a row claims something this tree does not have, or a test it names fails here. Each such row is listed under "Verdicts that moved" with the reason the resolver gave, and it is fixed by changing the row or the tree, never by editing the figure.

## The arithmetic

- 106 scored rows, total weight 224, points 123.5 (a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none).
- 55.1 = 100 x 123.5 / 224.
- The row count moves only when a row's weight or verdict moves. Rows 11, 87, 102 and 112 went to weight 0 in eca2df45: the count is 104 rather than 108 and the figure 45.5 rather than 44.7, with the points unchanged at 101.5. That is a re-score, not this audit's fix: the fix changes no row and no count. Commit 371ab375's message says the old audit produced the 104-row count, and it did not.
- 0 behind rows carry a `missing=` marker, weight 0. Closing every one of them to a tie would add +0.0 points, from 55.1 to 55.1.

## Verdicts that moved, and what each rests on

| Row | Feature | W | Was | Is | Why |
|---|---|---|---|---|---|
| 23 | Forget that scrubs everything, tombstones, no re-learn | 2 | Tie | not in integ | tests/test_core.py fails here: FAILED tests/test_core.py::test_generic_ack_suppressed_after_delegate - Asser... / FAILED tests/test_core.py::test_send_retries_and_never_raises - assert (None ... / 5 failed, 157 passed, 1 warning in 152.38s (0:02:32) |
| 43 | Heartbeat self-review with quiet hours | 2 | Tie | not in integ | tests/test_core.py fails here: FAILED tests/test_core.py::test_generic_ack_suppressed_after_delegate - Asser... / FAILED tests/test_core.py::test_send_retries_and_never_raises - assert (None ... / 5 failed, 157 passed, 1 warning in 152.38s (0:02:32) |

## What each row's named test actually proves

50 rows carry a claim marker; 38 of them name a test. The rest name no test at all, so nothing in the repository ties them to one.

A named test is evidence only if it fails when the code it covers is broken. Each row below ran green, then a literal from its own `code=` marker was broken in place, then the test ran again, on the box this pass ran on: a red that depends on an optional package being installed is not reproducible by a reader who has not installed it, so a skipped test is not a red. 37 of the 38 go red. 0 stay green with their own code broken and are not evidence for their row. 0 name no code literal to break, and 0 name a test that already fails here. 1 red only where every test the row names actually ran: a skipped test is not evidence either way, so those rows carry their counts and are not called proven here. 0 could not be broken without breaking the module's import, which is not proof either way, and the table below names each one and says what the break did. The proofs cost 668.8 seconds of test time in total, which is why this command is slow and why the proof is not skipped.

| Row | Test the row names | What breaking its code did |
|---|---|---|
| 3 | tests/test_burst_redirect.py | proven - breaking 'self.trace("chain_hold", n=len(self._burst))' in solus/agent.py turned tests/test_burst_redirect.py red; breaking 'self._flush_burst(getattr(self.cfg, "chain_hold", 14.0)))' in solus/agent.py turned tests/test_burst_redirect.py red |
| 5 | tests/test_approval_turn.py | proven - breaking 'async def _front_turn_body(' in solus/agent.py turned tests/test_approval_turn.py red |
| 14 | tests/test_fact_dedupe.py | proven - breaking 'def _remember' in solus/store.py turned tests/test_fact_dedupe.py red; breaking 'status = "tentative"' in solus/store.py turned tests/test_fact_dedupe.py red |
| 17 | tests/test_fact_dedupe.py | proven - breaking 'async def _auto_remember_call' in solus/agent.py turned tests/test_fact_dedupe.py red |
| 19 | tests/test_day_fact_correction.py | proven - breaking 'def _day_fact_refuse(cls, text: str) -> bool:' in solus/agent.py turned tests/test_day_fact_correction.py red |
| 24 | tests/test_turns_are_redacted.py | proven - breaking 'def redact_text' in solus/store.py turned tests/test_turns_are_redacted.py red |
| 34 | tests/test_resume_no_replay.py, tests/test_resume_refuses_bad_checkpoint.py | proven - breaking 'def check' in solus/checkpoint.py turned tests/test_resume_no_replay.py red; breaking 'def check' in solus/checkpoint.py turned tests/test_resume_refuses_bad_checkpoint.py red |
| 36 | tests/test_worker_verify.py | proven - breaking 'def _verify_kind(fname: str, args: str, files: list) -> str:' in solus/agent.py turned tests/test_worker_verify.py red |
| 38 | tests/test_reminder_parity_marker.py | proven - breaking 'rid = ctx.store.reminder_add(_now_app + minutes * 60, args["text"][:300],' in solus/tools.py turned tests/test_reminder_parity_marker.py red; breaking 'if _det_when and _is_a_reminder_request(user_content):' in solus/agent.py turned tests/test_reminder_parity_marker.py red |
| 39 | tests/test_cron_gate.py | proven - breaking 'async def _run_precheck(self, cmd: str) -> tuple:' in solus/agent.py turned tests/test_cron_gate.py red |
| 41 | tests/test_ops_runs.py | proven - breaking 'def schedule_runs' in solus/store.py turned tests/test_ops_runs.py red; breaking "deliver TEXT NOT NULL DEFAULT 'chat'" in solus/store.py turned tests/test_ops_runs.py red |
| 42 | tests/test_cron_manage.py | proven - breaking 'async def _watch_action(self, w: dict, why: str) -> bool:' in solus/agent.py turned tests/test_cron_manage.py red |
| 45 | tests/test_people.py | proven - breaking 'def open_threads' in solus/people.py turned tests/test_people.py red |
| 47 | tests/test_carddisplay.py | proven - breaking 'sanitize_command_for_display' in solus/carddisplay.py turned tests/test_carddisplay.py red |
| 48 | tests/test_risk.py, tests/test_row48_shell_resolver.py | proven - breaking 'def canonical(cmd: str) -> tuple[str, str]:' in solus/shellresolve.py turned tests/test_risk.py red; breaking 'def canonical(cmd: str) -> tuple[str, str]:' in solus/shellresolve.py turned tests/test_row48_shell_resolver.py red; breaking 'def script_operand(arguments, basename: str = ""' in solus/shellresolve.py turned tests/test_risk.py red |
| 50 | tests/test_redact_breadth.py | proven - breaking 'redact_credentials' in solus/redact.py turned tests/test_redact_breadth.py red |
| 56 | tests/test_second_factor.py, tests/test_enrolment_walk.py | proven - breaking 'def verify' in solus/secondfactor.py turned tests/test_second_factor.py red; breaking 'def verify' in solus/secondfactor.py turned tests/test_enrolment_walk.py red; breaking 'def _may_grant' in solus/agent.py turned tests/test_second_factor.py red |
| 59 | tests/test_tool_egress.py | proven - breaking 'def inspect(name: str, args, cfg=None)' in solus/egress.py turned tests/test_tool_egress.py red |
| 63 | tests/test_mcp_oauth.py | skipped - 10 of the tests this row names skipped on this box (5 passed, 10 skipped), so a green here is not evidence and a red here may be a test that never ran; breaking 'def take_code(server: str, code: str) -> bool:' in solus/mcp_auth.py did turn tests/test_mcp_oauth.py red |
| 65 | tests/test_search_chain.py | proven - breaking 'async def chain_search(query: str, cfg: Config) -> tuple[list[str], str]:' in solus/search.py turned tests/test_search_chain.py red |
| 66 | tests/test_search_chain.py | proven - breaking 'async def _web_fetch(args, ctx, app):' in solus/tools.py turned tests/test_search_chain.py red |
| 68 | tests/test_skill_lint.py | proven - breaking 'def why_broken' in solus/skilllint.py turned tests/test_skill_lint.py red |
| 70 | tests/test_phone_control.py | proven - breaking 'def needs_owner' in solus/phone.py turned tests/test_phone_control.py red; breaking 'def _awake_tick' in solus/phone.py turned tests/test_phone_control.py red |
| 71 | tests/test_code_exec.py | proven - breaking 'def language_of' in solus/codeexec.py turned tests/test_code_exec.py red; breaking 'async def _execute_code(args, ctx, app):' in solus/tools.py turned tests/test_code_exec.py red |
| 74 | tests/test_drive_docs_wiring.py | proven - breaking '_fn("mail_search",' in solus/tools.py turned tests/test_drive_docs_wiring.py red; breaking '_fn("drive_read",' in solus/tools.py turned tests/test_drive_docs_wiring.py red; breaking '_fn("docs_read",' in solus/tools.py turned tests/test_drive_docs_wiring.py red |
| 77 | tests/test_kanban_board.py | proven - breaking 'def board' in solus/store.py turned tests/test_kanban_board.py red; breaking '/v1/board' in solus/appapi.py turned tests/test_kanban_board.py red |
| 78 | tests/test_documents_answer.py | proven - breaking 'cite' in solus/docindex.py turned tests/test_documents_answer.py red; breaking 'def answer(store, question: str, claims: list' in solus/docanswer.py turned tests/test_documents_answer.py red |
| 83 | tests/test_learned_pace.py | proven - breaking 'def _learn_429(self, p: Provider) -> None:' in solus/llm.py turned tests/test_learned_pace.py red; breaking 'def _learn_ok(self, p: Provider) -> None:' in solus/llm.py turned tests/test_learned_pace.py red |
| 84 | tests/test_llm_provider.py | proven - breaking 'async def _hedged(self, p1: Provider, p2: Provider, messages: list,' in solus/llm.py turned tests/test_llm_provider.py red |
| 99 | tests/test_ops_doctor.py | proven - breaking 'repairs = repair(probe, cfg_path) if fix else []' in solus/doctor.py turned tests/test_ops_doctor.py red |
| 101 | tests/test_update_card.py | proven - breaking 'def state' in backend/solus/update.py turned tests/test_update_card.py red; breaking 'cmd == "/update"' in backend/solus/agent.py turned tests/test_update_card.py red |
| 115 | tests/test_vision.py, tests/test_modelcaps.py | proven - breaking 'def _png' in solus/vision.py turned tests/test_vision.py red; breaking 'def vision' in solus/modelcaps.py turned tests/test_modelcaps.py red |
| 116 | tests/test_the_guard_judges_our_own_words.py | proven - breaking 'def _strip_injected(self, reply: str) -> str:' in solus/agent.py turned tests/test_the_guard_judges_our_own_words.py red |
| 117 | tests/test_quiet_hours_are_his_clock.py | proven - breaking 'def in_quiet_hours(hour: int, start: int, end: int) -> bool:' in solus/heartbeat.py turned tests/test_quiet_hours_are_his_clock.py red |
| 120 | tests/test_mail_calendar_wiring.py | proven - breaking 'async def mail_search' in solus/gmail.py turned tests/test_mail_calendar_wiring.py red |
| 122 | tests/test_learned_pace.py | proven - breaking 'def _learn_429(self, p: Provider) -> None:' in solus/llm.py turned tests/test_learned_pace.py red |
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
| 25 | 1 | Tie | a file, symbol, route or test in the tree that implements "Core memory block (agent-edited profile)" |
| 27 | 2 | Tie | a file, symbol, route or test in the tree that implements "History search over raw messages" |
| 29 | 0 | NullClaw ahead | a file, symbol, route or test in the tree that implements "Pluggable memory providers / graph / vector stores" |
| 31 | 2 | Tie | a file, symbol, route or test in the tree that implements "Background workers via delegate_task (cap, queue, per-task t" |
| 33 | 3 | Tie | a file, symbol, route or test in the tree that implements "Honest report status (DONE/PARTIAL/BLOCKED, code-validated, " |
| 35 | 1 | Tie | a file, symbol, route or test in the tree that implements "Retry a finished task / task_status / list_tasks / stop_task" |
| 37 | 0 | Hermes ahead | a file, symbol, route or test in the tree that implements "Orchestrator-style nested subagents" |
| 40 | 2 | Tie | a file, symbol, route or test in the tree that implements "Missed-slot catch-up, skip-if-overlap, one-shot completion" |
| 51 | 2 | Hermes ahead | a file, symbol, route or test in the tree that implements "Injection detection (pattern scanner over untrusted content)" |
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
| 118 | 3 | Tie | a file, symbol, route or test in the tree that implements "Crash recovery and supervised restart" |
| 119 | 1 | Tie | a file, symbol, route or test in the tree that implements "Usage report inside chat" |
| 123 | 2 | Tie | a file, symbol, route or test in the tree that implements "Honest worker reports with checked status" |
| 126 | 0 | Not comparable | nothing: the cell says the capability is absent, and an absent capability needs no marker |
| 127 | 0 | Not comparable | a file, symbol, route or test in the tree that implements "Self-update check without model tokens" |
| 128 | 2 | Tie | a file, symbol, route or test in the tree that implements "Web search provider choice" |
| 131 | 3 | Tie | a file, symbol, route or test in the tree that implements "Confinement when the sandbox cannot prove itself" |
| 132 | 1 | Tie | a file, symbol, route or test in the tree that implements "Untrusted-content wrapping (content cannot escape its block)" |

## Rows whose cell and verdict disagree

| Row | Verdict | The cell says |
|---|---|---|
| 132 | Tie | none |
| 63 | Tie | missing |
| 76 | Tie | none |
| 78 | Tie | missing |
| 117 | Tie | missing |
| 130 | Tie | missing |
