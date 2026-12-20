"""A denial composed before the write is stale once the write lands (#284).

The claim guard runs before the backstop, so a model line like "Scheduled." can
be judged against a store that does not yet hold the reminder and replaced with
"nothing was written". The backstop then writes the row and the reply path
merges both sentences into one message: the true ack and a denial of it. He
cannot tell which is true, and the true one is the first.

WHAT THIS FILE PINS, AND WHAT IT DOES NOT. On this build the guard defers to
the backstop on the issue's own turn (`reminder_claim_deferred_to_backstop`),
so the denial is not produced through the turn here - the turn-level shape
reproduces on the build the issue measured, not on this one. What is pinned is
the mechanism the fix adds, at its own boundary and with the real row: the
backstop writes, reads the row back (this turn's reminder id, due time, text
and originating message), marks the denial stale for that message only, and
the reply path drops exactly that sentence. Remove the mark or the drop and
these red.

The negative control is the other half of the rule: a write that reports no
row produces no acknowledgement, and a denial with no row behind it is left
alone, because that one is true.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus.agent import REMINDER_NO_WRITE  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 20, 22, 5, tzinfo=IST)
ASK = "remind me to stretch in 3 minutes"
ASK_ID = 7


def _app(tmp_path, fail_write=False):
    app, srv = make_app(tmp_path, {"front": [{"content": "Scheduled."}],
                                   "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    app._current_msg_id = ASK_ID
    if fail_write:
        app.store.reminder_add = lambda *a, **k: None
    return app, srv


def _rows(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT id, due, text, msg_id FROM reminders").fetchall()]


def test_a_denial_composed_before_the_write_is_dropped(tmp_path):
    app, srv = _app(tmp_path)
    try:
        # the guard judged before the row existed and put its denial in the
        # reply; the backstop then writes the reminder his words asked for
        asyncio.run(app._reminder_backstop(ASK, REMINDER_NO_WRITE))
        rows = _rows(app)
        assert len(rows) == 1, rows
        assert [r["msg_id"] for r in rows] == [ASK_ID], rows
        out = app._stale_denial_dropped(REMINDER_NO_WRITE, ASK_ID)
        assert out == "", out
    finally:
        srv.stop()


def test_another_messages_denial_is_left_alone(tmp_path):
    """The drop is scoped to the message whose row was written: a denial about
    some other turn is not this write's to remove."""
    app, srv = _app(tmp_path)
    try:
        asyncio.run(app._reminder_backstop(ASK, REMINDER_NO_WRITE))
        assert _rows(app), "the reminder was not written"
        other = ASK_ID + 1
        assert app._stale_denial_dropped(REMINDER_NO_WRITE, other) == \
            REMINDER_NO_WRITE
    finally:
        srv.stop()


def test_a_write_that_did_not_land_keeps_the_denial_and_no_ack(tmp_path):
    """The control the plan asks for: force the write to fail, and the true
    correction survives with no success acknowledgement beside it."""
    app, srv = _app(tmp_path, fail_write=True)
    try:
        asyncio.run(app._reminder_backstop(ASK, REMINDER_NO_WRITE))
        assert _rows(app) == [], _rows(app)
        assert app._stale_denial_dropped(REMINDER_NO_WRITE, ASK_ID) == \
            REMINDER_NO_WRITE
        held = getattr(app, "_reminder_ack_lines", {}) or {}
        assert not held, held
        sent = [b for k, b in app.tg.sent if k == "text"]
        assert not any("Reminder set for" in b for b in sent), sent
    finally:
        srv.stop()
