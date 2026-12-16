"""Two failures driven on the live box at 01:45 on 17 Dec (main 12-17).

1. "remind me at 8:15 PM tomorrow to check the box" was set for TODAY. The
   clock was read right and the day word after it was dropped, so the
   reminder landed on the wrong day in the plainest sentence a person writes.
2. The next message got "That reminder change did not go through - your
   reminders are unchanged" while the reminder existed. A false failure line
   is worse than silence: it tells him not to check.
"""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from test_core import make_app, run

FAILED_LINE = "did not go through"


def _app(tmp_path, replies):
    app, srv = make_app(tmp_path, {"front": [{"content": r} for r in replies]})
    app._local_now = lambda *a, **k: datetime(
        2026, 12, 17, 1, 45, tzinfo=ZoneInfo(app.cfg.timezone))
    return app, srv


def _say(app, text, mid=1):
    async def go():
        await app.handle({"text": text, "message_id": mid})
        await asyncio.sleep(1.0)
    run(go())
    return [t for k, t in app.tg.sent if k == "text"]


def test_the_day_word_after_the_clock_is_kept(tmp_path):
    """It is 01:45 on the 17th. "at 8:15 PM tomorrow" is the 18th."""
    app, srv = _app(tmp_path, ["ok"])
    try:
        said = _say(app, "remind me at 8:15 PM tomorrow to check the box")
        rows = [dict(r) for r in app.store.db.execute(
            "SELECT due, text FROM reminders WHERE fired=0").fetchall()]
        assert rows, said
        when = datetime.fromtimestamp(rows[0]["due"],
                                      ZoneInfo(app.cfg.timezone))
        assert (when.day, when.hour, when.minute) == (18, 20, 15), (when, said)
    finally:
        srv.stop()


def test_a_reminder_that_exists_is_not_reported_as_failed(tmp_path):
    """The next turn's reply names the reminder he already has. It exists, so
    the reply must stand - no "did not go through"."""
    app, srv = _app(tmp_path, ["ok", "Your reminder is set for 8:15 PM "
                                      "tomorrow."])
    try:
        _say(app, "remind me at 8:15 PM tomorrow to check the box", mid=1)
        assert app.store.db.execute(
            "SELECT COUNT(*) FROM reminders WHERE fired=0").fetchone()[0] == 1
        said = _say(app, "thanks", mid=2)
        assert not any(FAILED_LINE in t for t in said), said
    finally:
        srv.stop()



def test_the_live_turn_says_it_once(tmp_path):
    """THE LIVE TURN, DRIVEN THE WAY IT RAN (12-17, 20:13:31-32 UTC, ids
    105-107): the model sets the reminder, then its own reply calls it a
    change. Two assistant rows came out of one request - the true ack and
    "That reminder change did not go through" - because a new row did not
    back a change claim.

    Driven through app.handle with a scripted tool call, and bounded, so a
    stuck run fails here instead of waiting."""
    app2, srv2 = make_app(tmp_path, {"front": [
        {"tool_calls": [("set_reminder", {"text": "check the box",
                                          "when": "tomorrow at 8:15pm"})]},
        {"content": "Changed your reminder to 8:15 PM tomorrow."},
    ]})
    app2._local_now = lambda *a, **k: datetime(
        2026, 12, 17, 1, 45, tzinfo=ZoneInfo(app2.cfg.timezone))
    try:
        async def go():
            await asyncio.wait_for(app2.handle({
                "text": "remind me at 8:15 PM tomorrow to check the box",
                "message_id": 1}), timeout=30)
            await asyncio.sleep(1.0)
        run(go())
        said = [t for k, t in app2.tg.sent if k == "text"]
        rows = [dict(r) for r in app2.store.db.execute(
            "SELECT due FROM reminders").fetchall()]
        assert len(rows) == 1, (rows, said)
        when = datetime.fromtimestamp(rows[0]["due"],
                                      ZoneInfo(app2.cfg.timezone))
        assert (when.day, when.hour, when.minute) == (18, 20, 15), (when, said)
        assert not any(FAILED_LINE in t for t in said), said
    finally:
        srv2.stop()


def test_a_claim_about_a_reminder_that_exists_is_not_a_failure(tmp_path):
    """THE LIVE SHAPE ON THE NEW BUILD (12-17, ids 130-131, same second).

    The guard judges the TURN's delta: a reply that names a reminder set a
    moment before - a retry, or the next turn - reads as a change with no
    row above the watermark, so the true ack and a false failure go out
    together. The store is the authority on whether the reminder exists, not
    this turn's arithmetic."""
    app, srv = _app(tmp_path, ["Changed your reminder to 8:15 PM tomorrow."])
    try:
        app.store.reminder_add(
            datetime(2026, 12, 18, 20, 15,
                     tzinfo=ZoneInfo(app.cfg.timezone)).timestamp(),
            "check the box", msg_id=1)
        # "thanks" is special-cased before the guard; this is an ordinary
        # turn whose reply happens to name the reminder
        said = _say(app, "sounds good")
        assert not any(FAILED_LINE in t for t in said), said
    finally:
        srv.stop()
