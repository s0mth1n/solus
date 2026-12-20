"""A turn runs off the poll loop, so he is heard while one runs (#242).

The loop used to await the whole turn on one line inside itself, so nothing he
sent during a turn was seen until it ended: a two-minute turn was two minutes
in which the poller asked Telegram nothing at all. His rule is that this chat
is always free.

What this file pins:

  - polling continues while a turn runs, and the next message is answered
    after it, in order - turns are still one at a time;
  - the offset commits the update the turn just answered, as that update's
    own offset, so a message queued behind it is never skipped;
  - a turn killed before it answers writes no receipt and no commit, so the
    update comes back and is answered after the restart;
  - a turn answered whose commit was lost is not answered twice, because the
    receipt is there.
"""
import asyncio

from solus.telegram import Telegram
from test_core import make_app, run


def _app(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01,) * 5)
    # the retry pause is real in the product and zero here: a test that waits
    # on real time is a test that gets slower with every retry it adds
    monkeypatch.setattr(type(app), "TURN_RETRY_PAUSE", 0.0)
    app.tg = Telegram("tok", [42], app.store)
    app.tg._offset = 0
    return app, srv


def _update(uid, mid):
    return {"update_id": uid, "message_id": mid}


def test_polling_continues_while_a_turn_runs(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    first_started = asyncio.Event()
    second_polled = asyncio.Event()
    release = asyncio.Event()
    routed = []
    polls = 0

    async def poll():
        nonlocal polls
        polls += 1
        if polls == 1:
            app.tg._offset = 11
            return [_update(10, 110)]
        if polls == 2:
            app.tg._offset = 21
            second_polled.set()
            return [_update(20, 120)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        if item["update_id"] == 10:
            first_started.set()
            await release.wait()

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(first_started.wait(), timeout=2)
            # THE WHOLE POINT: the second message is polled while the first
            # turn is still running, and it waits its turn rather than being
            # dropped or run beside it.
            await asyncio.wait_for(second_polled.wait(), timeout=2)
            assert polls >= 2, polls
            assert routed == [10], routed
            release.set()
            for _ in range(200):
                if routed == [10, 20]:
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed == [10, 20], routed
    finally:
        srv.stop()


def test_the_offset_commits_the_update_it_answered_not_the_highest_seen(
        tmp_path, monkeypatch):
    """Two messages arrive together. The first turn answers 10; the offset may
    then say 11 and no more, or the second message is skipped by a restart."""
    app, srv = _app(tmp_path, monkeypatch)
    seen = {}
    routed = []
    done = asyncio.Event()

    async def poll():
        if routed:
            return []
        app.tg._offset = 21          # both parsed: the highest seen is 21
        return [_update(10, 110), _update(20, 120)]

    async def route(item):
        routed.append(item["update_id"])
        if item["update_id"] == 20:
            seen["offset"] = app.store.kv_get("tg_offset", "0")
            done.set()

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(done.wait(), timeout=5)
            for _ in range(200):
                if app.store.kv_get("tg_offset") == "21":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed == [10, 20], routed
        assert seen["offset"] == "11", seen
        assert app.store.kv_get("tg_offset") == "21"
    finally:
        srv.stop()


def test_a_turn_killed_before_it_answers_replays_after_the_restart(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    routed = []
    killed = asyncio.Event()

    async def poll():
        # a provider replaying from what was actually persisted
        app.tg._offset = int(app.store.kv_get("tg_offset", "0") or 0)
        if app.tg._offset < 11:
            app.tg._offset = 11
            return [_update(10, 110)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        if len(routed) == 1:
            killed.set()
            raise asyncio.CancelledError()      # the process going away

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(killed.wait(), timeout=2)
            for _ in range(100):
                if app.__dict__.get("_inbound") and \
                        app.__dict__["_inbound"].empty():
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            # NOTHING WAS RECORDED: no receipt, and the offset never moved
            # past a message that was never answered.
            assert not app.store.telegram_update_handled(10)
            assert app.store.kv_get("tg_offset", "0") in ("", "0")
            # the restart: the same store, a working turn
            app.__dict__["_inbound"] = None
            app.__dict__["_turn_busy"] = False
            task = asyncio.create_task(app._poll_loop())
            for _ in range(300):
                if app.store.telegram_update_handled(10):
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed == [10, 10], routed
        assert app.store.telegram_update_handled(10)
        assert app.store.kv_get("tg_offset") == "11"
    finally:
        srv.stop()


def test_an_answered_message_whose_commit_was_lost_is_not_answered_twice(
        tmp_path, monkeypatch):
    """The other direction: the answer went out and the receipt was written,
    then the commit was lost. The provider sends it again; the receipt is
    what stops the second answer."""
    app, srv = _app(tmp_path, monkeypatch)
    routed = []
    done = asyncio.Event()
    commits = {"n": 0}
    real_commit = app.tg.commit_offset

    def lose_the_first_commit(upto=None):
        commits["n"] += 1
        if commits["n"] == 1:
            return                  # the commit that was lost
        real_commit(upto=upto)

    app.tg.commit_offset = lose_the_first_commit

    async def poll():
        app.tg._offset = int(app.store.kv_get("tg_offset", "0") or 0)
        if app.tg._offset < 11:
            app.tg._offset = 11
            return [_update(10, 110)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        done.set()

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(done.wait(), timeout=2)
            for _ in range(200):
                if app.store.telegram_update_handled(10):
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            assert app.store.kv_get("tg_offset", "0") in ("", "0")
            # the restart replays it and the receipt answers for it
            app.__dict__["_inbound"] = None
            task = asyncio.create_task(app._poll_loop())
            for _ in range(300):
                if app.store.kv_get("tg_offset") == "11":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed == [10], routed
        assert app.store.kv_get("tg_offset") == "11"
    finally:
        srv.stop()


def test_a_failed_turn_is_retried_and_the_offset_never_passes_it(
        tmp_path, monkeypatch):
    """A turn that raises is not swallowed (#242, review).

    It used to be: no receipt, no commit, and the next answer in the same
    batch committed past it, so a restart never saw it again. It is retried at
    the head now, and no commit may pass an update that has no answer.
    """
    app, srv = _app(tmp_path, monkeypatch)
    routed = []
    done = asyncio.Event()
    seen = {}
    first = {"n": 0}

    async def poll():
        if not routed:
            app.tg._offset = 21      # both parsed: the highest seen is 21
            return [_update(10, 110), _update(20, 120)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        if item["update_id"] == 10:
            first["n"] += 1
            if first["n"] == 1:
                raise RuntimeError("the turn blew up")
            return
        seen["offset"] = app.store.kv_get("tg_offset", "0")
        done.set()

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            await asyncio.wait_for(done.wait(), timeout=5)
            for _ in range(200):
                if app.store.kv_get("tg_offset") == "21":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed == [10, 10, 20], routed
        assert seen["offset"] == "11", seen
        assert app.store.telegram_update_handled(10)
        assert app.store.kv_get("tg_offset") == "21"
    finally:
        srv.stop()


def test_a_turn_that_keeps_failing_is_given_up_on_and_said(
        tmp_path, monkeypatch):
    """Bounded, and never silent: three tries, then a line to him, then the
    offset may move - a message that replays on every restart and fails every
    time is worse than one that is said to have failed."""
    app, srv = _app(tmp_path, monkeypatch)
    routed = []

    async def poll():
        if not routed:
            app.tg._offset = 11
            return [_update(10, 110)]
        return []

    async def route(item):
        routed.append(item["update_id"])
        raise RuntimeError("always blows up")

    said = []
    app._say_soon = lambda line: said.append(line)
    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            for _ in range(400):
                if app.store.kv_get("tg_offset") == "11":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        assert routed == [10, 10, 10], routed
        assert any("could not finish answering" in b for b in said), said
        assert app.store.telegram_update_handled(10)
        assert app.store.kv_get("tg_offset") == "11"
    finally:
        srv.stop()


def test_a_receipt_that_cannot_be_written_does_not_strand_the_update(
        tmp_path, monkeypatch):
    """The mark lifts in a finally (#242, review).

    A receipt that raised used to leave the id in flight for ever: every
    redelivery was dropped as a duplicate and the poller spun against the API
    with the offset stuck. Now the write is retried like any failed turn and
    the mark always lifts.
    """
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
    real_trace = app.trace

    def trace(name, **kw):
        if name == "duplicate_update_in_flight_dropped":
            dropped["n"] += 1
        return real_trace(name, **kw)

    app.trace = trace

    async def poll():
        app.tg._offset = int(app.store.kv_get("tg_offset", "0") or 0)
        if app.tg._offset < 11:
            app.tg._offset = 11
            return [_update(10, 110)]
        return []

    async def route(item):
        routed.append(item["update_id"])

    app.tg.poll = poll
    app._route = route
    try:
        async def go():
            task = asyncio.create_task(app._poll_loop())
            for _ in range(400):
                if app.store.kv_get("tg_offset") == "11":
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
        # A REDELIVERY THAT LANDS WHILE THE UPDATE IS IN FLIGHT IS SUPPOSED to
        # be dropped; what must not happen is the livelock, where every
        # redelivery is dropped for ever because the mark never lifts. The
        # poll here is more aggressive than a real provider, which advances
        # its own offset, so a handful is normal and dozens is the defect.
        assert dropped["n"] < 5, dropped
        assert app.store.telegram_update_handled(10)
        assert app.store.kv_get("tg_offset") == "11"
        assert routed == [10, 10], routed      # the failed turn was retried
    finally:
        srv.stop()
