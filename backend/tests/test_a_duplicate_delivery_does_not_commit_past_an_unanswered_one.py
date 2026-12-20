"""A duplicate delivery never commits the offset past an unanswered update.

The poll loop answers for an update that already has a receipt, and that
answer used to commit its own offset directly. With 10 unanswered and held
open, 20's receipt committed 21, so a restart began after 10 and 10 was never
answered at all (#242, review). The commit goes through the guard now, and the
offset stops in front of the one that has no answer.
"""
import asyncio

from solus.telegram import Telegram
from test_core import make_app, run


def _app(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01,) * 5)
    # the retry pause is real in the product and zero in a test, so nothing
    # here waits on the clock
    monkeypatch.setattr(type(app), "TURN_RETRY_PAUSE", 0.0)
    app.tg = Telegram("tok", [42], app.store)
    app.tg._offset = 0
    return app, srv


def _update(uid, mid):
    return {"update_id": uid, "message_id": mid}


def test_a_duplicate_delivery_does_not_commit_past_an_unanswered_one(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    routed, started = [], asyncio.Event()
    release = asyncio.Event()
    served = {"n": 0}
    # 20 was answered in an earlier life; 10 was not (its receipt write failed
    # there, or the process died before it).
    app.store.record_telegram_update_handled(20)

    async def poll():
        if served["n"] == 0:
            served["n"] = 1
            app.tg._offset = 21
            return [_update(10, 110), _update(20, 120)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        started.set()
        await release.wait()

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(started.wait(), timeout=2)
            for _ in range(200):
                if app.store.kv_get("tg_offset") == "21":
                    break
                await asyncio.sleep(0.01)
            # THE PROPERTY, NOT A PRINT: while 10 has no answer the offset
            # may not be past it, however many other updates were dealt with.
            assert int(app.store.kv_get("tg_offset", "0") or 0) <= 10, \
                app.store.kv_get("tg_offset")
            assert not app.store.telegram_update_handled(10)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            # the restart reads what was committed
            stored = int(app.store.kv_get("tg_offset", "0") or 0)
            print("RESTART FROM", stored)
            app.tg._offset = stored
            app.__dict__["_inbound"] = None
            # A RESTART HAS NO WORKER EITHER: the old one is still inside the
            # turn this probe is holding open, and a new loop that reused it
            # would queue the replayed update behind that turn and never
            # answer it.
            app.__dict__["_inbound_task"] = None
            app.__dict__["_inflight"] = set()
            app.__dict__["_retry"] = []
            app.__dict__["_turn_tries"] = {}
            served["n"] = 0
            task = asyncio.create_task(app._poll_loop())
            for _ in range(300):
                if routed.count(10) >= 2:
                    break
                await asyncio.sleep(0.01)
            release.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed.count(10) >= 2, f"10 never came back after the restart: {routed}"
    finally:
        srv.stop()
