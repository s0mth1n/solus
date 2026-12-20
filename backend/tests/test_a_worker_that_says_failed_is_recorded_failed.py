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
