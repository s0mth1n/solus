"""The skip notice's crash boundaries, and that a notice is said once (#286).

The plan's failure is silent, so these tests inject the two crashes the plan
names rather than reading the shape of the stored state:

1. between the advance and the notice - a spent slot with nothing owed;
2. between an accepted send and the receipt - a notice he may already have
   seen, sent again.

The last test counts messages, not states: the difference between testing the
record and testing the behaviour.
"""
import asyncio
import time

import pytest

from solus.store import Store
from test_core import make_app

from test_cron_manage import _tick


def _skip_ready(app):
    """Quiet hours are not this file's subject; the stale slot is."""
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    return app


def _owed(store):
    return [n for n in store.skip_notices() if n.get("state") != "delivered"]


def test_a_failed_notice_write_leaves_the_slot_unspent(tmp_path, monkeypatch):
    """THE FIRST CRASH: the advance must not commit without its notice.

    The kv write is made to fail at the seam. With two separate writes the
    advance stayed committed and `next_due` moved on, so the job was skipped
    and nobody was told - exactly what review proved by injecting the same
    failure. Here both writes are one transaction, so the advance rolls back
    with the notice and the slot is still due on the next pass.
    """
    now = time.time()
    app, srv = make_app(tmp_path, [])
    _skip_ready(app)
    sid = app.store.schedule_add(3600, now - 2 * 86400, "water the plants")
    before = app.store.schedule_get(sid)["next_due"]

    def boom(rows):
        raise RuntimeError("kv write failed at the seam")
    monkeypatch.setattr(Store, "_skip_trim", staticmethod(boom))
    _tick(app)
    assert app.store.schedule_get(sid)["next_due"] == before, (
        "the advance committed without its notice: next_due moved and the "
        "slot was spent with nothing owed")
    assert _owed(app.store) == [], app.store.skip_notices()
    monkeypatch.undo()

    # the slot is still due, so the next pass records the notice and says it
    _tick(app)
    rows = app.store.skip_notices()
    assert len(rows) == 1, rows
    assert rows[0]["state"] == "delivered", rows
    said = [b for k, b in app.tg.sent if k == "text" and "missed" in b]
    assert len(said) == 1 and "water the plants" in said[0], said
    srv.stop()


def test_a_restart_between_acceptance_and_the_receipt_does_not_resend(
        tmp_path):
    """THE SECOND CRASH: a claim that outlived its process is not a retry.

    The send was accepted and the box stopped before the receipt was written,
    so whether he saw it is unknown. Recovery marks it and the walk does not
    repeat it: no second message for one skipped slot.
    """
    now = time.time()
    app, srv = make_app(tmp_path, [])
    _skip_ready(app)
    sid = app.store.schedule_add(3600, now - 2 * 86400, "water the plants")

    async def refuse(t, reply_to=None, buttons=None, chat_id=None):
        return None
    app.tg.send = refuse
    _tick(app)
    owed = _owed(app.store)
    assert len(owed) == 1, app.store.skip_notices()
    key = owed[0]["key"]
    # the send was accepted, the receipt never got written
    assert app.store.skip_notice_claim(key), app.store.skip_notices()
    assert [n["state"] for n in app.store.skip_notices()] == ["sending"], \
        app.store.skip_notices()
    srv.stop()

    app2, srv2 = make_app(tmp_path, [])
    _skip_ready(app2)
    _tick(app2)
    states = [n["state"] for n in app2.store.skip_notices()]
    assert states == ["uncertain"], states
    said = [b for k, b in app2.tg.sent if k == "text" and "missed" in b]
    assert said == [], said
    # and it stays unrepeated on the next pass
    _tick(app2)
    assert [n["state"] for n in app2.store.skip_notices()] == ["uncertain"]
    assert [b for k, b in app2.tg.sent if k == "text" and "missed" in b] == []
    srv2.stop()


