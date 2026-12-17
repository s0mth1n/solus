"""Two callers must not both say the work started.

_ack_task has two: the sweep, which speaks for a task whose ack never landed,
and the delegating turn, which speaks it as the work begins. ack_pending is
written before the send and never read, so it guarded _milestone and not the
ack - each caller saw an unacked task and each spoke the same start line.

The claim is about the send, so it is its own key and it is taken before the
transport call. It also expires: a pass that died must not silence the ack it
never sent, so a stale claim is ignored rather than honoured.
"""
import asyncio

from solus import agent as A
from test_core import make_app, run


def _task(app):
    return app.store.task_create("find the fare", "find the fare",
                                 origin_msg=1)


def test_two_callers_say_the_start_line_once(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = _task(app)
    seen = []
    app.trace = lambda ev, **kw: seen.append((ev, kw))
    real = app.tg.send

    async def slow(text, **kw):
        await asyncio.sleep(0.2)        # the window both callers land in
        return await real(text, **kw)

    app.tg.send = slow

    async def both():
        return await asyncio.gather(
            app._ack_task(tid, 1, "find the fare"),
            app._ack_task(tid, 1, "find the fare"))

    try:
        run(both())
    finally:
        srv.stop()
    assert len(app.tg.sent) == 1, app.tg.sent
    assert [kw for ev, kw in seen if ev == "task_ack_in_flight"], seen


def test_a_stale_claim_does_not_silence_the_ack(tmp_path, monkeypatch):
    """A pass that died holds a claim it never used. The next pass takes it
    over rather than leaving the task unacked for good."""
    app, srv = make_app(tmp_path, [])
    tid = _task(app)
    monkeypatch.setattr(A, "ACK_CLAIM_S", 30.0)
    app.store.kv_set(f"ack_sending:{tid}", "1")     # an hour old, effectively
    try:
        run(app._ack_task(tid, 1, "find the fare"))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 1, app.tg.sent
