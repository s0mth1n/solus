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

FAILED_LINE = "did not change your reminders"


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


def _trace_events(app, event):
    """Every trace line with this event name, read from the log the app
    writes (the trace is the only record of a guard stepping back)."""
    import json
    try:
        lines = open(app._log_path, encoding="utf-8").read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("event") == event:
            out.append(row)
    return out


def test_the_backstop_corrects_the_reply_and_no_failure_line_follows(tmp_path):
    """THE BOX TRACE, 20:38:53 (main 12-17).

    The model's own reply was "Reminder set for Thu 17 Dec, 8:15 PM: check the
    box" - the wrong day. reminder_backstop then computed "tomorrow 8:15pm"
    and the row landed on the 18th, but the claim guard had already read the
    model's original sentence against a store that did not yet hold it, found
    nothing, and rewrote a true reply into "That reminder change did not go
    through". The backstop owns the correction; the guard must not judge the
    sentence the backstop is about to replace."""
    app, srv = _app(tmp_path, ["Reminder set for Thu 17 Dec, 8:15 PM: "
                                      "check the box"])
    try:
        said = _say(app, "remind me at 8:15 PM tomorrow to check the box")
        rows = [dict(r) for r in app.store.db.execute(
            "SELECT due FROM reminders").fetchall()] + [
            dict(r) for r in app.store.db.execute(
                "SELECT next_due AS due FROM schedules").fetchall()]
        assert rows, said
        when = datetime.fromtimestamp(rows[0]["due"],
                                      ZoneInfo(app.cfg.timezone))
        assert (when.day, when.hour) == (18, 20), (when, said)
        assert not any(FAILED_LINE in t for t in said), said
    finally:
        srv.stop()


def test_the_deferral_does_not_outlive_its_turn(tmp_path):
    """A DEFERRAL THAT NEVER RESOLVES IS A GUARD THAT STOPPED GUARDING (main
    12-17).

    Turn one really defers: his message asks for a reminder and the model's
    reply names one, so the guard steps back for the backstop. Turn two does
    not ask for a reminder, so nothing owns a correction there and the guard
    must judge the claim itself. If the deferral state survived the turn
    boundary the second turn would step back too and a false claim would go
    out unguarded; the trace says which happened."""
    app, srv = _app(tmp_path, ["Reminder set for tomorrow at 9am.",
                               "Changed your reminder to 11pm."])
    try:
        _say(app, "remind me to stretch tomorrow", mid=1)
        assert len(_trace_events(app, "reminder_claim_deferred_to_backstop")) \
            == 1, _trace_events(app, "reminder_claim_deferred_to_backstop")
        said = _say(app, "tell me the plan for tonight", mid=2)
        assert any(FAILED_LINE in t for t in said), said
        assert len(_trace_events(app, "reminder_claim_deferred_to_backstop")) \
            == 1, "the deferral outlived its turn"
        assert len(_trace_events(app, "reminder_claim_unbacked")) >= 1
    finally:
        srv.stop()
