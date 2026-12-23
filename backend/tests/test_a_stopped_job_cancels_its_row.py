"""A stopped detached job cancels the row that started it (issue #235).

A detached job outlives the worker that started it - that is what detached
means - so the sweep in stop_all() over live workers never saw its row: the
job was killed, the registry said "stopped", and the task still read running
with result None, a task the app would show as never moving. Measured before:
a task row, one detached job with task=<that row>, no live worker, then
app.stop_all() returned 1, bgjob.status() said stopped, and the row still read
{'status': 'running', 'result': None}.

The finish belongs where both stop paths meet - bgjob.stop_many(), which
stop_all()'s sweep and a stop by id both pass through - so the two cannot
disagree. bgjob has no store, so the app registers the one function that can
finish a row.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick import bgjob  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4})


def _ws(store: str) -> str:
    """A working folder BELOW the store, never the store itself: a job whose
    cwd is the data dir is refused on purpose."""
    p = os.path.join(store, "ws")
    os.makedirs(p, exist_ok=True)
    return p


def _wait_status(jid, data_dir, want, seconds=15.0):
    """Wait for a status, and return the last one seen."""
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == want:
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


def _wait_running(jid, data_dir, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        st = bgjob.status(jid, data_dir=data_dir)
        if st.get("status") == "running":
            return st
        time.sleep(0.05)
    return bgjob.status(jid, data_dir=data_dir)


def _row(app, tid):
    got = app.store.db.execute(
        "SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()
    return {"status": got["status"], "result": got["result"]}


def test_stop_all_cancels_the_row_of_a_detached_job_with_no_worker(tmp_path):
    """The measured shape: the job is stopped, and the row it owns is over."""
    app, srv = _app(tmp_path)
    try:
        d = str(app.cfg.data_dir)
        tid = app.store.task_create("background job", "sleep 30")
        rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d), task=tid)
        assert _wait_running(rec["id"], d).get("status") == "running"
        # no worker holds this row: a detached job outlives the one that
        # started it, which is exactly why the old sweep missed it
        assert not app.workers, app.workers

        stopped = run(app.stop_all())
        assert stopped >= 1, stopped
        # WAIT FOR THE STATE THIS ASSERTS (12-20, #272). With a third state, a
        # stop whose sandbox is still carrying the token reads "stopping" for
        # a moment; asking the instant after stop_all is the shape #253 fixed
        # in the other stop tests.
        st = _wait_status(rec["id"], d, "stopped")
        assert st["status"] == "stopped", st
        row = _row(app, tid)
        assert row["status"] == "cancelled", row
        assert "stopped" in (row["result"] or "").lower(), row
    finally:
        srv.stop()


def test_a_stop_by_id_cancels_the_same_row(tmp_path):
    """The direct call and the command agree: both go through stop_many()."""
    app, srv = _app(tmp_path)
    try:
        d = str(app.cfg.data_dir)
        tid = app.store.task_create("background job", "sleep 30")
        rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d), task=tid)
        assert _wait_running(rec["id"], d).get("status") == "running"

        bgjob.stop(rec["id"], data_dir=d)
        # WAIT FOR THE STOP TO SETTLE (12-20, #272). The row is closed only
        # once the sandbox is confirmed gone; until then the job reads
        # "stopping", which is neither stopped nor lost. Reading the row the
        # instant after the call is the shape #253 fixed elsewhere.
        st = _wait_status(rec["id"], d, "stopped")
        assert st["status"] == "stopped", st
        row = _row(app, tid)
        assert row["status"] == "cancelled", row
        assert "stopped" in (row["result"] or "").lower(), row
    finally:
        srv.stop()


def test_a_job_with_no_owner_cancels_nothing(tmp_path):
    """A stop that closes some other row would pass a test that only counted
    finishes, so the rows are read before and after."""
    app, srv = _app(tmp_path)
    try:
        d = str(app.cfg.data_dir)
        tid = app.store.task_create("not this job's", "sleep 30")
        rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d))   # no task=
        assert _wait_running(rec["id"], d).get("status") == "running"
        before = _row(app, tid)

        bgjob.stop(rec["id"], data_dir=d)
        assert _row(app, tid) == before
    finally:
        srv.stop()


def test_a_row_that_already_ended_is_not_reopened_or_rewritten(tmp_path):
    """A worker's own cancel finishes the row first; the job's stop must not
    write a second ending over it."""
    app, srv = _app(tmp_path)
    try:
        d = str(app.cfg.data_dir)
        tid = app.store.task_create("background job", "sleep 30")
        rec = bgjob.start("sleep 30", data_dir=d, cwd=_ws(d), task=tid)
        assert _wait_running(rec["id"], d).get("status") == "running"
        app.store.task_finish(tid, "failed", "it did not start", [])
        before = _row(app, tid)

        bgjob.stop(rec["id"], data_dir=d)
        assert _row(app, tid) == before
    finally:
        srv.stop()
