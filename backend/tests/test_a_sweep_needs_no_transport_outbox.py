"""The delivery sweep needs a transport outbox only where one exists (#312).

`_delivery_sweep` called `self.tg._flush_outbox()` unconditionally and caught
the exception. An app-only adapter has no such method, so every pass raised
AttributeError and traced `outbox_flush_failed` - a broken flush reported on a
channel that has no outbox, and the phone lane spent a night reading that line
as the cause of a 75-second hold. A capability that is absent is not a
failure, and asking for it must not stop the rest of the sweep.

What is pinned here: the app-only adapter leaves no flush failure and the
sweep still delivers; a channel that owns an outbox is asked to drain it; and
a real flush failure is still traced, with the stage, so the two cannot be
read as the same thing.
"""
import asyncio
import json
import os
import time

from test_core import make_app, run

REPORT = "The archive is offline."


def _finished_undelivered(app):
    tid = app.store.task_create("Archive outline", "Outline it")
    app.store.task_finish(tid, "done", REPORT, [])
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 120, tid))
    app.store.db.commit()
    return tid


def _traced(app, event):
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == event:
                    out.append(row)
    except OSError:
        pass
    return out


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_the_real_app_only_adapter_is_not_a_flush_failure(tmp_path):
    """The plan's adapter, not a stand-in: `NullTG` is what app-only mode runs.

    No `_flush_outbox` on it, so the sweep must not report a failed flush -
    and a report persisted before the reconnect must still reach him on the
    sweep after it, which is the behaviour the capability guard exists to let
    happen.
    """
    from solus.telegram import NullTG
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    # the hour the suite runs at is not this test's subject
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        app.tg = NullTG()
        assert not hasattr(app.tg, "_flush_outbox"), (
            "this test needs the real app-only adapter, which has no outbox")
        tid = _finished_undelivered(app)
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert not _traced(app, "outbox_flush_failed"), (
            "the real app-only adapter was reported as a failed flush")
        got = _traced(app, "outbox_flush_skipped")
        assert got, "the skip was not recorded"
        assert got[-1]["adapter"] == "NullTG", got[-1]
        # the sweep did its work: the persisted report reached him
        assert app.store.task_get(tid)["delivered"], app.store.task_get(tid)
    finally:
        srv.stop()


def test_a_persisted_event_survives_the_reconnect_and_is_delivered(tmp_path):
    """A report written before the channel came back is delivered after it.

    The row is persisted in the store, so this is a real event across a
    restart rather than an in-memory fixture: the first sweep runs on an
    adapter that refuses, the box comes back, and the same row goes out on
    the second.
    """
    from solus.telegram import NullTG
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        app.tg = NullTG()
        # the report is persisted, and the box stops before any sweep runs -
        # a restart, not a fixture
        tid = _finished_undelivered(app)
        assert not app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()
    # the box comes back on the same store, app-only again
    app2, srv2 = make_app(tmp_path, {"front": [], "worker": []})
    app2.cfg.quiet_start = app2.cfg.quiet_end = app2._local_now().hour
    try:
        app2.tg = NullTG()
        run(asyncio.wait_for(app2._delivery_sweep(), 30))
        assert app2.store.task_get(tid)["delivered"], app2.store.task_get(tid)
        assert not _traced(app2, "outbox_flush_failed")
    finally:
        srv2.stop()


def test_the_real_channel_drains_a_queued_item_in_the_sweep(tmp_path):
    """The supported channel, with a fake transport underneath the real one.

    The adapter is `Telegram` itself - the one that owns `_flush_outbox` - and
    only its HTTP post is faked. An item queued because a send failed must be
    drained by the sweep, which is what "asked to drain it" has to mean.
    """
    from solus.telegram import Telegram
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        tg = Telegram("tok", [1], store=app.store)
        tg.chat_id = 1
        tg.sent = []

        async def post(method, json=None, **kw):
            if method == "sendMessage":
                tg.sent.append((json or {}).get("text", ""))
                return {"message_id": 1}
            return {"ok": True}
        tg._post = post
        tg._threaded = lambda payload: payload
        item = tg._queue("A line the transport refused once.")
        assert tg._outbox, "the item was not queued"
        app.tg = tg
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert not tg._outbox, ("the queued item was not drained: "
                                + repr(tg._outbox))
        assert any("refused once" in t for t in tg.sent), tg.sent
        assert not _traced(app, "outbox_flush_skipped"), (
            "a channel that owns an outbox was skipped instead of drained")
        assert item is not None
    finally:
        srv.stop()


def test_a_real_flush_failure_is_still_traced(tmp_path):
    """The other half: an adapter that owns an outbox and cannot drain it is
    a failure, and it is recorded as one - with the stage, so it cannot be
    confused with the absent-capability case."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    # the hour the suite runs at is not this test's subject
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        async def flush(force=False):
            raise RuntimeError("outbox is closed")
        app.tg._flush_outbox = flush
        _finished_undelivered(app)
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        got = _traced(app, "outbox_flush_failed")
        assert got, "a real flush failure was not traced"
        assert got[-1]["stage"] == "delivery_sweep", got[-1]
        assert got[-1]["err"] == "RuntimeError", got[-1]
        # the sweep continues past it
        assert _texts(app), "the sweep stopped at the flush failure"
    finally:
        srv.stop()


def test_a_change_back_to_a_no_outbox_adapter_traces_again(tmp_path):
    """The round trip NullTG -> Telegram -> NullTG is two facts, not one.

    The name is compared against the last skipped adapter, so without clearing
    it on the outbox path the return wrote nothing and a reader could not tell
    app-only mode had resumed.
    """
    from solus.telegram import NullTG, Telegram
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        app.tg = NullTG()
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert len(_traced(app, "outbox_flush_skipped")) == 1
        tg = Telegram("tok", [1], store=app.store)
        tg.chat_id = 1

        async def post(method, json=None, **kw):
            return {"message_id": 1, "ok": True}
        tg._post = post
        tg._threaded = lambda payload: payload
        app.tg = tg
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert len(_traced(app, "outbox_flush_skipped")) == 1, (
            "an adapter that owns an outbox must not record a skip")
        app.tg = NullTG()
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert len(_traced(app, "outbox_flush_skipped")) == 2, (
            "the return to a no-outbox adapter traced nothing")
    finally:
        srv.stop()