def test_an_owed_notice_is_not_evicted_by_the_bound(tmp_path):
    """A notice still owed survives the trim; only deliveries are trimmed."""
    app, srv = make_app(tmp_path, [])
    owed_key = app.store.skip_notice_record(1, 1000.0, "missed 08:00", 2000.0)
    for i in range(Store.SKIP_NOTICES_KEPT + 10):
        k = app.store.skip_notice_record(2, 1000.0 + i, f"old {i}", 2000.0)
        app.store.skip_notice_state(k, "delivered")
    keys = [n["key"] for n in app.store.skip_notices()]
    assert owed_key in keys, "an owed notice was evicted by the trim"
    delivered = [n for n in app.store.skip_notices()
                 if n.get("state") == "delivered"]
    assert len(delivered) <= Store.SKIP_NOTICES_KEPT, len(delivered)
    srv.stop()


def test_one_skipped_slot_is_one_message(tmp_path):
    """The behaviour, not the state: a working transport gets one sentence."""
    now = time.time()
    app, srv = make_app(tmp_path, [])
    _skip_ready(app)
    app.store.schedule_add(3600, now - 2 * 86400, "water the plants")
    _tick(app)
    _tick(app)
    _tick(app)
    said = [b for k, b in app.tg.sent if k == "text" and "missed" in b]
    assert len(said) == 1, said
    assert "water the plants" in said[0], said[0]
    srv.stop()


def test_a_send_that_may_have_landed_is_uncertain_not_pending(tmp_path):
    """A send can answer nothing and still record doubt (#286 review).

    The Telegram surface returns no result with `_last_ambiguous` set - a
    timeout, or a read that died after the request went. That is not a
    refusal: only a known refusal is owed again, and treating this one as
    pending is the case that turns "I might have sent it" into a duplicate in
    his chat.
    """
    now = time.time()
    app, srv = make_app(tmp_path, [])
    _skip_ready(app)
    app.store.schedule_add(3600, now - 2 * 86400, "water the plants")

    async def maybe(t, reply_to=None, buttons=None, chat_id=None):
        app.tg._last_ambiguous = True
        return None
    app.tg.send = maybe
    _tick(app)
    states = [n["state"] for n in app.store.skip_notices()]
    assert states == ["uncertain"], states
    _tick(app)
    assert [n["state"] for n in app.store.skip_notices()] == ["uncertain"]
    assert [b for k, b in app.tg.sent if k == "text" and "missed" in b] == []
    srv.stop()


def test_a_blocked_notice_does_not_hold_the_due_schedules(tmp_path):
    """A first notice that blocks must not stop a due schedule firing.

    The skip site used to await the notice straight after the transaction, so
    a slow first attempt held the next schedule behind it - the head-of-line
    blocking the scheduler work exists to remove. Here the transport blocks
    until the test releases it, and a due job must fire anyway.
    """
    now = time.time()
    app, srv = make_app(tmp_path, [])
    _skip_ready(app)
    app.store.schedule_add(3600, now - 2 * 86400, "water the plants")
    fired = []
    release = asyncio.Event()

    async def blocked(t, reply_to=None, buttons=None, chat_id=None):
        await release.wait()
        return 7
    app.tg.send = blocked
    real_fire = app._run_schedule_job if hasattr(app, "_run_schedule_job") \
        else None
    orig_trace = app.trace

    def spy(event, **kw):
        if event in ("schedule_fired", "schedule_run_add"):
            fired.append(event)
        return orig_trace(event, **kw)
    app.trace = spy
    # a second job, due now, whose fire is the thing that must not wait
    due = app.store.schedule_add(3600, now - 1, "the due job")
    _tick(app, seconds=2.0)
    release.set()
    assert due, "the due job exists"
    # the notice was still in flight or already queued, and the loop kept going
    assert app.store.schedule_get(due)["next_due"] > now, (
        "the due schedule did not advance while the notice was blocked")
    srv.stop()
