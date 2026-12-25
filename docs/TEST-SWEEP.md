# Test sweep: what ran, what did not

A serial walk over the test files, one or a few at a time, in `ls` order, under
`nice -n 19 ionice -c3`. No parallel workers, no `-x`, no per-test timeout plugin
(not installed in this box).

This is a ledger of what was actually run. All 884 files in the list at
`b4ea1bf` have now been attempted, but the first 566 of them were measured at
older heads (see below), so their readings describe a tree that no longer
exists. Anything not listed here has not been run and says nothing about its
state.

## Two heads, and why it matters

The first block, files 1-320, was measured at `627f191`. Main has moved a long
way since - the row 40 cron fix, the worker-returns-nothing assertion, the 401
classification, the exit-file bind and the board are all in now - so a red in
that block may already be fixed and a green there proves less than it looks.
Treat 1-320 as history: a true reading of a tree that no longer exists, and any
red in it needs re-checking against main before it is believed.

Files 321-565 were measured at `c2acee39`, 567-791 at `b4ea1bf`, and 792-884 at
`67ff11c6`, which is current main - so the last block is the only one whose
readings are about the tree we ship. The file list
grew from 872 to 883 and then to 884 in between; the same file
(`test_recall_correction_first.py`) sits at position 566 in both later lists, so
the blocks join with no gap and no overlap.

## Why a bisect often has no floor here

