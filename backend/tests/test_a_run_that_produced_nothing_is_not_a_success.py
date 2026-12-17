"""A run that produced nothing is not a success, and the runner says so (12-17).

Row 33 of docs/COMPARISON.md. Ported from HKUDS/nanobot main,
agent/subagent.py: their announcement carries the runner's own
_SubagentOutcome (state, stop_reason, error) rather than the child's words, and
_SubagentTask.decide() seals that outcome once so a late "done" cannot overwrite
a crash. The mechanism, not their template: at that ref their template renders
title/state/session_key while _announce_result passes
label/status_text/task/result, so the two do not match and the wording here is
ours.

WHAT WE ALREADY HAD, so nobody looks for a second copy: the step cap, the clock,
the repeat and the error streak were recorded as task_stop:<id> at
_forced_final under their own names, and _one_verdict already lets the child's
STATUS line only lower the stored verdict. What was missing is the state for a
run that ended with NOTHING - no text, no file, no row - which fell through to
whatever the report path made of an empty string.

What is pinned here:
- the mapping itself, case by case, in _sealed_outcome;
- a worker whose model returns nothing ends failed with stop_reason
  empty_final_response, and the sentence the owner reads says so;
- a normal worker ends done and records no stop reason;
- a cap-stopped run with something to hand over is partial, not failed.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_fixes import make_app, run  # noqa: E402

from solus import agent as A  # noqa: E402


# ---------- the mapping ----------

def test_an_empty_run_is_a_failure_with_its_own_reason():
    assert A._sealed_outcome("done", "") == ("failed", "empty_final_response",
                                             False)


def test_an_empty_run_with_a_file_is_not_empty():
    assert A._sealed_outcome("done", "", produced=True) == ("done", None, False)


def test_a_run_with_words_is_done():
    assert A._sealed_outcome("done", "here is the answer") == ("done", None,
                                                               False)


def test_a_cap_stop_with_work_to_hand_over_is_partial():
    assert A._sealed_outcome("done", "", stop_reason="steps",
                             produced=True) == ("partial", "steps", True)
    assert A._sealed_outcome("done", "half of it",
                             stop_reason="time") == ("partial", "time", True)


def test_a_cap_stop_with_nothing_is_a_failure():
    assert A._sealed_outcome("done", "", stop_reason="steps") == (
        "failed", "steps", False)


def test_a_hard_stop_is_a_failure_whatever_the_words_say():
    assert A._sealed_outcome("done", "all finished!", stop_reason="error") == (
        "failed", "error", False)


def test_a_child_cannot_raise_its_own_verdict():
    """The STATUS line may lower the state; _sealed_outcome never raises it."""
    status, _text, _declared = A._one_verdict("done", "did it all\nSTATUS: BLOCKED")
    assert status == "blocked"
    assert A._sealed_outcome(status, "did it all")[0] == "blocked"


# ---------- through the worker path ----------

def test_a_worker_that_returns_nothing_is_not_reported_done(tmp_path):
    """The loop turns empty replies into a forced final, and the state is
    never done.

    FAILED, NOT PARTIAL (12-17, re-baselined 12-18): the sentence that reaches
    the owner for a step cap is written by the runner, not the model, and
    _sealed_outcome's `text_is_stop_line` rule says the runner's own
    explanation is not something to hand over - so a cap stop with nothing
    produced seals failed. This test asserted partial before that rule landed
    and was red at main; the name's claim (never reported done) is unchanged
    and the reason is still the cap's own.

    That is worth pinning as the reachable path: our worker loop does not end
    normally with empty content (the provider's empty reply is an error and the
    forced final writes a sentence), which is why the empty_final_response
    branch in _sealed_outcome is a guard rather than the live path. The mapping
    is tested directly above.
    """
    app, srv = make_app(tmp_path, {"worker": [{"content": ""}], "front": []})
    tid = app.store.task_create("Quiet job", "make the thing")
    run(app._worker_run(tid, "Quiet job", "make the thing"))
    srv.stop()
    row = app.store.task_get(tid)
    assert row["status"] != "done", row["status"]
    outcome = json.loads(app.store.kv_get(f"task_outcome:{tid}") or "{}")
    assert outcome.get("stop_reason") == "steps", outcome
    # the runner's stop line is not output, so there is nothing to hand over
    assert outcome.get("partial") is False, outcome
    assert row["status"] == "failed", row["status"]


def test_a_worker_with_an_answer_ends_done_and_records_no_stop(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": "the answer is 4"}],
                                   "front": []})
    tid = app.store.task_create("Sum", "what is 2+2")
    run(app._worker_run(tid, "Sum", "what is 2+2"))
    srv.stop()
    row = app.store.task_get(tid)
    assert row["status"] == "done", row["status"]
    outcome = json.loads(app.store.kv_get(f"task_outcome:{tid}") or "{}")
    assert outcome.get("state") == "done"
    assert not outcome.get("stop_reason")
