"""One reaper decision, callable on its own.

The loop sleeps a hard 15 seconds before its first decision, so nothing
could drive it: with the literal put back at the call site and _turn_alive
left intact, every test in the suite stayed green. These call the body once.

Every cancelled-ness check here happens INSIDE the event loop, because
asyncio.run cancels whatever is left when it returns: a task inspected after
the loop reads as cancelled whether or not the reaper touched it, which is a
test that passes for the wrong reason. The first cut of these tests did
exactly that.
"""
import asyncio


def _app(tmp_path):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 2,
                                   "front": []})
    return app, srv


def _hold(app, stale_by):
    """A front task in flight and a watchdog refreshed stale_by seconds ago."""
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(asyncio.sleep(30))
    app._front_tasks.add(task)
    app._turn_started = loop.time()
    app._turn_progress = loop.time() - stale_by
    return task


def test_a_live_turn_is_not_dropped(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        async def go():
            task = _hold(app, 1)
            dropped = await app._reap_once()
            await asyncio.sleep(0)
            # inside the loop: asyncio.run cancels leftovers on the way out
            return dropped, task.cancelled()
        dropped, cancelled = run(go())
        assert dropped is False
        assert not cancelled
        assert app._turn_started is not None
    finally:
        srv.stop()


def test_a_turn_past_the_grace_is_dropped_and_said(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        async def go():
            task = _hold(app, app.cfg.front_timeout + 100)
            dropped = await app._reap_once()
            await asyncio.sleep(0)
            return dropped, task.cancelled()
        dropped, cancelled = run(go())
        assert dropped is True
        assert cancelled
        assert app._turn_started is None
        said = " ".join(str(s) for s in app.tg.sent)
        assert "went silent past its limit" in said
    finally:
        srv.stop()


def test_the_reaper_asks_turn_alive_rather_than_its_own_comparison(tmp_path):
    """The coupling, held rather than written: with the grace at 300 a
    watchdog 100 seconds past the cap is alive, and with 45 it is dead. A
    re-inlined `cap + 45` at the call site fails the first case."""
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        cap = app.cfg.front_timeout
        app.REAPER_GRACE_S = 300.0

        async def alive():
            task = _hold(app, cap + 100)
            dropped = await app._reap_once()
            await asyncio.sleep(0)
            return dropped, task.cancelled()
        dropped, cancelled = run(alive())
        assert dropped is False, "the reaper did not follow REAPER_GRACE_S"
        assert not cancelled

        app.REAPER_GRACE_S = 45.0

        async def dead():
            task = _hold(app, cap + 100)
            dropped = await app._reap_once()
            await asyncio.sleep(0)
            return dropped, task.cancelled()
        dropped, cancelled = run(dead())
        assert dropped is True
        assert cancelled
    finally:
        srv.stop()
