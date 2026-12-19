"""The beat works what is waiting (issue #163).

_heartbeat_once is the only caller of _drain_pending_work, the only code that
works an ask held while no model was reachable - and nothing called it, so the
ask stayed queued for good. The loop the agent runs called heartbeat.tick()
only, which never touches pending_work.
"""

import asyncio

from solus.store import Store


def test_the_beat_works_an_ask_held_while_no_model_was_reachable(tmp_path):
    from test_fixes import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "The boiler is fine."}]})
    try:
        app.store.pending_work_add("what about the boiler", 3)
        assert app.store.pending_work_count() == 1
        called = []
        real = app._heartbeat_once

        async def rec():
            called.append(1)
            await real()

        app._heartbeat_once = rec

        async def go():
            app.cfg.heartbeat_minutes = 0
            app.cfg.quiet_start = 0
            app.cfg.quiet_end = 0
            app._stopping = False
            task = asyncio.create_task(app._heartbeat_loop())
            for _ in range(200):
                await asyncio.sleep(0.02)
                if called and app.store.pending_work_count() == 0:
                    break
            app._stopping = True
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        asyncio.run(go())
        assert called, "the heartbeat loop never called _heartbeat_once"
        assert app.store.pending_work_count() == 0, \
            "the ask held while no model was reachable is still queued"
    finally:
        srv.stop()
