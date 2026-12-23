"""A start line that can never be delivered stops being written.

Live on the box (12-18): task 22 sat in 'partial' for hours while the ack sweep
called _ack_task every 20 to 40 seconds. Every pass wrote "Checking that now.
I'll send you the result when it's done." into app_history and logged
task_ack_not_sent, and nothing ever reached Telegram - 64 rows and counting. A
promise re-made every half minute, forever, is worse than silence: the box keeps
telling him a result is coming.

The sweep is right to speak for a task whose ack was refused - that line is the
only word that the work started, and a channel that refused once may come back.
It is wrong to do it without a bound. The attempts are counted in the store, so
a restart does not start them again, and at ACK_TRIES_MAX the task is marked
abandoned: no further sends, and a trace line that says the ack was given up on
rather than delivered.
"""
import asyncio

from stick import agent as A
from test_core import make_app


def _turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    tid = app.store.task_create("check the water filter", "check it",
                                origin_msg=1)
    return app, srv, tid


def _refusing(app):
    """Every line is refused, and the text of each one is kept."""
    sent = []

    async def refusing(text, *a, **k):
        sent.append(text)
        return 0

    app._say = refusing
    return sent


def test_a_refused_ack_is_tried_a_bounded_number_of_times(tmp_path):
    app, srv, tid = _turn(tmp_path)
    try:
        sent = _refusing(app)
        for _ in range(A.ACK_TRIES_MAX + 5):
            asyncio.run(app._ack_task(tid, origin=1,
                                      ask="check the water filter"))
        assert app.store.kv_get(f"ack_abandoned:{tid}"), "no abandoned marker"
        assert not app.store.task_acked(tid), \
            "it recorded an ack he never got"
        # one attempt can put two lines in the record (the promise and the
        # lead-in that introduces it), so the bound is on ATTEMPTS: what
        # matters is that it stops, and that it stopped well short of the 64
        # rows the box had written by the time this was found
        assert len(sent) <= 2 * A.ACK_TRIES_MAX, sent
        before = len(sent)
        for _ in range(3):
            asyncio.run(app._ack_task(tid, origin=1,
                                      ask="check the water filter"))
        assert len(sent) == before, sent
    finally:
        srv.stop()


def test_the_sweep_leaves_an_abandoned_ack_alone(tmp_path):
    """The sweep asks the same question every pass; after the bound the answer
    must be no without another send."""
    app, srv, tid = _turn(tmp_path)
    try:
        sent = _refusing(app)
        for _ in range(A.ACK_TRIES_MAX + 2):
            asyncio.run(app._ack_task(tid, origin=1, ask="check the water filter"))
        before = len(sent)
        assert app.store.kv_get(f"ack_abandoned:{tid}"), "no abandoned marker"
        for _ in range(3):
            assert asyncio.run(app._ack_task(tid, origin=1,
                                             ask="check the water filter")) is False
        assert len(sent) == before, sent
    finally:
        srv.stop()


def test_a_channel_that_comes_back_still_gets_its_line(tmp_path):
    """The bound is on a channel that keeps refusing, not on the first refusal:
    one refused send, then a working one, and the task is acked normally."""
    app, srv, tid = _turn(tmp_path)
    try:
        sent = _refusing(app)
        asyncio.run(app._ack_task(tid, origin=1, ask="check the water filter"))
        assert len(sent) == 1, sent

        # WHAT _say RETURNS, NOT A BARE ID (12-19): a send's answer now
        # carries whether it reached him (agent._Went), and a bare int is
        # read as no evidence of a delivery - so a fake returning 4242 was a
        # channel that never came back, and the test measured its own fake.
        async def working(text, *a, **k):
            sent.append(text)
            return A._Went(4242, True)

        app._say = working
        assert asyncio.run(app._ack_task(tid, origin=1,
                                         ask="check the water filter")) is True
        assert app.store.task_acked(tid)
        assert not app.store.kv_get(f"ack_abandoned:{tid}")
    finally:
        srv.stop()
