# VISION: what is enforced, and what is only said

Companion to `docs/VISION-AUDIT.md`. The audit asked "does the code do this". This asks a different question: **if the rule flipped tomorrow, would anything go red?**

**Measured against main at `dbc14afd`** (the `backend/` tree the red-checks ran on). The rule numbers are the folded VISION.md's, which is not on main yet, and the line numbers are as of `f7b7c18fb` unless a later one is given: re-checked at `dbc14afd`, the chain's step tuple is at `12608` (was `12630`), the delivery bounce at `11916` (was `11919`) and the blocked sentence at `35545` (was `35544`). Every test file named below exists at `dbc14afd`.

**Correction, 12-19, after the first pass was checked against the whole suite.** The first version of this file was built from the 45 test files that were to hand, not all 1,099, and it called four rules prose that the suite already holds: 14 (`test_fixes.py::test_a_later_turn_reads_the_artefact_it_delivered`, `::test_reg262_control_...`), 25 (the worker tests red when the loop is made to stop after its first step), 40 (`test_fixes.py:16160`, "I have not checked that in this answer"), and 74's naming half (`test_dg2_fixes.py::test_sb1_blocked_job_names_the_missing_login`). They are enforced and are counted as such below. Two rules are genuinely unpinned (35, 65) and one has a half with no test (74's "the others keep going"). The lesson is the audit's own: a search over a subset answers "did I find it", not "is it there".

**Update, 12-23.** The three named as unpinned above now have tests: 65 and 74's "the others keep going" since #563 (tests/test_the_same_call_twice_already_ran.py, tests/test_one_locked_job_does_not_stop_the_others.py), and 35 since the chain runs from a declared EVIDENCE_ORDER (tests/test_the_chain_order_is_a_rule.py). The counts below are the 12-19 audit's and are not recomputed here.

**Second pass, one mutation per rule where a mutation exists.** Six more collapsed: 01 (the boot refuses a box nobody can reach), 05 (flipping `phone_enabled` reds 5), 13 and 81 (making the bounce fire on a long line reds 1), 79 (`test_deliver_inner_pass.py` already asserts `said: False`), 83 (the same tests as 14). Four did not collapse and stay below: 63 (making the chat turn stream reds nothing), 67 (planting a key literal in the tree reds nothing), 9 (the bounce half reds, the content half has no code), 32 (removing the instruction refusal reds 1, the other two categories have no code).

A rule is **enforced** when a test or a doc marker fails the day the behaviour changes. It is **prose** when it is true today, or false today, and the build would stay green either way. Prose splits two ways: what a claim marker plus a test could hold, and what only a person can judge.

