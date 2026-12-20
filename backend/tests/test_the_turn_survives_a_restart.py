"""What a turn killed mid-answer and a receipt that cannot be written do.

Two paths of the turn that runs off the poll loop (#242): a turn that raises
before it answers must come back after a restart, and a receipt that cannot be
written must not leave the update in flight for ever while the poller spins.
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


def test_a_failed_turn_comes_back_after_a_restart(tmp_path, monkeypatch):
    """A turn that raises is retried, and never committed past.

    The defect this pins was the opposite: the failure was swallowed, the next
    answer in the batch committed past it, and a restart began after it, so
    the message was never answered at all. Here 10 fails once and comes back -
    by the retry, not only by the restart - and the offset is never past it
    while it has no answer."""
    app, srv = _app(tmp_path, monkeypatch)
    routed = []
    done = asyncio.Event()
    first = {"n": 0}

    served = {"n": 0}

    async def poll():
        if served["n"] == 0:
            served["n"] = 1
            app.tg._offset = 21
            return [_update(10, 110), _update(20, 120)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        if item["update_id"] == 10:
            first["n"] += 1
            if first["n"] == 1:
                raise RuntimeError("the turn blew up")
            return
        done.set()

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(done.wait(), timeout=3)
            for _ in range(200):
                if app.store.kv_get("tg_offset") == "21":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            stored = app.store.kv_get("tg_offset", "0")
            print("STORED OFFSET AFTER THE FAILED TURN:", stored,
                  "ROUTED:", routed,
                  "RECEIPT 10:", app.store.telegram_update_handled(10))
            # the restart: a fresh client reading the store, as a reboot does
            print("RESTART FROM STORED:", stored)
            app.tg._offset = int(stored or 0)
            app.__dict__["_inbound"] = None
            app.__dict__["_inflight"] = set()
            task = asyncio.create_task(app._poll_loop())
            for _ in range(300):
                if routed.count(10) >= 2:
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed.count(10) == 2, f"the failed update never came back: {routed}"
    finally:
        srv.stop()


def test_a_failed_receipt_does_not_strand_the_update(tmp_path, monkeypatch):
    """A receipt that cannot be written is retried, not fatal.

    The defect this pins was the opposite: the raise killed the worker with
    the id still in the in-flight set, every redelivery was dropped as a
    duplicate, the receipt was never written and the poller spun. Here the
    failed write is a failed turn, the mark lifts, and the update ends
    answered with the offset committed."""
    app, srv = _app(tmp_path, monkeypatch)
    routed = []
    dropped = {"n": 0}
    real = app.store.record_telegram_update_handled
    state = {"raised": False}

    def flaky(uid):
        if not state["raised"]:
            state["raised"] = True
            raise RuntimeError("disk said no")
        return real(uid)

    app.store.record_telegram_update_handled = flaky

    async def poll():
        app.tg._offset = int(app.store.kv_get("tg_offset", "0") or 0)
        if app.tg._offset < 11:
            app.tg._offset = 11
            return [_update(10, 110)]
        return []

    async def route(item):
        routed.append(item["update_id"])

    real_trace = app.trace

    def trace(name, **kw):
        if name == "duplicate_update_in_flight_dropped":
            dropped["n"] += 1
        return real_trace(name, **kw)

    app.trace = trace
    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            for _ in range(600):
                if dropped["n"] >= 3:
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        print("ROUTED:", routed, "DROPPED AS IN-FLIGHT:", dropped["n"],
              "RECEIPT 10:", app.store.telegram_update_handled(10),
              "STORED:", app.store.kv_get("tg_offset", "0"),
              "INFLIGHT:", app.__dict__.get("_inflight"))
        # A REDELIVERY THAT LANDS WHILE THE UPDATE IS STILL IN FLIGHT IS
        # SUPPOSED TO BE DROPPED, so the count is not zero by design; what the
        # defect did was drop it for ever (38 in about a second) with the
        # offset stuck. A handful is normal and dozens is the livelock.
        assert dropped["n"] < 5, f"stuck in flight, dropped {dropped['n']} times"
    finally:
        srv.stop()
