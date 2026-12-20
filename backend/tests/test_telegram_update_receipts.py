"""Durable Telegram update receipts and ordered replay."""

import asyncio

from solus.store import Store
from test_core import make_app, run


def test_receipts_survive_restart_and_are_bounded_by_age_and_count(tmp_path):
    st = Store(str(tmp_path))
    now = 1_000_000.0
    st.record_telegram_update_handled(10, now=now)
    assert st.telegram_update_handled(10, now=now + 1)
    st.close()

    st = Store(str(tmp_path))
    assert st.telegram_update_handled(10, now=now + 1)
    assert not st.telegram_update_handled(10, now=now + 86401)
    for i in range(st.TELEGRAM_RECEIPT_MAX + 1):
        st.record_telegram_update_handled(1000 + i, now=now + 2 + i)
    assert st.db.execute(
        "SELECT count(*) FROM telegram_update_receipts").fetchone()[0] == 4096
    assert not st.telegram_update_handled(1000, now=now + 5000)
    assert st.telegram_update_handled(1001, now=now + 5000)
    st.record_telegram_update_handled(9000, now=now + 90000)
    assert st.db.execute(
        "SELECT count(*) FROM telegram_update_receipts").fetchone()[0] == 500
    st.close()


def test_duplicate_update_after_409_is_not_routed_twice(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01,) * 5)
    calls = 0
    next_poll = asyncio.Event()
    routed = []
    from solus.telegram import Telegram
    app.tg = Telegram("tok", [42], app.store)
    owner = app.tg.owner_id
    update = {"update_id": 71, "message": {
        "message_id": 99, "text": "hello", "from": {"id": owner},
        "chat": {"id": owner, "type": "private"}}}

    async def post(method, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return [update]
        if calls == 2:
            raise RuntimeError("HTTP 409 Conflict")
        if calls == 3:
            return [update]
        next_poll.set()
        return []

    async def no_sleep(_seconds):
        return None

    async def route(item):
        routed.append(item["update_id"])

    app.tg._post = post
    app._route = route
    monkeypatch.setattr("solus.telegram.asyncio.sleep", no_sleep)
    try:
        async def exercise():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(next_poll.wait(), timeout=2)
            # THE COMMIT IS ITS OWN STEP AFTER THE RECEIPT (#242), so wait for
            # it rather than assuming it landed with the receipt.
            for _ in range(200):
                if app.store.kv_get("tg_offset") == "72":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(exercise())
        assert routed == [71]
        assert app.store.telegram_update_handled(71)
        assert app.store.kv_get("tg_offset") == "72"
    finally:
        srv.stop()


def test_interrupted_batch_replays_unfinished_updates_in_order(tmp_path,
                                                               monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01,) * 5)
    app.tg._offset = 0
    items = [{"update_id": 81, "message_id": 181},
             {"update_id": 82, "message_id": 182}]
    polls = 0
    routed = []
    second_done = asyncio.Event()

    async def poll():
        nonlocal polls
        polls += 1
        app.tg._offset = 83
        if polls <= 2:
            return list(items)
        return []

    async def route(item):
        routed.append(item["update_id"])
        if item["update_id"] == 82 and routed.count(82) == 1:
            raise RuntimeError("interrupted before route completed")
        if item["update_id"] == 82:
            second_done.set()

    app.tg.poll = poll
    # the commit names the update it is about (#242), so the fake takes it
    app.tg.commit_offset = lambda upto=None: app.store.kv_set(
        "tg_offset", str(app.tg._offset if upto is None else upto))
    app.tg.rollback_offset = lambda: setattr(
        app.tg, "_offset", int(app.store.kv_get("tg_offset", "0") or 0))
    app._route = route
    try:
        async def exercise():
            task = asyncio.create_task(app._poll_supervisor())
            await asyncio.wait_for(second_done.wait(), timeout=2)
            # THE RECEIPT LANDS AFTER THE ROUTE RETURNS, and the offset is
            # committed after the whole batch, so waiting on the offset alone
            # could cancel the task in the window between the two and fail on
            # a receipt that was never going to be written yet. Wait for the
            # receipt itself: that is what this test is about.
            for _ in range(200):
                if (app.store.kv_get("tg_offset") == "83"
                        and app.store.telegram_update_handled(82)):
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(exercise())
        assert routed == [81, 82, 82]
        assert app.store.telegram_update_handled(81)
        assert app.store.telegram_update_handled(82)
        assert app.store.kv_get("tg_offset") == "83"
    finally:
        srv.stop()
