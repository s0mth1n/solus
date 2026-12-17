"""A start line that was refused does not leave the task waiting for it.

_ack_task sets ack_pending:{task_id} before the send, so a worker whose first
tool call lands in that window stays quiet: the ack IS the progress line. Every
path that decides the ack will not be sent clears the flag - the docstring on
_ack_pending_clear says so, "every path ... so there is one place to look" -
except the refused send. So a refused start line left the flag set for the
life of the task: _milestone saw "1" and stayed quiet, and he got neither the
ack nor the milestone that would have followed it.
"""

import asyncio

from test_core import make_app


def _turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    tid = app.store.task_create("check the water filter", "check it",
                                origin_msg=1)
    return app, srv, tid


def _refuse(app):
    """Every line is refused: _ack_task sends exactly one, its own start line."""
    async def refusing(text, *a, **k):
        return 0

    app._say = refusing


def test_a_refused_start_line_does_not_leave_the_flag_set(tmp_path):
    app, srv, tid = _turn(tmp_path)
    try:
        _refuse(app)
        ok = asyncio.run(app._ack_task(tid, origin=1,
                                       ask="check the water filter"))
        flag = str(app.store.kv_get(f"ack_pending:{tid}") or "")
        acked = app.store.task_acked(tid)
    finally:
        srv.stop()
    assert ok is False, "a refused line is not an ack that went out"
    assert flag == "", (
        "the flag that keeps the milestone quiet outlived a refused ack, so "
        "this task can never say anything about itself again")
    assert acked is False, "a refused ack was recorded as delivered"


def test_a_start_line_that_lands_clears_the_flag_and_records_the_ack(tmp_path):
    app, srv, tid = _turn(tmp_path)
    try:
        ok = asyncio.run(app._ack_task(tid, origin=1,
                                       ask="check the water filter"))
        flag = str(app.store.kv_get(f"ack_pending:{tid}") or "")
        acked = app.store.task_acked(tid)
    finally:
        srv.stop()
    assert ok is True
    assert flag == "", flag
    assert acked is True, "a delivered ack was not recorded"
