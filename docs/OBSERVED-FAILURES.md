# Observed failures on main, 16 Dec 2026

An inventory of test failures seen on `main` by a read-only sweep of
`backend/tests` on 16 Dec 2026, and what each one did on three heads.

**The gate never reads this file.** The only baseline the gate reads is
`docs/regress_baseline.json` (`backend/scripts/regress_gate.py:34`). Adding a
test ID here does not make that test pass, does not stop it running, and does
not stop it failing the gate. It is a record of observation, nothing else.

Nothing was skipped, suppressed, deselected or marked expected-fail to produce
this list. Each count below comes from a run made on the SHA in the same row.

## The three measurements

| main SHA | working directory | `pytest tests --collect-only -q` | run |
| --- | --- | --- | --- |
| `d7b7c46` | `/tmp/solus-base/backend` | 5578 tests collected | the 16 test IDs in this file, run once: 16 failed in 21.1s |
| `df75a580` | `/tmp/solus/backend` | 5610 tests collected | chunked sweep of the whole suite, 3049 of 5610 tests run before the sweep stopped: 3033 passed, 16 failed, 0 errors, 0 skipped |
| `85887226` | `/tmp/solus-tip/backend` | 5711 tests collected | the 16 test IDs in this file, run once: 15 failed, 1 passed in 6.4s |

The df75a580 row is a partial sweep, so its 16 failures are what that sweep
reached, not a complete list for that head. The other two rows are the same 16
test IDs run in full at each SHA.

## The failures

Each entry: the test ID, the line in the test that fails, the one-line cause as
pytest printed it, and the state on each of the three SHAs with that SHA's own
collection count and working directory.

Red at `d7b7c46` (5578 collected, `/tmp/solus-base/backend`), red at
`df75a580` (5610 collected, `/tmp/solus/backend`), red at `85887226` (5711
collected, `/tmp/solus-tip/backend`) unless the entry says otherwise.

### `tests/test_delegate_dedupe.py`

1. `tests/test_delegate_dedupe.py::test_undo_reaches_back_past_fifteen_minutes_and_says_how_old` (line 1001): the reply says "Undone - I removed the reminder 'call the bank'. (40min ago)" where the test wants "40 minutes ago"
2. `tests/test_delegate_dedupe.py::test_move_to_a_day_is_recorded_not_researched` (line 1838): the reply is "ok" and carries no day
3. `tests/test_delegate_dedupe.py::test_a_move_with_a_cue_retires_the_shorter_subject` (line 2057): assert 'Tuesday' in 'the board meeting is on Monday 21 Dec 2026': the reply keeps the old day
4. `tests/test_delegate_dedupe.py::test_a_compound_message_supersedes_and_writes_one_row` (line 2127): the reply says 'the tablecraft shoot is on Sunday 13 Dec 2026'
5. `tests/test_delegate_dedupe.py::test_a_cue_retire_says_which_subject_it_dropped` (line 2141): the reply says 'Noted - the board meeting is on Monday 21 Dec 2026. ok'
6. `tests/test_delegate_dedupe.py::test_a_compound_move_still_lets_the_reminder_through` (line 2174): the reminder through is ['the tablecraft shoot is on Sunday 13 Dec 2026']
7. `tests/test_delegate_dedupe.py::test_the_replace_line_quotes_the_row_without_doubling_on` (line 2427): the reply says 'Noted - the tablecraft shoot is on Sunday 13 Dec 2026. ok'

### `tests/test_core.py`

8. `tests/test_core.py::test_new_keeps_the_thread_and_memory` (line 380): assert ['old', 'New ... remembered.'] == ['old']
9. `tests/test_core.py::test_new_is_a_boundary_marker_not_a_reset` (line 1554): assert 3 == 2

### `tests/test_fixes.py`

10. `tests/test_fixes.py::test_oversize_file_is_explained_not_dropped` (line 4075): a .pdf.part2of2 file is left behind where the test expects []
11. `tests/test_fixes.py::test_force_push_asks_even_with_standing_rule` (line 5340): the reply's network-approval sentence does not match the expected text
12. `tests/test_fixes.py::test_summary_survives_restart_and_old_messages_pruned` (line 9337): a pruned row is still in the store after a restart, expected []
13. `tests/test_fixes.py::test_a_task_answer_is_marked_when_a_later_turn_was_answered` (line 11466): "the task delivery path does not mark an overtaken answer"

### `tests/test_worker_w3.py`

14. `tests/test_worker_w3.py::test_front_block_under_5k_and_admin_hidden` (line 109): assert 7469 < 5000: the front block is 7469 characters against a 5000 limit

### `tests/test_phone_routing.py`

15. `tests/test_phone_routing.py::test_phone_tools_offered_to_front_when_phone_on` (line 123): "front never called the model with tools"

## One that went green between the heads

`tests/test_sessions.py::test_new_command_keeps_the_live_chat` (line 191,
`assert 5 == 4`): red at `d7b7c46` (5578 collected,
`/tmp/solus-base/backend`) and red at `df75a580` (5610 collected,
`/tmp/solus/backend`); it passes at `85887226` (5711 collected,
`/tmp/solus-tip/backend`), from the same run of the 16 IDs that left the 15
above red. Resolved on the evidence of that run at `85887226`, and not carried
as a failure.

## The two new-topic assertions

`tests/test_core.py::test_new_keeps_the_thread_and_memory` and
`tests/test_core.py::test_new_is_a_boundary_marker_not_a_reset` are in the list
above at the SHA where they were seen red, `85887226`. They are not marked
resolved here: no run of this sweep has seen either pass on any head.

## What was not run

2506 tests in 326 files were never reached by the sweep at `df75a580`, and one
55-test unit (`tests/test_reminders_memory.py`, from
`test_set_reminder_coerces_none_strings`) ran past its budget twice. Nothing
about them is recorded here, because nothing about them was observed.

The three numbers account for the whole collection with no overlap and no
gap: 5610 tests collected at `df75a580`, of which 3049 executed with a
result, 2506 were never started, and 55 started with no verdict. 3049 +
2506 + 55 = 5610.
