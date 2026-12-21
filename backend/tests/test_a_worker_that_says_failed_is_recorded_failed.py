"""A worker that reports STATUS: FAILED is recorded as failed, not done
(issue #318).

The prompt offers DONE / PARTIAL / BLOCKED, and the parser knew those three.
A worker that wrote

    STATUS: FAILED - the source page would not load

kept the raw line in its report, was recorded `done`, and the sentence to the
owner gained "(The worker did not report whether it finished.)" - while
STATUS: BLOCKED in the same build gave a blocked row and "The work is
blocked." FAILED was simply not parsed where BLOCKED was.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402

from solus import agent as A  # noqa: E402

REPORT = ("I tried the source page twice and it would not load.\n"
          "STATUS: FAILED - the source page would not load")


def test_the_parser_knows_failed():
    declared, rest = A._split_status(REPORT)
    assert declared == "failed", declared
    assert "STATUS:" not in rest, rest
    assert "would not load" in rest


def test_the_parser_still_knows_the_three_it_had():
    for word in ("DONE", "PARTIAL", "BLOCKED"):
        declared, _rest = A._split_status(f"I did it. STATUS: {word}")
        assert declared == word.lower(), (word, declared)


def test_a_failed_report_lowers_the_row():
    status, text, declared = A._one_verdict("done", REPORT)
    assert status == "failed", status
    assert declared == "failed", declared
    assert "STATUS:" not in text, text


def test_a_worker_that_says_failed_leaves_a_failed_row(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": REPORT}]})
    try:
        tid = app.store.task_create("read the page",
                                    "read the page and summarise it")
        run(app._worker_run(tid, "read the page",
                            "read the page and summarise it"))
        assert app.store.task_get(tid)["status"] == "failed"
        got = app.store.db.execute(
            "SELECT result FROM tasks WHERE id=?", (tid,)).fetchone()
        assert "STATUS:" not in (got["result"] or ""), got["result"]
    finally:
        srv.stop()


def test_a_failed_report_keeps_the_reason_in_the_row_and_in_the_sentence(
        tmp_path):
    """#384: the verdict was parsed and the REASON went with it.

    The worker's whole report was "STATUS: FAILED - the source page would not
    load, so no prices". Parsing FAILED (the fix for #318) drops the note on a
    status line, which is right for DONE and wrong for FAILED: there the note
    is the only thing he needs. The row came back empty and the sentence said
    the job stopped partway with nothing to act on - worse than before FAILED
    was parsed, when the raw line at least stayed in the report.

    This is the assertion the #318 tests did not make: they checked the status
    and that "STATUS:" was gone, and never that the reason survived.
    """
    report = "STATUS: FAILED - the source page would not load, so no prices"
    app, srv = make_app(tmp_path, {"worker": [{"content": report}]})
    try:
        tid = app.store.task_create("read the page",
                                    "read the page and summarise it")
        run(app._worker_run(tid, "read the page",
                            "read the page and summarise it"))
        row = app.store.db.execute(
            "SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["status"] == "failed", dict(row)
        assert row["result"] == "the source page would not load, so no prices", (
            "the row lost the worker's reason: " + repr(row["result"]))
        said = [t for k, t in app.tg.sent if k == "text"]
        assert said, "nothing was said about the failed task"
        line = said[-1]
        assert "would not load" in line, (
            "the sentence names no cause: " + repr(line))
        assert "failed" in line.lower(), (
            "the sentence does not say the job failed: " + repr(line))
        assert "try it again" in line.lower(), (
            "a retry is offered with nothing to act on: " + repr(line))
    finally:
        srv.stop()


def test_a_stopped_job_names_its_title_as_a_title():
    """#384, second half: "read the page stopped partway" splices his ask into
    the sentence, so it reads as though the ask itself stopped."""
    from solus.agent import _stopped_line
    line = _stopped_line("read the page", "the source page would not load")
    assert line.startswith('The job "read the page" stopped partway: '), line
    assert "would not load" in line, line
    assert _stopped_line("", "") == ("That stopped partway. Say the word "
                                     "and I'll try it again.")
