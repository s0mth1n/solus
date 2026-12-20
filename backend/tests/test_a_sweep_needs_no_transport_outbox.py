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


def test_an_app_only_adapter_is_not_a_flush_failure(tmp_path):
    """No _flush_outbox on the adapter: no failure line, and the sweep still
    does its work."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    # the hour the suite runs at is not this test's subject
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        assert not hasattr(app.tg, "_flush_outbox"), (
            "this test needs an adapter without a transport outbox")
        tid = _finished_undelivered(app)
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert not _traced(app, "outbox_flush_failed"), (
            "a channel with no outbox was reported as a failed flush")
        assert _traced(app, "outbox_flush_skipped"), "the skip was not recorded"
        # and the sweep itself still ran: the finished row reached him
        assert app.store.task_get(tid)["delivered"], app.store.task_get(tid)
        assert any(REPORT in t for t in _texts(app)), _texts(app)
    finally:
        srv.stop()


def test_a_channel_that_owns_an_outbox_is_asked_to_drain_it(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    # the hour the suite runs at is not this test's subject
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    try:
        calls = []

        async def flush(force=False):
            calls.append(force)
        app.tg._flush_outbox = flush
        run(asyncio.wait_for(app._delivery_sweep(), 30))
        assert len(calls) == 1, calls
        assert not _traced(app, "outbox_flush_failed")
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
