# Test sweep at 627f191: what ran, what did not

A serial walk over every test file in the tree at head `627f191`, ten or twenty
files at a time, in `ls` order, under `nice -n 19 ionice -c3`. No parallel
workers, no `-x`, no per-test timeout plugin (not installed in this box).

This is a ledger of what was actually run. It is **not** a reading of the whole
tree: 200 of 872 files were attempted, and of those, three did not finish.
Anything not listed here has not been run and says nothing about its state.

## Chunks that ran

| Files | Result |
| --- | --- |
| 1-10 | 1 failed, 38 passed: `test_a_deadline_is_ours.py::test_read_page_s_deadline_names_our_own_deadline_too` |
| 11-20 | 52 passed |
| 21-30 | 1 failed, 38 passed: `test_a_reason_only_if_we_checked.py::test_a_failed_save_carries_the_error` |
| 31-40 | 1 failed, 63 passed: `test_a_run_that_produced_nothing_is_not_a_success.py::test_a_worker_that_returns_nothing_is_not_reported_done` (fixed on `solus/j-119-and-the-red`) |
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

## Not run

Files 311-872 of the 872-file list have not been run. Nothing here covers them.
