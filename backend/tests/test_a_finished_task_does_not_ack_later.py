"""A start line belongs to a running task, not to whatever turn is current.

Live 12-19: two acks from earlier, already finished tasks arrived ahead of an
unrelated answer - "Working on delegate this to a background task: count
(revised) now." and "Working on count_letters_hello now." The line says the
work has started; by the time it went out the work had ended minutes before,
and it was read as the answer in progress.

The sweep asked only whether an ack had ever been sent. A task that finished
before its ack went out - a fast one, or one whose ack was refused - stayed on
that list for a day, and the next pass said the start line into the current
conversation. The row is the authority now, in the query and again at the
send.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402


def _finished_unacked(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("delegate this to a background task: count "
                                "(revised)", "count the letters", origin_msg=5)
    app.store.task_finish(tid, "done", "count_letters_hello", [])
    app.store.db.execute("UPDATE tasks SET ack_sent=0, delivered=0,"
                         " created=? WHERE id=?", (time.time() - 120, tid))
    app.store.db.commit()
    return app, srv, tid


def test_the_sweep_does_not_ack_a_task_that_has_ended(tmp_path):
    app, srv, tid = _finished_unacked(tmp_path)
    try:
        run(app._delivery_sweep())
        said = [b for k, b in app.tg.sent if k == "text"]
        assert not [s for s in said if "Working on" in s], said
    finally:
        srv.stop()


def test_the_list_the_sweep_reads_leaves_it_out(tmp_path):
    app, srv, tid = _finished_unacked(tmp_path)
    try:
        rows = [r["id"] for r in app.store.tasks_unacked(60 * 60 * 24)]
        assert tid not in rows, rows
    finally:
        srv.stop()


def test_a_running_task_still_gets_its_start_line(tmp_path):
    app, srv, tid = _finished_unacked(tmp_path)
    try:
        app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                             (tid,))
        app.store.db.commit()
        rows = [r["id"] for r in app.store.tasks_unacked(60 * 60 * 24)]
        assert tid in rows, rows
        run(app._ack_task(tid, 5, "count the letters"))
        said = [b for k, b in app.tg.sent if k == "text"]
        assert [s for s in said if "Working on" in s], said
    finally:
        srv.stop()
