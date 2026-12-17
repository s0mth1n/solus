"""A refusal must not let the claim outlive the attempt.

The claim excludes a second caller in the same moment. The retry bound has its
own owner: the tries counter, which writes ack_abandoned at ACK_TRIES_MAX. When
the claim was left behind by a refused send, every sweep pass inside the window
backed off, the counter never reached its bound, ack_abandoned was never
written, and the ack was silenced for good - the failure the stale-claim test
was written to prevent, arrived at by a different road.

This is the interaction between the mutex and the ack bound, which neither
branch's own tests could see.
"""
from solus import agent as A
from test_core import make_app, run


def _task(app):
    return app.store.task_create("find the fare", "find the fare",
                                 origin_msg=1)


def test_a_refusing_channel_still_reaches_the_bound(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = _task(app)

    async def refuse(text, **kw):
        return 0                    # the channel refuses every send

    app.tg.send = refuse
    try:
        for _ in range(A.ACK_TRIES_MAX):
            run(app._ack_task(tid, 1, "find the fare"))
    finally:
        srv.stop()
    assert app.store.kv_get(f"ack_abandoned:{tid}"), \
        "the tries never reached their bound"
    assert app.store.kv_get(f"ack_tries:{tid}") == str(A.ACK_TRIES_MAX)


def test_a_concurrent_second_caller_is_still_excluded(tmp_path):
    """The claim still does its own job: two callers in the same moment are
    one send, even though a refusal releases the claim."""
    import asyncio

    app, srv = make_app(tmp_path, [])
    tid = _task(app)
    real = app.tg.send

    async def slow(text, **kw):
        await asyncio.sleep(0.2)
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