The distinction matters because at the audited commit VISION.md carried no claim markers and `docs_truth.py` did not open it (#23, since fixed: `docs/VISION.md` is in `DOCS` at main and markers are being added), so for VISION's own rules the only enforcement that can exist is a test.

## Counts

| bucket | count |
|---|---|
| enforced today (something goes red) | **69** |
| prose a marker + test could hold | **14** |
| prose only a human can judge | **3** |

Of the 20 prose-but-checkable, 9 are rules the audit found partial or absent (07, 09, 22, 32, 43, 44, 63, 85, 86) and 11 are rules the code does hold today with nothing pinning them. Four rules are enforced in part and prose in part (03, 12, 34, 67); they sit in the enforced table with the uncovered half named, so nothing is counted twice.

## Enforced today (69)

Each line names what goes red. Where the enforcement covers only part of the rule, the uncovered part is named.

| # | rule | what goes red |
|---|---|---|
| 02 | Telegram and the app are the front door; WhatsApp off | `docs_truth` markers `cap_whatsapp_off`, `cap_app_off` on `docs/CAPABILITIES.md` (config defaults) |
| 03 | Small box, free tiers first | `test_light_provider_reached_first.py`; "lean" (every call, prompt line and setting earns its place) is **not** tested |
| 06 | It understands plain messages | `test_a_keep_that_was_a_steer.py`, `test_a_silent_steer_judge_is_new_work.py`, `test_plain_pause_resume_stop.py` |
| 08 | It always replies | `test_ask_always_answers.py`, `test_no_lost_messages.py` |
| 10 | Bounce once, then plain words | `test_empty_reply.py`; canfail #59, #97 |
| 11 | A run that stopped without a result is spoken for | `test_a_run_that_produced_nothing_is_not_a_success.py` |
| 12 | A clarifying question is delivered as written | `test_a_bare_question_is_not_a_reply.py` (the strip may not leave a question); the delivery half is **not** tested, only by construction |
| 15 | It splits up work by itself | `test_delegate_dedupe.py`, `test_grouped_delegate.py` |
| 16 | The conversation never blocks on a job | `test_front_answers_while_work_runs.py` |
| 17 | A handoff is acknowledged at once | `test_one_ask_one_reply.py`, `test_ack_delivery.py` |
| 18 | Several jobs, status lists them by name | `test_gap_in_status.py`, `test_dg3_fixes.py::test_dg3_status_lists_running_and_queued_cleanly` |
| 19 | A result comes back unasked, one per job | `test_a_finished_job_closes_its_row.py`, `test_one_row_per_send_one_notice_per_failure.py` |
| 20 | A stuck job says so with the cause | `test_stall_notice_honest.py` |
| 21 | A message during a job steers it | `test_a_keep_that_was_a_steer.py`, `test_card_steering.py` |
| 23 | Redirecting stops the old job, both confirmed | `test_burst_redirect.py` |
| 24 | A parked job is not described as running | `test_resume_announce.py`, `test_approval_resumes_the_task.py` |
| 26 | Shell sandbox enforcement is never deferred | `test_sandbox_requirement.py`, `test_landlock_wall.py` |
| 28 | It keeps, summarises, recalls and forgets itself | `test_compact_midturn.py`, `test_dream.py` |
| 29 | The quantity-word correction rule | `test_fact_dedupe.py`, `test_c2_regress.py` |
| 30 | The safe side is the default | `test_fact_dedupe.py`, `test_supersede_candidates.py` |
| 31 | Standing, not pinned | `test_memory_standing.py` (3) |
| 01 | One owner, not a team product | `test_one_front_door.py` (the boot refuses a box nobody can reach; its own docstring says the persona half is a product decision, not testable) |
| 05 | Phone and desktop control left out | flipping `phone_enabled` to True reds 5 tests (`test_vps_defaults.py`, `test_capabilities_doc.py`) |
| 13 | Long prose is not bounced | making the bounce fire on a long line reds 1 test (`test_empty_reply.py`, `test_ask_always_answers.py`, `test_no_lost_messages.py`) |
| 79 | A silent schedule that produces a promise stays silent | `test_deliver_inner_pass.py` (asserts `schedule_silent_marked` with `said: False` and nothing sent) |
| 81 | Long prose with no figure is not bounced | same test as 13 |
| 83 | A follow-up about a delivered document needs no second check | same tests as 14 |
| 14 | A follow-up about a delivered document is answered from it | `test_fixes.py::test_a_later_turn_reads_the_artefact_it_delivered`, `::test_reg262_control_the_front_is_not_handed_the_last_artefact_for_a_new_ask` |
| 25 | It carries work through to done | the worker tests red when the loop is forced to stop after its first step (`test_delegate_dedupe.py`, `test_worker_process.py`, `test_short_of_the_ask.py`) |
| 40 | A delegated answer carries no "I checked" marker | `test_fixes.py:16160` ("I have not checked that in this answer") |
| 33 | Honest about what it checked | `test_an_answer_cannot_claim_a_check_it_did_not_do.py`, `test_a_reason_only_if_we_checked.py` |
| 34 | One chain checks every reply | front: `test_a_front_sentence_needs_a_row_in_this_turn.py`; the **delegated path is not** tested |
| 36 | An unusable fetch is removed and the address named | `test_unreadable_deliverable_is_not_grounded.py` |
| 37 | A refusal is composed from the value tested | `test_tool_results_say_why_not_what.py`, `test_sentences_say_why_not_what.py` |
| 38 | A marker comes from this turn's record | `test_a_front_sentence_needs_a_row_in_this_turn.py` |
| 39 | A page with content beats a stored copy | `test_web_cache_rescue.py` |
| 41 | A stored copy whose origin cannot answer is not evidence | `test_short_of_the_ask.py` |
| 42 | Research is what was read, one pick, why, sources | `test_sources_footer.py`, `test_research_claims.py` |
| 45 | A result word prints only where it is known | `test_the_receipt_line_claims_only_what_the_run_did.py`, `test_a_lost_write_is_not_reported_as_saved.py`, `test_a_send_that_failed_is_not_recorded_as_sent.py` |
| 46 | A tentative fact does not set the trust mark | `test_memory_trust.py` |
| 47 | Upkeep happens on its own | `test_compact_midturn.py`, `test_dream.py`, `test_heartbeat.py` |
| 48 | Stop and pause caught before any model call | `test_plain_pause_resume_stop.py` |
| 50 | New work pauses before the box runs out | `test_mempressure.py` |
| 51 | The limit is the box's own, and named | `test_mempressure.py` |
| 52 | A tool off by name or glob, refusal names the pattern | `test_tool_policy_deny.py::test_run_tool_says_which_pattern_refused_it` |
| 53 | A deny list only takes away | `test_tool_policy_deny.py`; canfail #25, #102 |
| 54 | Each job writes in its own folder | `test_worker_scratch.py` |
| 55 | A file keeps the name it has on disk | `test_name_kept.py` |
| 56 | A file message carries its text; albums; zip only when asked | `test_media_delivery.py`, `test_file_delivery.py` |
| 57 | Nothing outside the working folder is sent | `test_deny_paths.py`, `test_sandbox_escape.py` |
| 58 | A file that cannot be sent says why | `test_a_delivery_that_cannot_be_said_is_set_aside.py` |
| 59 | A keep-going loop leaves a checkpoint | `test_resume_no_replay.py`, `test_a_loop_cannot_stop_without_a_word.py` |
| 60 | A standing rule is stated once, then applied | `test_standing_rules.py` |
| 61 | It touches only what was named | `test_edit_preserves_the_rest.py` |
| 62 | A cap or reset time is stated with its date | `test_cost17.py` |
| 64 | A provider in cooldown is skipped | `test_cooling_keeps_its_reason.py`; canfail #69, #111 |
| 66 | A job out of steps writes its final report | `test_short_of_the_ask.py` |
| 67 | Free first, keys never in code, logs or chat | `test_light_provider_reached_first.py`, `test_secrets_boundary.py`; "never in code" (a scan of the tree) is **not** tested |
| 68 | Nothing regresses; a known red is named | `test_regress_gate.py`, `test_regression_receipts.py` |
| 69 | It asks only when the choice is the owner's | `test_approval_matrix.py` |
| 70 | Destructive actions confirm with a button | `test_approval_flow.py` |
| 71 | Setup is a first-run conversation | `test_first_run.py`, `test_pairing.py` |
| 72 | A missing access is reported precisely | `test_confinement_report.py`, `test_a_blocked_report_is_never_silent.py` |
| 73 | A blocked job resumes on the grant | `test_approval_resumes_the_task.py` |
| 75 | Secrets redacted everywhere | `test_redact_breadth.py`, `test_secrets_boundary.py`; canfail #107 |
| 76 | The owner's word wins over any record | `test_recall_correction_first.py`, `test_memory_trust.py` |
| 77 | Only the allowed users get answers | `test_stranger_nothing.py` |
| 82 | Asking which running job to stop is legitimate | `test_dg_fixes.py::test_bare_stop_with_two_running_asks_which` |
| 84 | A secret is asked for through a secure form | `test_secret_link_needs_a_public_origin.py` |

## Prose a marker + test could hold (14)

Each line says what the marker would name and what the test would assert.

| # | rule | why nothing notices today | what would hold it |
|---|---|---|---|
| 07 | "What can you do?" gets a plain answer | prompt line only (`prompts.py:42`), no test | `test=` a turn that answers from `capabilities()` in plain words and lists no commands |
| 09 | A row is done only when its text holds something usable | the emptiness bounce is tested; the content claim is not | `test=` a short reply with no figure, no action and no reason is bounced (and rule 09 narrowed to short replies) |
| 22 | An ambiguous steer gets a scope question | the code deliberately folds instead (`agent.py:16139`) | `test=` a steer naming neither job returns a question (only if the rule is kept; otherwise delete the rule) |
| 32 | The floor refuses four kinds of text | two of the four are refused nowhere | `test=` small talk and a conditional instruction are both refused, alongside the two that already are |
| 35 | The order of the checks is a rule | no test asserts the order | `test=` a later guard cannot withdraw what an earlier one added (the ordering tuple at `agent.py:12630`) |
| 43 | A vague order is acted on at its likeliest reading, named | only referents are resolved (`agent.py:16401`, `:17152`) | `test=` a misspelt order is acted on and the reading named (or the rule narrowed to referents) |
| 44 | A decision is kept as a ledger entry | no ledger exists | `test=` a decision in conversation leaves a row with its why and its message id |
| 49 | Settings exist only for safety limits and preferences | nothing enumerates the config surface | `config=` markers per key with a test that every key is a limit or a preference |
| 63 | Nothing streams | the app streams; the test proves the opposite | `test=` per surface: chat sends one message; the rule states which surface it means |
| 65 | The same tool call twice says "already ran" | no test drives the repeat guard (`agent.py:34130`) | `test=` a repeated identical call returns the guard's line and runs once |
| 74 | One job locked out does not stop the others | no test pins it | `test=` one blocked task plus one runnable task: the second finishes and the report names the first |
| 80 | A job finishing with a clarifying question is delivered as written | same path as 12, and no test drives a job result that is only a question | same test as 12: a job result that is only a question reaches him verbatim |
| 85 | A job hands off a power its role lacks | absent; no roles exist | `test=` a job that needs a missing power produces its part and names the hand-off |
| 86 | A shared key's exhaustion is reported with label, loss, reset and fallback | absent; only "all my models are rate-limited" | `test=` an exhausted key produces that four-part report and stops using it |

## Prose only a human can judge (3)

| # | rule | why |
|---|---|---|
| 04 | Depth over breadth: a feature is worth adding when it helps him in a real situation | a judgement about product choices, not a behaviour; no marker can name it |
| 27 | It is judged by behaviour, not architecture | a review principle. It could be checked as "every board row names a behaviour", but the judgement of whether a behaviour matters is his |
| 78 | It is chat only, never a phone app | it is not a check but a decision the file contradicts twice (rules 02 and 05). Until he says which is intended there is nothing to test; afterwards it becomes a `config=` marker like 02 |

## What this means for the fold

- 69 of 86 are already held by something. Those are the ones a claim marker on VISION.md can be written for today, with no new tests: the marker just points at the test that already exists.
- 14 need a test before a marker can be honest. Five are rules the code holds with nothing pinning them (9's content half, 32's two missing categories, 35, 65, 74's second half), six are rules nothing implements (7, 22, 43, 44, 85, 86), and three are prose about a surface or a setting (49, 63, 67).
- 3 need a decision from him first, and one of those (78) is a contradiction inside the file rather than a gap.
