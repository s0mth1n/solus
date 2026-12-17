"""A partial task with a result and nothing delivered is silence.

Live on the box (12-18): task 22, "Install check a71493: answer", sat in
'partial' for hours. The worker had reported part of the work, the result was in
the row, delivered stayed 0, and no sweep spoke for it: tasks_undelivered listed
'done' and 'blocked' only, and the stuck sweep lists 'running' only. So a task
that reached a terminal state holding a result never reached him, and nothing
said so - which is how a task can sit in 'partial' for hours without the box
noticing.

The list is the boot sweep's input, so the assertion is on the list rather than
on a send: a partial with a result and delivered=0 is in it, and one that has
been delivered is not.
"""
import time

from test_core import make_app


def _partial(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    tid = app.store.task_create("check the water filter", "check it",
                                origin_msg=1)
    app.store.task_finish(tid, "partial", "half of it is done", [])
    return app, srv, tid


def test_a_partial_with_a_result_and_no_delivery_is_listed(tmp_path):
    app, srv, tid = _partial(tmp_path)
    try:
        rows = app.store.tasks_undelivered(time.time())
        assert [r["id"] for r in rows] == [tid], rows
        assert rows[0]["status"] == "partial", rows
    finally:
        srv.stop()


def test_a_partial_that_was_delivered_is_not_listed(tmp_path):
    app, srv, tid = _partial(tmp_path)
    try:
        app.store.task_mark_delivered(tid)
        rows = [r for r in app.store.tasks_undelivered(time.time())
                if r["id"] == tid]
        assert not rows, rows
    finally:
        srv.stop()
