# The suite on a real box: non-root, bubblewrap, network

This is the run #85 asks for: the whole backend suite on a box that is not root,
has bubblewrap installed, and has working DNS and network. It is not a run I
did by hand on a laptop - it is the `tests` job of workflow run
[50505193418](https://github.com/s0mth1n/solus/actions/runs/50505193418), on
PR #139's head `41ecc47da`, which is the same suite on the same kind of box,
recorded by the machine that ran it.

## The box

`ubuntu-latest`, running as the unprivileged `runner` user, Python 3.11.18,
with `bubblewrap` installed by the workflow before the suite
(`.github/workflows/ci.yml`), and normal outbound network. The command is the
one the issue names, from `backend/`:

    python -m pytest -q -n 4 -p no:randomly --junitxml=junit.xml tests

`-p no:randomly` is the workflow's addition, not mine.

## Totals

**49 failed, 12283 passed, 18 skipped** (83 warnings), 22m33s wall time.

The step after the suite is the real gate: `python scripts/ci_compare.py
junit.xml tests/ci_known_red.txt`, which fails a run only on a failure the
known-red list does not hold. Its verdict on this run: **35 new failures**, and
**52 entries in the 75-line known-red list now pass** and can be removed.

So of the 49, 14 were already known-red (all of them in the board-number
family below) and 35 are new to the gate.

`suite-output.txt` next to this file is the complete job log, with the runner's
timestamp prefixes stripped and nothing else changed.

## The five suspects the issue named all pass on this box

The issue lists these as the ones a root box could not settle. On this box
(user `sandbox`, not root, bubblewrap 0.6.1 at `/usr/bin/bwrap`, Python 3.10,
working network), each one passes:

| what the issue named | command | result |
| --- | --- | --- |
| `test_code_exec.py` (16 in the root run) | `pytest -q tests/test_code_exec.py` | 21 passed |
| `test_landlock::test_git_works_inside_the_wall` | `pytest -q tests/test_landlock.py -k git` | 1 passed |
| the rest of the landlock wall | `pytest -q tests/test_landlock_wall.py` | 9 passed |
| `test_shell_identity*` | `pytest -q tests/test_shell_identity.py tests/test_shell_identity_claims.py` | 16 passed, 1 skipped |
| `test_phone.py` shell tests | `pytest -q tests/test_phone.py -k shell` | 2 passed |
| `test_phone_regress` file_done | `pytest -q tests/test_phone_regress.py -k file_done` | 5 passed |

That is the answer to the first half of the issue: those failures were the root
box, not the code, which is what the 96-of-190 re-run in `runs/2026-12-19/`
already suggested and this confirms one file at a time.

## What fails here, and why

### 1. The runner has no `pdftotext` (20 failures)

Every one of these dies with `FileNotFoundError: [Errno 2] No such file or
directory: 'pdftotext'` before it tests anything. `poppler-utils` is not on the
runner, and the workflow installs only bubblewrap. None of these are in the
known-red list, because the list was recorded on a box that had poppler.

| test | why it failed | new to the gate |
| --- | --- | --- |
| `tests/test_fixes.py::test_pdf_sources_once_and_table_cells` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_unbalanced_emphasis_prints_its_words_not_its_markers` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_a_document_that_misses_the_asked_hour_says_so` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_pdf_inline_sources_dropped_when_list_given` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_an_invented_designator_costs_the_row_once_the_budget_is_spent` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_a_rows_only_call_builds_the_table_it_was_given` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_an_audit_line_the_worker_wrote_as_prose_is_stripped` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_the_sources_block_is_derived_from_the_rows` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_a_page_with_two_prices_says_so_on_the_page` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_markdown_table_without_leading_pipes_renders` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_a_figure_in_the_title_must_be_one_the_tool_holds` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_a_heading_over_nothing_is_not_printed` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_sources_once_and_footer_not_in_body` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_a_worker_status_line_never_reaches_the_page` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_carnatic_title_and_placeholder_and_citations` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_fixes.py::test_snippet_figure_kept_after_two_bounces` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_doc_render_shape.py::test_a_prose_document_shows_its_table_as_words_not_as_a_table` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_doc_render_shape.py::test_the_stated_figures_sentence_never_ships_over_a_dropped_figure` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_doc_render_shape.py::test_a_prose_table_loses_its_separator_row_and_keeps_every_word` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |
| `tests/test_rows.py::test_a_document_is_rendered_from_rows_we_hold` | FileNotFoundError: [Errno 2] No such file or directory: 'pdftotext' | yes |

### 2. The board's own numbers (13 failures)

The document and the table it counts disagree, so the checks that compare them
are red. This is the #90 / #58 / #73 family and the file is being edited by
other lanes while this ran; nothing here is caused by the box.

| test | why it failed | new to the gate |
| --- | --- | --- |
| `tests/test_comparison_numbers.py::test_the_board_row_count_is_the_table_row_count` | AssertionError: the doc says 144 rows, the table has 143 | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_the_evidence_sentence_counts_the_rows_that_carry_a_marker` | AssertionError: the doc says 110 scored rows carry a marker, 109 do | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_the_marker_sentence_counts_the_markers_in_the_file` | AssertionError: the doc says 173 markers, the file holds 172 | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_a_marker_that_vanishes_is_a_red` | AssertionError: a marker was added or dropped without the sentence: the doc says 173, the file holds 172 | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_the_weight_distribution_is_the_declared_one` | AssertionError: {0: 34, 1: 24, 2: 50, 3: 35} | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_the_completion_count_is_the_table_s` | AssertionError: ('122', {'considered': 121, 'built_pinned': 117, 'built_unpinned': 0, 'not_built': 3, ...}) | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_a_row_that_gains_a_test_moves_the_completion_count` | assert 229 == 231 | no, already in the known-red list |
| `tests/test_comparison_numbers.py::test_the_completion_sentence_names_the_head_it_was_computed_at` | AssertionError: no docs/COMPARISON.md at 1682d282 | no, already in the known-red list |
| `tests/test_score_audit.py::test_the_headline_agrees_with_the_table` | AssertionError: headline says weight 231, the table carries 229 | no, already in the known-red list |
| `tests/test_score_audit.py::test_every_marker_sits_on_a_matrix_row_and_names_that_row` | AssertionError: ['1 marker comment(s) sit on a line that is not a matrix row'] | no, already in the known-red list |
| `tests/test_score_audit.py::test_the_matrix_keeps_its_rows_and_its_weight` | AssertionError: the matrix parses 143 rows, 144 expected: a row that loses cells leaves the denominator without anything else noticing | no, already in the known-red list |
| `tests/test_score_audit.py::test_every_matrix_row_has_nine_cells` | AssertionError: matrix rows that are not nine cells: [('144', 10)] | no, already in the known-red list |
| `tests/test_score_audit.py::test_the_marker_check_still_bites` | AssertionError: the real document already fails | no, already in the known-red list |

### 3. Everything else (16 failures)

Real failures on a real box, and the ones worth fixing one at a time.

| test | why it failed | new to the gate |
| --- | --- | --- |
| `tests/test_a_bundled_ask_keeps_its_note.py::test_the_ack_keeps_the_note_it_names` | AssertionError: ['Done.'] | yes |
| `tests/test_a_bundled_ask_keeps_its_note.py::test_a_whole_message_offered_as_a_fact_is_stored_as_the_note` | AssertionError: [] | yes |
| `tests/test_a_bundled_ask_keeps_its_note.py::test_a_note_it_cannot_keep_is_not_named` | AssertionError: [] | yes |
| `tests/test_a_bundled_ask_keeps_its_note.py::test_the_reminder_text_does_not_swallow_the_note` | AssertionError: [] | yes |
| `tests/test_a_job_state_with_no_call_never_reaches_him.py::test_the_live_retry_never_reaches_him` | AssertionError: ['I did not call a tool because the ask was a one-off background job that I can handle from my own state. I am not des...d there is no job for this, and I have not  | yes |
| `tests/test_bg_stopped.py::test_a_stopped_job_stays_stopped_even_if_it_leaves_an_exit_code` | AssertionError: {'id': '1797694388-k2316-81689', 'command': 'sleep 30', 'cwd': '/tmp/pytest-of-runner/pytest-0/popen-gw1/test_a_stoppe..., 'log': '/tmp/pytest-of-runner/pytest-0/po | yes |
| `tests/test_a_job_state_with_no_call_never_reaches_him.py::test_the_live_sentences_are_the_class` | AssertionError: assert False | yes |
| `tests/test_a_test_does_not_stub_a_module_by_assignment.py::test_no_test_stubs_a_module_function_by_assignment` | AssertionError: a test stubs a module function by assignment, which leaks into every file that runs after it; use monkeypatch.setattr: | yes |
| `tests/test_deploy_rehearsal.py::test_the_whole_deploy_runs_on_a_box_that_has_never_had_it` | AssertionError: source: /home/runner/work/solus/solus | yes |
| `tests/test_fixes.py::test_the_price_document_is_byte_identical_under_two_hash_seeds` | AssertionError: Traceback (most recent call last): | yes |
| `tests/test_no_test_grabs_the_ambient_loop.py::test_no_test_grabs_the_ambient_event_loop` | AssertionError: these tests borrow the ambient loop and will fail depending on which file ran first: tests/test_browser_back.py:107 | no, already in the known-red list |
| `tests/test_front_message_unchanged.py::test_the_front_message_is_byte_identical_to_the_capture` | AssertionError: the front message changed for 'empty' at character 19280: | yes |
| `tests/test_git_global_options.py::test_no_known_option_is_left_out_of_both_lists` | AssertionError: GIT NAMES AN OPTION THIS RULE HAS NEVER HEARD OF. | yes |
| `tests/test_module_hygiene.py::test_no_top_level_name_is_defined_twice[agent.py]` | AssertionError: _CLAUSE_SPLIT at lines [38217, 43997] | yes |
| `tests/test_photo_pdf.py::test_a_page_whose_read_comes_back_empty_does_not_lose_the_others` | IndexError: list index out of range | yes |
| `tests/test_silence_audit.py::test_every_end_signal_is_covered_or_named_open` | AssertionError: ['agent.py:31941 delegate task_finish'] | yes |

## What this does not cover

- The clock. This box runs UTC; `TZ=Asia/Kolkata` was not set for the CI run,
  so a test that depends on the box's local hour is decided in UTC here.
- A rooted box. The root-only failures are the other half of the picture and
  are already in `runs/2026-12-19/`.
- Anything that needs the owner's own accounts or a live Telegram line.

## Next

Each failure in the third table gets its own PR with a test that is red before,
as the issue asks. The poppler and board-number families are not mine: the
first is a one-line workflow change (or a skip when the binary is absent) and
the second is another lane's edit in flight.
