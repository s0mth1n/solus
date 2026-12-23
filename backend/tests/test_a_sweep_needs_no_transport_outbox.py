"""The delivery sweep needs a transport outbox only where one exists (#312).

`_delivery_sweep` called `self.tg._flush_outbox()` unconditionally and caught
the exception. An app-only adapter (`NullTG`, wrapped by `MirrorTG` when the
app API is on) has no such method, so every pass raised AttributeError and
traced `outbox_flush_failed` - a broken flush reported on a channel that has
no outbox at all. A capability that is absent is not a failure, and asking
for it must not stop the rest of the sweep.

What is pinned here: the app-only adapter leaves no flush failure and the
sweep still delivers; a channel that owns an outbox is asked to drain it; a
real flush failure is still traced, with its stage, so the two cannot be read
as the same thing; and the skip is traced once per adapter, and again when
the adapter changes.
"""
import asyncio
import json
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


def test_the_real_app_only_adapter_is_not_a_flush_failure(tmp_path):
    """The real app-only adapter, not a stand-in: `NullTG` has no outbox.

    The sweep must not report a failed flush, the skip is recorded with the
    adapter's name, and a finished report is still delivered by the sweep.
    """
    from stick.telegram import NullTG
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.tg = NullTG()
        assert not hasattr(app.tg, "_flush_outbox"), (
            "this test needs the app-only adapter, which has no outbox")
        tid = _finished_undelivered(app)
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert not _traced(app, "outbox_flush_failed"), (
            "the app-only adapter was reported as a failed flush",
            _traced(app, "outbox_flush_failed"))
        got = _traced(app, "outbox_flush_skipped")
        assert got, "the skip was not recorded"
        assert got[-1]["adapter"] == "NullTG", got[-1]
        # the rest of the sweep ran: the report reached him
        assert app.store.task_get(tid)["delivered"], app.store.task_get(tid)
        sent = [r for r in _traced(app, "deliver_in")
                if r.get("id") == tid and r.get("ok")]
        assert sent, "the sweep recorded no successful delivery of the row"
    finally:
        srv.stop()


def test_a_real_flush_failure_is_traced_with_its_stage(tmp_path):
    """A channel that owns the method and fails is still a failed flush, and
    it says which stage it came from, so it cannot be read as the absent one."""
    class _FlushFails:
        chat_id = 1
        has_message_ids = True

        async def _flush_outbox(self):
            raise RuntimeError("transport down")

    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.tg = _FlushFails()
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        got = _traced(app, "outbox_flush_failed")
        assert got, "a real flush failure left no line"
        assert got[-1]["err"] == "RuntimeError", got[-1]
        assert got[-1]["stage"] == "delivery_sweep", got[-1]
        assert not _traced(app, "outbox_flush_skipped"), (
            "an adapter that owns the outbox was recorded as a skip")
    finally:
        srv.stop()


def test_a_channel_that_owns_an_outbox_drains_it_in_the_sweep(tmp_path):
    """The suspended adapter is `Telegram` itself, only its HTTP post faked.

    An item queued because a send failed is drained by the sweep, which is
    what "asked to drain it" has to mean.
    """
    from stick.telegram import Telegram
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tg = Telegram("tok", [1], store=app.store)
        tg.chat_id = 1
        tg.sent = []

        async def post(method, **kw):
            if method == "sendMessage":
                tg.sent.append((kw.get("json") or {}).get("text", ""))
                return {"message_id": 1}
            return {"ok": True}

        tg._post = post
        tg._threaded = lambda payload: payload
        tg._queue("A line the transport refused once.")
        assert tg._outbox, "the item was not queued"
        app.tg = tg
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert not tg._outbox, (
            "the queued item was not drained: " + repr(tg._outbox))
        assert any("refused once" in t for t in tg.sent), tg.sent
        assert not _traced(app, "outbox_flush_skipped"), (
            "a channel that owns an outbox was skipped instead of drained")
        assert not _traced(app, "outbox_flush_failed"), (
            _traced(app, "outbox_flush_failed"))
    finally:
        srv.stop()


def test_the_skip_is_traced_once_per_adapter_and_again_on_change(tmp_path):
    """The sweep runs every 20s: the skip is a fact about the adapter, not a
    drumbeat. A change back to a channel that owns an outbox, and then to one
    without, is a new fact each time and is recorded again."""
    from stick.telegram import NullTG
    seen = {"n": 0}

    class _FlushOk:
        chat_id = 1
        has_message_ids = True

        async def _flush_outbox(self):
            seen["n"] += 1

    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.tg = NullTG()
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        got = _traced(app, "outbox_flush_skipped")
        assert len(got) == 1, ("the skip was traced once per pass", got)
        assert got[0]["adapter"] == "NullTG", got[0]

        # a channel that owns the outbox: it is called and the skip is clear
        app.tg = _FlushOk()
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert seen["n"] == 1, "the channel with an outbox was not asked"
        assert len(_traced(app, "outbox_flush_skipped")) == 1, (
            "a callable flush must not trace a skip")

        # and back to app-only: a change is a new fact, traced once more
        app.tg = NullTG()
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        got = _traced(app, "outbox_flush_skipped")
        assert len(got) == 2, (
            "returning to the app-only adapter was not traced again", got)
        assert not _traced(app, "outbox_flush_failed"), (
            _traced(app, "outbox_flush_failed"))
    finally:
        srv.stop()
