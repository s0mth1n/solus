"""Rule 74 (VISION, Trust): one job being locked out does not stop the
others, and the report names which job is blocked and why.

Two halves, both pinned here through the worker path:

- a job that ends blocked is not a success, and its report names the missing
  access (the composed sentence at `agent.py:35544`, not the worker's own
  words);
- the next job in the same process still runs and still finishes.

Nothing pinned either half: `_blocked_worker_result` had no test of its own,
so a change that replaced the composed sentence with a constant would have
left the suite green while the owner stopped being told what to grant.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_fixes import make_app, run  # noqa: E402

BLOCKED = ("I cannot download the statement without the hdfc login.\n"
           "STATUS: BLOCKED")


def test_a_blocked_job_names_what_is_missing_and_the_next_job_still_runs(
        tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [],
        "worker": [
            {"content": BLOCKED},
            {"content": "Two and two is four."},
        ]})
    try:
        a = app.store.task_create("Bank statement",
                                  "download the hdfc statement")
        run(app._worker_run(a, "Bank statement",
                            "download the hdfc statement"))
        row_a = dict(app.store.task_get(a))
        assert row_a["status"] == "blocked", row_a["status"]
        needs = app.store.access_manifest(a)["needs"]
        assert [n["label"] for n in needs] == ["hdfc login"], needs
        said = [t for k, t in app.tg.sent if k == "text"]
        assert any("Blocked: I need hdfc login" in t for t in said), said
        assert any("granted" in t.lower() for t in said), said

        b = app.store.task_create("Sum", "what is 2+2")
        run(app._worker_run(b, "Sum", "what is 2+2"))
        row_b = dict(app.store.task_get(b))
        assert row_b["status"] == "done", row_b["status"]
        said = [t for k, t in app.tg.sent if k == "text"]
        assert any("four" in t.lower() for t in said), said
    finally:
        srv.stop()
