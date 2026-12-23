# VISION audit: every rule against the code

**Audited commit:** `f7b7c18fb`, branch `docs/vision-5-continuity-and-design` (the head of the #63-#67 stack). `backend/stick/agent.py` is 48,682 lines there and `backend/tests/` holds 1,099 test files.

**Every count, rule number and line number in this file is as of `f7b7c18fb`, and only of it.** VISION.md is 86 bullets at that commit and 18 bullets on main at `586d5701`, because the fold is not merged: the counts below describe the folded file, and the same rule sits at a different place in the shorter one. The code line numbers are as of `f7b7c18fb` too, and they drift as main moves: re-checked against main at `dbc14afd`, the chain's step tuple is at `12608` (was `12630`) and the delivery bounce at `11916` (was `11919`), while VISION.md's own numbering differs far more because the file is much shorter there. So a reader on main should search for the symbol named beside the number rather than trust the number.

**What this is.** Each bullet in `docs/VISION.md` is checked against the code at that commit: the rule quoted short, whether the code does it, the line that does it, and the test that would go red if the line stopped doing it. A rule is not credited because something adjacent exists.

**How a test counts.** A test is named only where it exercises the rule's own path. Where a mutation in `backend/scripts/canfail_registry.json` proves the test goes red when the guard is broken, that is said. Where no test was found, it says "no test" - that is a gap in the proof, not a pass.

**Counts (at `f7b7c18fb`).** 86 bullets in the file: 5 statements of scope, 73 behaviour rules, 5 "decided not to guard" decisions, 3 "not built yet" items.

| bucket | count |
|---|---|
| rules the code really does | **64** |
| rules it does part of | **6** (07, 09, 22, 32, 43, 63) |
| rules it does not do at all | **3** (27, 44, 78) |
| decisions that still hold | 5 of 5 |
| "not built yet" that are still not built | 2 of 3 (85, 86); **84 is built** |

The five partials and three absences are filed as issues; the stale "not built" entry is filed too.

**Filed from this audit:** #106 (rule 63, nothing streams), #108 (rule 78, never a phone app), #109 (rules 09 and 32, checks narrower than their rules), #112 (rule 22, no scope question for a steer), #113 (rule 44, no decisions ledger), #114 (rule 84, the secure secret form is built), #23 (VISION.md has no claim markers and `docs_truth.py` does not open it), and rule 07's finding as a comment on #44. The fold epic is #42; the audit issue is #2.

## The worst gaps

1. **VISION.md has no guard at all** (issue #23, carried over from the archive's #119 during the rebuild). 86 bullets, zero claim markers, and `docs_truth.py` does not open the file. Every other doc the owner judges solus by is checked; the spec they are all measured against is not.
2. **"Nothing streams" is false** (rule 63). `agent.py:24345` streams model deltas to the app on every ordinary turn, and `tests/test_stream_text_display.py` pins that it does. The chat channel still sends one whole answer, so the rule is half true and stated as whole.
3. **"Never a phone app" is false** (rule 78). The tree ships `android/` (78 files, `MainActivity.kt`, `AgentApi.kt`), `stick/phone.py`, and two open PRs on it. The file also says the app is a front door (rule 02) and that phone control is left out (rule 05): three bullets that cannot all be true.
4. **"A row is done only when its text holds something the ask can use"** (rule 09) is implemented as "not empty and not a bare done". No figure and no completed action are checked; a long paragraph that answers nothing passes.
5. **"An ambiguous steer gets a scope question"** (rule 22) is deliberately not done: `agent.py:16139` folds any steer into the running task and says why ("an extra note in a running task is harmless"). The scope question exists for park and stop, not for a steer.

## Scope statements (5)

| # | statement | status | evidence |
|---|---|---|---|
| 01 | One owner; not a team product | holds | one allowlist, `telegram.py:281-295`; `tests/test_stranger_nothing.py` |
| 02 | Telegram and the app are the front door; WhatsApp built and off | holds | `config.py` flags (`whatsapp_on` default off); `tests/test_whatsapp.py`; app API `appapi.py` |
| 03 | One small VPS, free tiers first, lean | holds | `llm.py:4` provider chain, `config.py:71` `free` flag; `tests/test_light_provider_reached_first.py` |
| 04 | Depth over breadth | not a code rule | a review principle; nothing to implement, no test |
| 05 | Phone and desktop control left out (owner, 19 Dec 2026) | holds as "off by default" | `phone_enabled`/`browser_enabled` default off; `tests/test_capabilities_doc.py`. Contradicted by the shipped Android app - see rule 78 |

## Conversation (9 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 06 | It understands plain messages: side question, correction, new work, stop | done | `agent.py:15923` `_is_steer` (AMEND/NEW judge), `agent.py:16158` `_maybe_steer`, `agent.py:3889` emergency stop | `test_a_keep_that_was_a_steer.py`, `test_a_silent_steer_judge_is_new_work.py`, `test_plain_pause_resume_stop.py` | - |
| 07 | "What can you do?" gets a plain answer in a few lines | **partial** | `prompts.py:42` (prompt rule 19), `prompts.py:120` `capabilities()` | no test | It is a prompt line, not a behaviour: nothing deterministic answers the ask, and a model that ignores rule 19 says nothing. The fix is in flight as PR #72 |
| 08 | It always replies | done | `agent.py:11919` (empty delivery), `agent.py:1051` `_ack_line` | `test_ask_always_answers.py` (36), `test_no_lost_messages.py` | - |
| 09 | A row is done only when its text holds something the ask can use | **partial** | `agent.py:11917-11921` | `test_empty_reply.py` | The condition is emptiness and a bare "done"/"ok": no figure, no completed action and no reason are required, so prose that answers nothing is delivered. Rule 13 exempts long prose on purpose, so the rule is over-broad and should be narrowed to short replies |
| 10 | An empty reply or a bare "done" is bounced once, then replaced by a line saying what stopped it | done | `agent.py:11935-11995` (`empty_bounce` flag, then `empty_delivery` + `_task_last_outcome`) | `test_empty_reply.py`; canfail #59, #97 | - |
| 11 | A run that stopped without a result is spoken for, with its last tool outcome | done | `agent.py:11964-11975` | `test_a_run_that_produced_nothing_is_not_a_success.py` (9) | - |
| 12 | A job's clarifying question is a real answer, delivered as written | done | `agent.py:11919` (any non-empty text is delivered), `agent.py:38600` `take_ask_marker` | `test_a_bare_question_is_not_a_reply.py` | - |
| 13 | Long prose with no figure is not bounced | done | `agent.py:11919` (the bounce branch does not match prose) | `test_empty_reply.py` | - |
| 14 | A message pointing back at a delivered document is answered from it | done | `agent.py:12041` `doc_rows:<tid>`, `agent.py:27429`; `tools.py:5505` → `docanswer.py` | `test_documents_answer.py` (10) | - |

## Delegation (10 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 15 | It splits up work by itself | done | `agent.py:30381` `delegate_task`, worker pool | `test_delegate_dedupe.py` (166), `test_grouped_delegate.py` | - |
| 16 | The conversation never blocks on a job | done | `agent.py:24345` `_chat` on its own task; `agent.py:7561` burst chain | `test_front_answers_while_work_runs.py`, `test_one_ask_one_message_while_it_runs.py` | - |
| 17 | A handoff is acknowledged in words, at once | done | `agent.py:1051` `_ack_line` ("the work is still named") | `test_one_ask_one_reply.py`, `test_ack_delivery.py` | - |
| 18 | Several jobs run at once; status lists them by name | done | `agent.py:30951` `_status_fallback` | `test_gap_in_status.py`, `test_dg3_fixes.py::test_dg3_status_lists_running_and_queued_cleanly` | - |
| 19 | A job's result comes back unasked, one per job | done | `agent.py:2880` `_delivery_sweep`, `agent.py:3389` `_delivery_attempt` | `test_a_finished_job_closes_its_row.py`, `test_one_row_per_send_one_notice_per_failure.py` | - |
| 20 | A stuck or waiting job says so, with the cause | done | `agent.py:26048-26056` (park line naming the wait), `agent.py:1755` `worker_stall` | `test_stall_notice_honest.py` (6), `test_idle_is_not_stuck.py` | - |
| 21 | A message during a job steers that job in the same turn | done | `agent.py:16158` `_maybe_steer`, `agent.py:16139` `_steer` | `test_a_keep_that_was_a_steer.py`, `test_card_steering.py` | - |
| 22 | An ambiguous steer gets a scope question | **partial** | `agent.py:16139-16148` | `test_a_silent_steer_judge_is_new_work.py` | A steer is always folded into the running task and never asks which one; the scope question exists only for park (`agent.py:16175`) and stop |
| 23 | Redirecting stops the old job and starts the new one, both confirmed | done | `agent.py:16158` + cancel lane | `test_burst_redirect.py` (9) | - |
| 24 | A parked job is never described as running; a resumed one says it resumed | done | `agent.py:3952` `_announce_resume`, `agent.py:1726` `_waiting` | `test_resume_announce.py`, `test_approval_resumes_the_task.py` | - |

## Outcomes (3 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 25 | It carries work through to done | done | `agent.py:30768` (closing turn when the loop runs out) | `test_a_loop_cannot_stop_without_a_word.py` (12), `test_short_of_the_ask.py` | - |
| 26 | Usable features first; shell sandbox enforcement never deferred | done | `sandbox.py`, `landlock.py` | `test_sandbox_requirement.py`, `test_landlock_wall.py`, `test_confinement_report.py` | - |
| 27 | It is judged by behaviour, not architecture | **absent** | none | no test | This is a review principle, not a behaviour the code can hold. Nothing in the tree implements or checks it; the board (`docs/COMPARISON.md`) is the only place it acts |

## Memory (5 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 28 | It decides what to keep, summarise, recall or forget itself | done | `compact.py`, `dream.py`, `store.py` recall lanes | `test_compact_midturn.py`, `test_dream.py` | - |
| 29 | Two statements with different numbers are a correction only with a quantity word or a currency/unit | done | `store.py:1605` (the plain-number rule), `store.py:1313` `_currency_only_diff`, `store.py:2013` `_comparable_values` | `test_fact_dedupe.py` (27), `test_c2_regress.py`, `test_reworded_repeat_and_cued_change.py` | - |
| 30 | The safe side is the default: a duplicate beats silently retiring a fact | done | `store.py:4899-4903`, supersede returning `None` on doubt | `test_fact_dedupe.py`, `test_supersede_candidates.py` | - |
| 31 | An undated standing fact carrying money, quantity or obligation is marked standing, not pinned | done | `store.py:1977` `_standing_fact`, column at `store.py:464`, written at `store.py:5085`, read at `store.py:6363` | `test_memory_standing.py::test_a_standing_fact_is_not_pinned`, `::test_money_and_obligations_are_standing_and_arrangements_are_not` | - |
| 32 | The memory floor refuses an instruction, world small talk, a tag question and a conditional instruction | **partial** | `store.py:110` `_INJECTION_PATTERNS`, `store.py:4777`; `agent.py:14885` `_auto_remember` | `test_fact_dedupe.py` (27); no test found for the four floor categories | Instruction-shaped text is refused only on non-owner paths, and a question never writes; "small talk about the world" and "a conditional instruction" are not refused anywhere |

## Grounding (14 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 33 | It is honest about what it checked | done | `verify.py` (claims vs the run's audit rows) | `test_an_answer_cannot_claim_a_check_it_did_not_do.py`, `test_a_reason_only_if_we_checked.py` | - |
| 34 | One chain checks every reply, front or delegated | done | `agent.py:12562` `_evidence_chain` ("One chain, three paths") | `test_sources_footer.py`; front path in `test_a_front_sentence_needs_a_row_in_this_turn.py` | - |
| 35 | The order of those checks is a rule | done | `agent.py:12630-12665` (ordered steps, each ordering decision commented) | no test | Nothing asserts the order; a later step re-adding what an earlier one withdrew would not be caught |
| 36 | A sentence crediting an unusable fetch is removed and the address named | done | `agent.py:12650` `unread_pages` → `_back_unread_pages` | `test_unreadable_deliverable_is_not_grounded.py`, `test_short_of_the_ask.py` | - |
| 37 | A refusal is composed from the value that was tested | done | `tools.py:1861` `deny_reason` returns the pattern; `agent.py:38662` `_reject_line` | `test_tool_results_say_why_not_what.py`, `test_sentences_say_why_not_what.py` | - |
| 38 | A marker sentence is composed from this turn's record | done | `agent.py:12575-12610` (the guard context is built from the record) | `test_a_front_sentence_needs_a_row_in_this_turn.py` (13) | - |
| 39 | A page with content beats any stored copy; a marker cannot survive a successful fetch | done | `_back_unheld_sources` in the chain | `test_web_cache_rescue.py` (22) | - |
| 40 | A delegated answer carries no "I checked" marker | done | `agent.py:12604` `"when": ... if where != "front"` | no test | No test pins the delegated-path wording specifically |
| 41 | A stored copy whose origin cannot answer is not evidence | done | `_back_unheld_sources`, `sources.py` ledger | `test_short_of_the_ask.py`, `test_web_cache_rescue.py` | - |
| 42 | Research is what was read, one pick, why, and the sources | done | `sources.py:1` (the footer is built in code) | `test_sources_footer.py` (11), `test_research_claims.py` | - |
| 43 | A vague or typo-heavy order is acted on at its likeliest reading, named | **partial** | `agent.py:16401` (a file he watched being made is the likeliest referent), `agent.py:17152` ("Did you mean ...") | `test_ask_first_referent.py` (11) | The likeliest-reading machinery covers a *referent* (which file, which item), not a vague order: for an unclear ask the product asks which one (`agent.py:16804`) and names no reading of its own |
| 44 | A decision is kept as a ledger entry | **absent** | none | no test | There is no decisions ledger: the store has no decisions table, and the only decisions recorded are approval answers (`consent.py`) |
| 45 | A result word prints only inside the branch that knows it happened | done | the six claim kinds, guarded in the chain and the delivery funnel | `test_the_receipt_line_claims_only_what_the_run_did.py`, `test_a_lost_write_is_not_reported_as_saved.py`, `test_a_send_that_failed_is_not_recorded_as_sent.py` | - |
| 46 | A tentative fact reaching a prompt by another route does not set the trust mark | done | `store.py` trust column + `_TRUST_OF` (`store.py:4754`) | `test_memory_trust.py` (7) | - |

## Doing (22 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 47 | Upkeep happens on its own | done | `compact.py`, `dream.py`, `backupcheck.py`, `heartbeat.py` | `test_compact_midturn.py`, `test_dream.py`, `test_backupcheck.py`, `test_heartbeat.py` | - |
| 48 | Stop and pause are caught instantly, before any model call | done | `agent.py:3889` emergency stop, `_PARK_REQ` at `agent.py:16162` | `test_plain_pause_resume_stop.py` (7), `test_stop_is_a_real_stop.py` | - |
| 49 | Everything else is automatic too | done | `llm.py:4` chain, retries and failover; `tools.py` tool choice | `test_llm_provider.py`, `test_provider_rotation.py` | - |
| 50 | It pauses new work before the box runs out of memory, says so once, names what is held | done | `mempressure.py` (holds work before the limit) | `test_mempressure.py` (9) | - |
| 51 | The limit is the box's own, and the line names where it came from | done | `mempressure.py:1-20` (RLIMIT_AS, then cgroup `memory.max`, then `MemTotal`) | `test_mempressure.py` | - |
| 52 | A tool can be switched off by name or glob, and the refusal names the pattern | done | `tools.py:1852` `set_deny_policy`, `tools.py:1861` `deny_reason` | `test_tool_policy_deny.py::test_run_tool_says_which_pattern_refused_it` | - |
| 53 | A deny list only takes capability away; no allow list | done | `tools.py:1836` (deny only, and why) | `test_tool_policy_deny.py` (13); canfail #25, #102 | - |
| 54 | Each job writes in its own folder | done | `worktree.py`, per-task scratch | `test_worker_scratch.py` (11, cites this rule), `test_worktree_isolation.py` | - |
| 55 | A file keeps the name it has on disk | done | file delivery naming | `test_name_kept.py` (2), `test_file_delivery.py` | - |
| 56 | A file message carries its own text; documents one per message, photos as an album, a zip only when asked | done | delivery funnel | `test_media_delivery.py`, `test_file_delivery.py`, `test_photos_as_sent.py` | - |
| 57 | Nothing outside the working folder is sent; no path reaches a spoken line | done | `tools.py:2229` path jail, `tools.py:3966` | `test_deny_paths.py`, `test_sandbox_escape.py` | - |
| 58 | A file that cannot be sent says why; a failed delivery is never recorded as delivered | done | `agent.py:3389` `_delivery_attempt`, set-aside path | `test_a_delivery_that_cannot_be_said_is_set_aside.py`, `test_a_send_that_failed_is_not_recorded_as_sent.py` | - |
| 59 | A keep-going loop runs until told to stop, and leaves a checkpoint | done | `checkpoint.py`, `bgjob.py` | `test_resume_no_replay.py`, `test_a_loop_cannot_stop_without_a_word.py` | - |
| 60 | A standing rule is stated once, then applied without asking | done | `store.py:659` `action_key` rules table | `test_standing_rules.py` (9), `test_standing_from_card.py` | - |
| 61 | It touches only what was named | done | edit path | `test_edit_preserves_the_rest.py` (2) | - |
| 62 | A cap, quota or reset time is stated with its date | done | `budget.py`, `usage.py` | `test_cost17.py::test_warning_sent_once_per_state_and_on_change`, `test_the_cap_says_what_happened.py` | - |
| 63 | Nothing streams: only the final text is ever sent | **partial** | `agent.py:24345-24348` `_chat(_stream_app=True)` streams deltas to the app; the chat channel sends one answer | `test_stream_text_display.py` pins the streaming, so the test proves the opposite of the rule | The rule is true of the chat and false of the app, and the file states it as universal |
| 64 | A provider in a cooldown is skipped until it ends | done | `llm.py:4`, `llm.py:847` state, `llm.py:912` | `test_cooling_keeps_its_reason.py`; canfail #69, #111 | - |
| 65 | The same tool call twice in one job returns "already ran" | done | `agent.py:34130` | no test found for this guard (`test_delegate_dedupe.py` pins ask-level dedupe, not the call-level one) | - |
| 66 | A job that runs out of steps writes its final report | done | `agent.py:30768` | `test_short_of_the_ask.py`, `test_a_tool_with_no_bound_ends_the_step.py` | - |
| 67 | It costs nothing to run: free first, keys from the vault, never in code, logs or chat | done | `config.py:71` `free`, `providerenv.py`, `redact.py` | `test_light_provider_reached_first.py`, `test_secrets_boundary.py`, `test_netpolicy_secrets.py` | - |
| 68 | Nothing regresses; a pre-existing failure is named | done | `scripts/regress_gate.py`, `tests/ci_known_red.txt` | `test_regress_gate.py`, `test_regression_receipts.py` | - |

## Trust (10 rules)

| # | rule | status | code | test | missing |
|---|---|---|---|---|---|
| 69 | It asks only when the choice is really the owner's | done | approval cards, `agent.py:5253` | `test_approval_matrix.py` (13) | - |
| 70 | Destructive actions confirm with a button | done | `consent.py`, `agent.py:5521` | `test_approval_flow.py` (15), `test_update_card.py`, `test_restore_command.py` | - |
| 71 | Setup is a first-run conversation | done | `pairing.py`, first-run flow | `test_first_run.py` (9), `test_pairing.py` (16) | - |
| 72 | A missing access is reported precisely | done | confinement report | `test_confinement_report.py` (18), `test_a_blocked_report_is_never_silent.py` (5) | - |
| 73 | A blocked job resumes as soon as the access is granted | done | approval resume path | `test_approval_resumes_the_task.py::test_the_task_finishes_after_the_owners_tap` | - |
| 74 | One job locked out does not stop the others | done | independent asyncio tasks, per-task worker slot | no test found that pins this specific claim | - |
| 75 | Secrets are redacted everywhere | done | `redact.py` (1115 lines) | `test_redact_breadth.py` (8), `test_secrets_boundary.py` (8); canfail #107 | - |
| 76 | The owner's word wins over any record, and the record is still checked | done | owner trust over rows (`store.py:4754`), supersede by his words | `test_recall_correction_first.py`, `test_memory_trust.py` | - |
| 77 | Only the allowed users get answers | done | `telegram.py:897` | `test_stranger_nothing.py`, `test_tg_allowed_updates.py` | - |
| 78 | It is chat only: one VPS and Telegram, never a phone app | **absent** | contradicted: `android/` (78 files), `stick/phone.py`, `appapi.py`, PRs #93/#94 | `test_android_compiles.py` pins the app | A phone app is in the tree and under active work; the rule says there never is one |

## Decided not to guard (5 decisions, all still hold)

| # | decision | still holds | evidence |
|---|---|---|---|
| 79 | A silent schedule that produces a promise stays silent | yes | `agent.py:11480-11491` (a silent schedule's result is in its run history, `said=False`) |
| 80 | A job finishing with a clarifying question is delivered as written | yes | same path as rule 12, `agent.py:11919` |
| 81 | Long prose with no figure is not bounced | yes | same path as rule 13 |
| 82 | Asking which of several running jobs to stop is legitimate | yes | `agent.py:16175` ("Which one should I park"), `test_dg_fixes.py::test_bare_stop_with_two_running_asks_which` |
| 83 | A follow-up about a delivered document needs no second check | yes | `doc_rows:<tid>` + `docanswer.answer`, `tools.py:5505` |

## Not built yet (3 items)

| # | item | state | evidence |
|---|---|---|---|
| 84 | A secret is asked for through a secure form, its own message, one link per login | **built - the doc is stale** | `agent.py:5525` `request_secret_link`, called from `tools.py:12197`; `consent.py` (one-time secret-entry links); `tests/test_secret_link_needs_a_public_origin.py` |
| 85 | A job needing a power its role lacks produces its part and hands off | not built | no roles exist in solus; no code, no test |
| 86 | When a shared key is exhausted, the report names the key, what each job loses, the reset time and the fallback | not built | the only line is "All my models are rate-limited right now" (`agent.py:26052`); `llm.py:3743` parses the reset but nothing composes a report from it |

## Checks that cannot fail, and checks that pass because they found nothing

- **VISION.md has no claim markers and is outside `docs_truth.py`'s `DOCS` list** (`backend/scripts/docs_truth.py:58`). The checker's own header says why that matters: an unlisted doc makes coverage "read as complete when it is not". Filed as issue #23 (the archive's #119, renumbered by the rebuild).
- **`test_stream_text_display.py` is a real test proving the opposite of rule 63.** It is not vacuous; the rule is wrong.
- **Rules with no test at all:** 27, 35, 40, 44, 65, 74. For 35 and 40 the code exists and the test does not; for 27 and 44 neither exists.
- **`tests/test_pdf_gate.py` is parked** (`docs/REGRESSIONS.md` header: taken off the trunk in `22056b65`), so rows citing it are parked rather than green. None of them carry a VISION rule.
- **Mutation coverage:** `backend/scripts/canfail_registry.json` holds 138 mutations, each with the test that goes red when the guard is broken. Only about a dozen of them land on a VISION rule; the rest of the 64 "done" rows rest on the named test, not on a mutation proof.

## What this audit does not establish

- It does not run the suite. Every "test" column names the test that exercises the rule; whether the suite is green at this commit was not measured here.
- It reads the code at one commit. The five partials and three absences are true of `f7b7c18fb`; two of them (07, 09) have work in flight.
- Where a rule is about how a sentence reads, the evidence is the guard that shapes it plus the test that pins the shape, not a sample of live replies.
