"""A finished background job closes the row that started it.

Live 12-19: task 44 sat at status running with result None two and a half
minutes after a 45-second command had finished, delivered 0. The ending was
announced - the processes loop says one line per job that ends - and the row
was left open, because nothing linked the registry row to the task that
started it: bgjob.start recorded the command, the log and the pid, and no
owner.

So the registry carries its owner now (ctx.task_id, set by the worker that
builds the context), and the processes pass closes the row with the same line
he was sent.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick import agent as A  # noqa: E402
from stick import bgjob  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4})


def test_the_registry_row_carries_the_task_that_started_it(tmp_path):
    """Without the owner nothing can close the row."""
    src = Path(bgjob.__file__).read_text(encoding="utf-8")
    assert '"task": int(task) if task else None,' in src
    assert "task=None) -> dict:" in src
    tsrc = Path(__import__("stick.tools", fromlist=["x"]).__file__).read_text(
        encoding="utf-8")
    assert 'task=getattr(ctx, "task_id", None),' in tsrc


def test_a_finished_job_closes_its_running_task(tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    try:
        tid = app.store.task_create("background job", "sleep 45")
        assert app.store.task_get(tid)["status"] == "running"
        # THE ROW CARRIES WHAT THE ENDING WAS (#313): the row a job really
        # hands over comes from bgjob.status() and names its state and its
        # exit code. A row with neither is not evidence that anything
        # finished, and the closer no longer reads one as a success.
        app._close_job_task({"id": "521996", "task": tid,
                             "status": "finished", "exit_code": 0},
                            "#521996 finished. It ran: sleep 45. Ran for 45s.")
        row = app.store.task_get(tid)
        assert row["status"] == "done", row
        got = app.store.db.execute(
            "SELECT result FROM tasks WHERE id=?", (tid,)).fetchone()
        assert "finished" in (got["result"] or ""), got["result"]
    finally:
        srv.stop()


def test_a_task_that_is_already_finished_is_not_reopened(tmp_path):
    app, srv = _app(tmp_path)
    try:
        tid = app.store.task_create("background job", "sleep 5")
        app.store.task_finish(tid, "failed", "it did not start", [])
        app._close_job_task({"id": "7", "task": tid}, "#7 finished.")
        assert app.store.task_get(tid)["status"] == "failed"
    finally:
        srv.stop()


def test_a_job_with_no_owner_closes_nothing(tmp_path):
    """A call that returns without raising is not the claim. The claim is
    that the row is untouched, so the row is read before and after: an
    implementation that closes the newest running row when it has no owner
    would pass a test that only called the function."""
    app, srv = _app(tmp_path)
    try:
        tid = app.store.task_create("background job", "sleep 9")

        def _row():
            return app.store.db.execute(
                "SELECT status, result FROM tasks WHERE id=?",
                (tid,)).fetchone()
        before = _row()
        assert before["status"] == "running", dict(before)
        app._close_job_task({"id": "9"}, "#9 finished.")   # must not raise
        after = _row()
        assert after["status"] == "running", dict(after)
        assert after["result"] == before["result"], dict(after)
    finally:
        srv.stop()


def test_the_processes_pass_calls_it(tmp_path):
    src = Path(A.__file__).read_text(encoding="utf-8")
    assert "self._close_job_task(res, _line)" in src


def test_a_recovery_line_does_not_invent_a_cause():
    """Live 12-19: the box spoke "I restarted after the process ended on its
    own" when systemd had restarted it. An exit status is not a cause."""
    from stick import unitrecord
    said = unitrecord.line({"ok": True, "result": "exit-code", "status": 0})
    assert "on its own" not in said, said
    assert "cannot tell you whether it ended by itself" in said, said
    assert "status 0" in said, said
