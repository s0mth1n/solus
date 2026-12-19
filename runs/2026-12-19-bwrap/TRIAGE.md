# Triage of the CI clean run's 46 failures, 2026-12-19

The run: `ci` on `main` `28f2cc2e`, 2026-12-19T15:32Z, ubuntu-latest with
bubblewrap installed. junit: **12,348 tests, 46 failed, 18 skipped, 0 errors,
1,357s** (22m37s). The artifact is the `junit` upload of run `50505409469`.

The method is the one this issue is about: every failing node id was re-run on a
different box - this one, uid 1000, bubblewrap 0.6.1, poppler present, network
working, Python 3.10 - so a failure that does not follow the test is the
environment and a failure that follows it is the code.

**26 of the 46 do not reproduce; 20 do.**

## The 26 that pass here: the CI box, not the code

- **20 x `FileNotFoundError: 'pdftotext'`** - poppler-utils is not installed in
  CI. 16 in `test_fixes.py`, 3 in `test_doc_render_shape.py`, 1 in
  `test_rows.py`. Every one passes here where poppler is installed. The fix is
  one apt line in `.github/workflows/ci.yml` (a lane already has
  `ci/poppler-for-the-pdf-tests`), not a code change.
- **1 x `test_browser_ax.py::test_state_prints_controls_with_ids`** - "Chromium
  did not start": no browser in CI. Passes here.
- **4 that pass here but failed there, and are worth one look each** because
  they are not obviously the box:
  `test_bg_stopped::test_a_stopped_job_stays_stopped_even_if_it_leaves_an_exit_code`,
  `test_front_message_unchanged::test_the_front_message_is_byte_identical_to_the_capture`
  (the front message differs at character 19280 on CI's Python 3.11 and is
  identical here on 3.10), `test_git_global_options::test_no_known_option_is_left_out_of_both_lists`
  (CI's git is newer than the option list), and
  `test_rehearsal_poll_age::test_a_poll_that_stops_completing_is_caught_by_the_poll_age`.
  These read as version- or timing-sensitive rather than wrong, but "passes on
  one box" is not proof, so they are named here rather than dismissed.

## The 20 that reproduce: real on main, by lane

| Count | Tests | What it says | Lane |
| --- | --- | --- | --- |
| 10 | `test_comparison_numbers.py` (5), `test_score_audit.py` (5) | `docs/COMPARISON.md` disagrees with itself: doc says 144 rows, table has 143; headline weight 231 vs 229 in the table; row 144 has ten cells not nine; one marker sits on a non-matrix line; the completion count and the marker count are both off by one or two | board lane (#15, #26, #28, #61, #90) |
| 4 | `test_a_bundled_ask_keeps_its_note.py` | a bundled ask's ack does not keep the note it names; the note is not stored as the note; a note it cannot keep is still named; the reminder text swallows the note | ask-path lane |
| 2 | `test_a_job_state_with_no_call_never_reaches_him.py` | the live retry and the live sentences reach him with a job-state line that should never leave | runtime/job lane |
| 2 | `test_a_test_does_not_stub_a_module_by_assignment.py`, `test_no_test_grabs_the_ambient_loop.py` | two test files leak into every file after them: a stub by assignment, and a test borrowing the ambient loop (`test_browser_back.py:107`) | whoever owns those two files |
| 1 | `test_module_hygiene.py::test_no_top_level_name_is_defined_twice[agent.py]` | `_CLAUSE_SPLIT` is defined at `agent.py:38207` and again at `:43987` | guard lane (#111) |
| 1 | `test_silence_audit.py::test_every_end_signal_is_covered_or_named_open` | `agent.py:31931 delegate task_finish` is an end signal with no line in the audit | runtime lane |

None of the 20 sits in the sandbox, secrets, redaction, scanning or approval
surface, so this PR routes them and does not fix them: each lane's own issue is
the place a fix belongs, and a fix needs a test that bites, which is that lane's
work to show.

## What this closes and what it does not

With the 26 accounted for, the CI clean run's 46 are: 21 that need a package or a
browser in CI, 4 that are version- or timing-sensitive and named, and 20 that are
real and routed above. That is the fair hearing this issue asked for.