This repo's history is a series of merged imports, not one line. `git rev-list
--max-parents=0` returns several roots, and 627f191 - the head the 1-320 block
was measured at - is one of them. So:

* a bisect works only inside a merged range. Between two merges of ordinary
  work it finds the commit that changed the behaviour, and that is how the
  funnel and install reds were pinned on 12-18;
* a red that is red at the oldest commit reachable is not a shallow-clone
  artefact. It is a fact about the tree: nothing in this history was ever
  green for that test, so there is nothing to bisect to and the only way in is
  to read the failure;
* five reds in the 792-884 block's follow-up work were exactly that -
  `test_back_online.py`, `test_ask_always_answers.py` and the three in
  `test_code_verified.py` are all red at a2321a6e, a root. Three of them
  turned out to be one cause (a required argument the call sites were never
  told) and one a branch its own setup could not take.

Before bisecting anything here, check `git rev-list --count <commit>` and
`git rev-list --max-parents=0 <commit>`: a count of 1 means the commit is a
root and the bisect will fail rather than find anything.

## Chunks that ran

| Files | Result |
| --- | --- |
| 1-10 | 1 failed, 38 passed: `test_a_deadline_is_ours.py::test_read_page_s_deadline_names_our_own_deadline_too` |
| 11-20 | 52 passed |
| 21-30 | 1 failed, 38 passed: `test_a_reason_only_if_we_checked.py::test_a_failed_save_carries_the_error` |
| 31-40 | 1 failed, 63 passed: `test_a_run_that_produced_nothing_is_not_a_success.py::test_a_worker_that_returns_nothing_is_not_reported_done` (fixed on `stick/j-119-and-the-red`) |
| 41-50 | 2 failed, 38 passed: `test_a_shown_time_is_his_time.py::test_every_shown_site_goes_through_one_helper`, `test_a_summary_survives_the_digest.py::test_a_fact_from_the_middle_reaches_the_model_after_a_compaction` |
| 51-60 | 53 passed |
| 61-70 | 48 passed |
| 71-80 | 2 failed, 223 passed: `test_appapi.py::test_turn_events_carry_ms_timestamps_and_turn_ms`, `test_appapi.py::test_events_of_one_owner_message_carry_its_msg_id` |
| 81-90 | 2 failed, 111 passed: `test_ask_always_answers.py::test_a_vague_ask_asks_what_the_thing_is[shift my evening thing to tomorrow evening-...]`, `test_back_online.py::test_a_schedule_too_old_to_run_is_named_not_dropped` |
| 91-100 | 9 failed, 69 passed: `test_backupcheck.py::test_a_pre_migration_copy_is_written_for_the_app_to_own`; `test_bg_process_list.py` five (`test_the_list_names_what_is_running_with_its_own_state`, `test_stopping_one_leaves_the_other_running`, `test_a_job_killed_by_a_signal_says_why`, `test_the_list_survives_a_restart_and_does_not_claim_a_dead_job`, `test_the_tool_answers_what_is_running`); `test_bg_stopped.py` three (`test_a_stopped_job_reports_stopped` KeyError, `test_a_job_that_really_finished_still_says_finished`, `test_a_stopped_job_stays_stopped_even_if_it_leaves_an_exit_code`) |
| 121-140 | 125 passed |
| 141-160 | 6 failed, 239 passed: `test_code_verified.py` three (`test_the_check_runs_on_a_copy_and_never_his_files`, `test_a_failure_is_named_not_guessed` TypeError, `test_dependencies_are_named_and_stdlib_is_not`); `test_compaction_keeps_his_words.py::test_his_sentence_reaches_the_model_after_a_compaction`; `test_compaction_keeps_what_he_said.py::test_a_preference_said_once_reaches_the_model_after_a_compaction` and `::test_a_condition_stays_beside_the_instruction_it_qualifies` |
| 161-170 | every file passed when run alone (9, 6, 5, 3, 2, 18, 21, 4, 4, 11 tests) |
| 181-200 | 2 failed, 200 passed: `test_cron_manage.py::test_recurring_missed_beyond_grace_runs_once_late_with_one_note` (row 40's standing red, a fix is in the queue), `test_day_fact_guard.py::test_a_reminder_with_a_weekday_still_works` |

## Chunks that did not finish

| Files | What happened |
| --- | --- |
| 101-120 | Stalled inside `test_browser_screenshot_refusal.py`, four tests in. No `FAILED` line had been printed before the stall, but a killed run cannot say the rest passed. |
| 171-180 | 8 of 10 files pass (`test_cooling_keeps_its_reason` 7, `test_correction_after_finish` 1, `test_correction_clock` 6, `test_correction_without_target` 4, `test_corrections_list` 5, `test_cost17` 6, `test_count_tools` 7, `test_cron_from_the_named_clock` 4). `test_core.py` and `test_core_regress.py` did not finish inside the 25s per-file cap. |

## `test_core.py` is slow, not hung

An earlier reading of this file called it an order-dependent stall at 74%. That
was wrong, and the correction matters for anyone reading the counts above: the
file takes about 160 seconds, and the sweep's command cap was 100.

Measured: the 121 tests from the top of the file through and including
`test_heartbeat_silent_means_silent` finish in 100.4s, with that test passing;
the remaining 41 finish in 59.2s. Two killed runs stopped at the same place
because the cap was the same, which read like determinism and was not. There is
no predecessor leaving state behind.

The two failures in the file are real and stand:
`test_identical_refusals_do_not_kill_a_run_that_has_its_answer` and
`test_memory_update_injected`.

## Slow files

Several files here are slow enough that a 20-file chunk cannot finish in a
100-second cap, and that is the practical limit on how much of this tree a
sweep of this shape can cover: `test_delegate_dedupe.py` has 164 tests and did
not finish in 30s; `test_dead_target_mark.py` has 17 and was 10 tests in at 70s.

## Files 201-220, measured one file at a time

| Files | Result |
| --- | --- |
| 201-205 | pass: 5, 4, 5, 6, 9 tests |
| 206 `test_dead_target_mark.py` | did not finish in 70s, 17 tests |
| 207 `test_deferred_fire_spends_the_day.py` | 4 passed |
| 208 `test_delegate_dedupe.py` | did not finish in 30s, 164 tests |
| 209 `test_deliver_inner_pass.py` | 14 passed |
| 210 `test_delivery_ledger.py` | 14 passed |
| 211-220 | did not finish in 90s as a chunk; not measured per file |

## Files 211-310, measured one file at a time

Each file run on its own with a 20-second cap, so one slow file cannot hide the
rest. 100 files, 94 green, 6 did not finish in the cap, and 5 are red:

| File | Result |
| --- | --- |
| `test_deploy_rehearsal.py` | 3 failed, 1 skipped |
| `test_docs_truth.py` | 1 failed (`test_the_real_docs_pass_today`), 16 passed |
| `test_doctor.py` | 1 failed (`test_redact_shapes`), 9 passed |
| `test_durable_turn.py` | 1 failed (`test_a_row_caught_mid_send_is_closed_quietly`), 6 passed |
| `test_gate_env.py` | 1 failed (`test_gate_plugin_flags_are_declared_and_importable`), 1 passed |

Did not finish in 20s: `test_dg2_fixes.py`, `test_dg3_fixes.py`,
`test_eval_harness.py`, `test_fact_dedupe.py`, `test_fixes.py`,
`test_fragment_chain.py`. Not called hangs: the one file checked at length,
`test_dead_target_mark.py`, was slow rather than stuck, and these are the same
shape of app-building test.

### Triage of the five reds above

- `test_deploy_rehearsal.py` - box. The rehearsal clones the checkout and runs
  `<prefix>/root/opt/stick/venv/bin/python`; the clone fails here, so that
  python does not exist. Needs a real clone and a venv build.
- `test_docs_truth.py::test_the_real_docs_pass_today` - head, and explained. The
  claim's marker held the literal `async def compact_midturn(self, msgs: list,
  win: int) -> list:`, and `agent.py` has keyword-only parameters after `win`, so
  the checker reported a moved anchor as a vanished thing. Its backing test
  passes (9 passed). At `f8a9b18` the marker no longer holds the literal, and the
  doc's row 135 records this exact failure mode.
- `test_doctor.py::test_redact_shapes` - product. `redact("passwd: 'x1'")` returns
  the string unchanged, so that secret shape leaks.
- `test_durable_turn.py` - product. A turn closed as `sending` is reported by boot
  recovery with the `running` sentence instead of being closed quietly.
- `test_gate_env.py` - box. It needs `pytest_timeout` importable and this box does
  not have it.

## Files 321-565 at c2acee39, one file at a time

245 files measured with a 20-second cap each: 231 green, 5 red, 9 that did not
finish. Everything from 521 to 565 is green.

| File | First reading |
| --- | --- |
| `test_hermes_core.py` (2 red) | `test_command_catalog_covers_every_handled_command` - the handled command `/ctx` is not in the catalog. `test_redact_keeps_pagination_oauth_and_ssh_user` - a `key` that should survive redaction does not |
| `test_lane_blocks.py` | `test_his_blocks_are_defined_once` - `assert 4 == 3`, a block defined one more time than the test expects |
| `test_mcp.py` | `test_child_does_not_inherit_agent_environment` - stale assertion, fixed on `stick/mcp-probe-is-not-a-secret`: the probe value was secret-shaped and the product redacted it before the test could see it, so expansion is now read through a plain value |
| `test_offered_tools_trace.py` | `test_the_trace_names_the_tools_the_model_was_given` - the trace begins `inbound, handle_start, config_generation, turn_start, memory_step_skipped, effort_tier` and the expected event is not among them |
| `test_phone_routing.py` | `test_phone_tools_offered_to_front_when_phone_on` - 1 failed, 24 passed |

These are first readings from the assertion lines, not a triage like the five
above.

Did not finish in 20s: `test_handback.py`, `test_image_generate.py`,
`test_install_soak.py`, `test_install_vps_no_channel.py`, `test_never_silent.py`,
`test_no_lost_messages.py`, `test_orphan_sentence.py`, `test_phone_regress.py`,
`test_photo_retry.py`.

## Files 567-791 at b4ea1bf, one file at a time

225 files measured with a 20-second cap each: 208 green, 10 red, 7 unmeasured.

| File | First reading |
| --- | --- |
| `test_recall_framing.py` (2 red) | Stale assertion, fixed on `stick/recall-framing-reads-the-prompt`: both tests grepped `inspect.getsource(agent)` for a sentence the product builds across two adjacent literals, so one failed on wording the prompt does have and the other raised ValueError on a substring not in the file. The file now reads the frame out of the system prompt the model is given |
| `test_scoreline.py` (4 red) | `assert '2026-12-17' == '2026-12-16'`, plus three about the audit dated 2026-12-17 not being fresh: the stored audit's date has moved on since the fixture was written |
| `test_sentences_say_why_not_what.py` | `tools.py: line 12139, line 12151` - two sentences built from a type name |
| `test_sessions.py` | `assert 382 <= (60 + 320)` - a segment budget over its cap by 2 |
| `test_stale_outbox.py` | Two rows in the outbox where the test expects nothing sent after an hour down |
| `test_stub_shape.py` | Hand-built stubs drifted from the objects they stand for; the failing list is truncated in the assertion |
| `test_sysprompt.py` | `assert 4 == 3` - a fourth lane that builds a system message is not in the test's list |
| `test_test_env_hygiene.py` | `test_chain_window.py` names `api_key_env=K_` and never sets it, so that file passes only if the environment carries it |

| `test_the_deploy_still_answers_after_the_soak.py` | 1 failed; it is the deploy soak, which needs a real deploy - box, by the shape, not checked |
| `test_tool_results_say_why_not_what.py` | `line 12139, line 12151` - the same two returns the sentences test named, under a second rule; fixed on `stick/skill-errors-say-why` (2 passed there) |

Unmeasured, not green: the 20-second cap stopped these and nothing is claimed
about them - `test_receipt.py`, `test_rehearsal_poll_age.py`,
`test_reminders_memory.py`, `test_rollback_rehearsal.py`, `test_run10.py`,
`test_score_audit.py`, `test_standing_from_card.py`.

## Files 792-884 at 67ff11c6, one file at a time

93 files measured with a 20-second cap each: 83 green, 5 red, 5 unmeasured.
This block was measured at current main, so unlike the blocks above a red here
is a red on the tree we ship. Each red was then re-run at `b4ea1bf` and bisected
across `b4ea1bf..67ff11c6` to name the commit that changed the behaviour.

| File | First reading |
| --- | --- |
| `test_unsent_row_dropped.py` (3 red) | Green at `b4ea1bf`, red at main. Bisected to `0ab17fa0`, the merge of "funnel: the backstop is keyed on the ask". Two of the three follow from that change as intended: the funnel now suppresses a repeat inside a 10-second window and hands back the first id, so a second `_say` whose transport would refuse reports success (line 73), and an ack refused then retried on a working transport is swallowed (line 187). The third, `newer is None` at line 95, is a store dedupe refusing a row whose neighbour was aged 60 seconds; that is not explained by the funnel merge and needs its own bisect. Nobody has yet decided whether the tests or the product are wrong here - do not read this row as "stale" |
| `test_upgrade.py` (1 red) | `test_a_second_upgrade_is_a_no_op`: the second install prints "already current" and restarts the service anyway, 3 restarts where the test expects 2. Bisected to `9b8b5d03`, "install: restart when the process cannot be asked at all", written on 12-18. The no-op rule is defeated wherever the process cannot be asked: the test's box has no running process, so every re-run restarts. This is a defect in that change, not a stale test |
| `test_upgrade_rehearsal.py` | This box's partial clone: it fails the same way at `b4ea1bf` and on main, so it is not the branch and not a regression |
| `test_wa_voice_backstop.py` | `test_wa_text_turn_still_says_nothing_ran`: red at `b4ea1bf` too, so pre-existing, not a regression. The turn answers with the "the model answered nothing that time" sentence where the test expects the other one |
| `test_worker_tool_failed_not_done.py` | Green at `b4ea1bf`, red at main. Bisected to `3ffafec3`, the merge of the "seal" commits, whose last is "seal: name the step that did not run in words he would use". A worker now ends `done` with `stop_reason: tool_failed` and says which step did not run; the test still asserts a run with an unrecovered failed step is never done. Stale against a deliberate change, and the new sentence is the better behaviour - but the test should be rewritten to assert the step is named, not deleted |

Unmeasured, not green: the 20-second cap stopped these and nothing is claimed
about them - `test_vision_big.py`, `test_vision_chain.py`,
`test_wa_flood_and_dead.py`, `test_worker_process.py`, `test_worker_w3.py`.

## The decay rule, added 12-18

For each test that names a behaviour, note what would have to change upstream
for its input to stop reaching that behaviour. A green that decays without a
red is invisible to a mutation run: the test keeps passing because the input
stopped arriving, not because the behaviour holds.

Applied so far to the five reds in the 792-884 block, where the answer is the
bisect. It has NOT been applied to the 83 greens. The rule for doing it: a file
needs the pass when its test input arrives through routing, dispatch or config
rather than being built inside the test. Start the next chunk with those.

## Re-checked against main e473822e (12-18)

The 1-320 block was measured at `627f191` and its reds were never re-run. They
have now been re-run at `e473822e`, so this is what survives of them.

STILL RED, and each needs its own bisect before anyone calls it stale:

| File | Now |
| --- | --- |
| `test_a_deadline_is_ours.py` | 1 failed, 1 passed: `test_read_page_s_deadline_names_our_own_deadline_too` |
| `test_a_reason_only_if_we_checked.py` | 1 failed, 9 passed: `test_a_failed_save_carries_the_error` |
| `test_ask_always_answers.py` | 1 failed, 38 passed: the vague-ask case, `shift my evening thing to tomorrow evening` |
| `test_back_online.py` | 1 failed, 5 passed |
| `test_code_verified.py` | 3 failed, 4 passed: `test_the_check_runs_on_a_copy_and_never_his_files`, `test_a_failure_is_named_not_guessed`, and the dependencies case |

NOW GREEN at this head, so their old reds are history rather than work:
`test_a_run_that_produced_nothing_is_not_a_success.py` (fixed on
`stick/j-119-and-the-red`), `test_a_shown_time_is_his_time.py`,
`test_a_summary_survives_the_digest.py`, `test_appapi.py` (52 passed),
`test_backupcheck.py`, `test_bg_process_list.py`, `test_bg_stopped.py`,
`test_cron_manage.py`, `test_day_fact_guard.py`.

That is nine of the fourteen files whose reds were recorded at `627f191`. The
greens in 1-320 have NOT been re-run, so this section says nothing about them.

## Work opened from the 792-884 block

| Branch | What it settles |
| --- | --- |
| `unit-directive-is-exact` | row 106's marker: the unit is read as directives, in the source and in what the install wrote under the fake root, so appending to a value reds. Needed the fake repo to carry the real `deploy/stick.service` instead of the placeholder `UNIT` |
| `the-funnel-never-reports-a-send-it-did-not-make` | `0ab17fa0`'s duplicate guard returned the earlier send's id for a line it suppressed, so a cap-blind warning was recorded in the kv store and the messages table while nothing went out. A suppression now answers 0, only a landed line is suppressed, and a caller that owns its own state says so with `repeat_ok` |
| `the-dedupe-floor-is-aged-not-the-row` | the third `test_unsent_row_dropped` red: the dedupe window is five seconds on (session, words) with TWO marks, and the test aged only the row's ts. The memory floor is stamped from the wall clock, so the test's time-travel never reached it. Product right, test stale |
| `the-failed-step-is-named-not-hidden` | `test_worker_tool_failed_not_done.py` rewritten: the run is done when the answer is there, the step that did not run is named in his words, and the record keeps `stop_reason` `tool_failed` and `failed_tools` |
| `install-record-of-what-it-left-running` | WIP, deliberately red, superseded by the `-r2` branch below. Left pushed as it was |
| `install-record-of-what-it-left-running-r2` | the record the no-op rule needs when the process cannot be asked: written at both exits, and consulted only for the app-API-off case, because an API that is on and silent is a fault and restarts whatever the record says |
| `the-failed-save-still-carries-its-error` | the save red was the test's failure point: it patched `open` on the target, the replace became atomic and wrote beside it, so no error was raised and he was told "nothing actually changed". Product right, test now raises from the writer |
| `the-missed-line-names-its-next-run` | the back-online red asserted "next at", which is the one-missed-slot branch; its setup is an hourly job three days old, so it takes the many branch ("picking up at"). The test now reads the fact it is for |
| `the-check-is-told-its-data-dir` | the three `test_code_verified` reds were one cause: `run_check` gained a required keyword-only `data_dir` and three call sites were never told |

## One red left as a diagnosis rather than a fix

`test_ask_always_answers.py::test_a_vague_ask_asks_what_the_thing_is` - "shift
my evening thing to tomorrow evening" is answered "Noted - the evening thing
is on Saturday 19 Dec 2026" where the test wants a question. Not a missing
verb: "shift" is deliberately absent from `_DAY_INSTRUCTION`, because the
comment above that list records that move/change/reschedule/postpone were
removed on 12-16 when refusing "move the tablecraft shoot to monday" lost the
record. The gap is the vague SUBJECT - a row is stored named after a thing he
never named. A vague-subject question is a product change with a real design
question in it (where the line sits between "the evening thing" and "the
tablecraft shoot"), and the test is the spec for it.

## Not run

Nothing in the 884-file list at `b4ea1bf` is now unattempted. Five files are
unmeasured rather than green (above), and the 1-320 block needs re-checking
against main before any of its reds is believed.

## The group-four closure sweep, and the regression it found (12-18)

The group-four landing was gated per branch and on its assembled head, but the
closure sweep over the whole tree ran after the merge rather than before it.
That order has a price and this is the invoice: the sweep found two regressions
in group four that no per-branch measurement could have shown.

The sweep ran at `eb943fb6`, spanning `9de770e8` to `eb943fb6`, over 509 test
files: **481 green, 15 red, 10 slow, 2 skip, 1 empty**. The per-file ledger with
the head beside every row is outside the repo at the time of writing
(`sweep-ledger-g4b.txt` in the working directory), because it is a measurement
of a tree, not a fact about the code.

The ten slow files, measured afterwards at `b02db317`:

| File | Result |
|---|---|
| `test_core.py` | 161 passed, 1 failed, split into two halves by node id. The failure was `test_memory_update_injected`; `51fd1e43` then fixed it and this file has not been re-run since |
| `test_delegate_dedupe.py` | 165 passed, 95s |
| `test_dead_target_mark.py` | 17 passed, two halves |
| `test_dg3_fixes.py` | 15 passed, three parts |
| `test_fragment_chain.py` | 15 of 15 nodes green, five runs of 5, 3, 3, 2, 2 |
| `test_vision_big.py` | 6 passed, 50s |
| `test_install_check_is_silent.py` | 8 passed, 75.86s, one whole-file run |
| `test_orphan_sentence.py` | 4 of 5 nodes measured, one still unmeasured |
| `test_fixes.py` | 1002 nodes, still unmeasured |
| `test_group_ack.py` | red - see below |

### The regression the sweep found

`test_group_ack.py` passes 3 of 3 at `396c7be77`, the head before group four,
and fails 2 of 3 at `9de770e8` where group four landed and on main after it:
`test_a_group_says_one_line_before_the_first_sibling_moves` and
`test_every_sibling_is_recorded_as_told`.

Bisected by measurement, not by argument. One-owner alone: green.
Store-one-writer plus one-owner: green. Memory-update alone on `396c7be77`:
green. Phone-regress alone on `396c7be77`: 3 passed. No-config alone on
`396c7be77`: 2 failed, 1 passed. The culprit is
`no-config-is-not-a-wider-turn` `83dcad5b`.

The mechanism: `delegate_group` is in `FRONT_ADMIN` and also in
`FRONT_DISPATCH_NAMES`, and the dispatcher branch of `front_call_allowed`
returned `True` before the admin gate was ever read. That branch is what let a
group delegation work on a turn that never granted admin. The no-config branch
added `admin_gate(ctx)` with a closed default and read the gate before the
dispatcher branch, so on a plain front turn `delegate_group` was refused, no
group started, and the test's drive loop hit "the work never finished".

The fix is not a test edit. `d82b0024` takes `delegate_group` out of
`FRONT_ADMIN` and puts it on the front schema: 386 bytes, 37 tools, 15,257
measured, and the schema line raised from 15,000 to 15,400 so the headroom is
143 bytes. `delegate_task` had been on the front schema and ungated all along,
so the product had already decided that starting work is not an administrative
act; the gate on the fan-out form was a byte decision from 12-16 wearing an
authority label. The ordering rule the no-config branch was built for still
holds and is now pinned by a name made admin for the length of one test.

The lesson, in one line: `fact_history`, `memory_update` and `delegate_group`
were all byte decisions wearing an admin label, and the label made each of them
look like an authority decision to the next person who read it. An act belongs
in `FRONT_ADMIN` when someone decides it deserves one, and that decision has to
be readable where the block is defined.
