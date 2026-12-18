"""A list the worker wrote one item per line arrives as a list (main 12-19).

Live, at c1630950: the ask was "a short list of three colours, one per line,
with a blank line before the list". The worker answered 38 characters with
four newlines, the result was handed off at 24, and what he read was one
sentence. Two flatteners sat between the hand-off and the send, and neither
was the claim guard: _back_out_claim rejoined every delivered report with
single spaces whether or not it had a claim to answer, and _report_reply
rejoined the sentences it kept with a newline of its own choosing, which took
every blank line and every indent inside a code fence with it.

This test is the shape he asked for, end to end through the worker loop.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402

ASK = ("a short list of three colours, one per line, with a blank line "
       "before the list")
ANSWER = "Verified:\n\n1. red\n2. green\n3. blue\n\nSTATUS: DONE"


def _drive(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": ANSWER}] * 4,
                                   "front": []})
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    tid = app.store.task_create("Colours", ASK)
    run(app._worker_run(tid, "Colours", ASK))
    said = [b for k, b in app.tg.sent if k == "text"]
    srv.stop()
    return app, tid, events, said


def test_the_three_lines_are_still_three_lines(tmp_path):
    app, tid, events, said = _drive(tmp_path)
    body = "\n".join(said)
    assert "1. red" in body and "2. green" in body and "3. blue" in body, said
    assert "1. red\n2. green\n3. blue" in body, said
    # the blank line before the list is part of what he asked for
    assert "Verified:\n\n1. red" in body, said
    # nothing was rewritten on the way: the same number in and out
    shapes = [(f.get("where"), f.get("before"), f.get("after"))
              for e, f in events if e == "text_shape"]
    assert shapes, "the shape trace is how this was found; it must be there"
    assert not [s for s in shapes if s[1] != s[2] and s[0] != "split_status"], \
        shapes


def test_the_run_is_still_done_and_the_status_line_never_reaches_him(tmp_path):
    app, tid, events, said = _drive(tmp_path)
    assert app.store.task_get(tid)["status"] == "done"
    assert "STATUS:" not in "\n".join(said), said
