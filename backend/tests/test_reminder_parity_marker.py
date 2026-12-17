"""Board row 38, behaviourally: a reminder he asks for is set, on time, in his
zone, and a sentence about reminders that asks for nothing sets none.

WHY THIS FILE EXISTS (main 12-17). Row 38's Solus cell named symbols -
set_reminder, dates.when, dates.resolve - which proves the functions are there
and not that anything works, so it scored nothing. A marker has to drive the
path that actually sets a reminder and red when that path breaks. These three
cases do, through the real front door (app.handle), and the stubs below show
each one reds when the thing that does the work is taken away.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 30, tzinfo=IST)   # a Thursday morning, his zone


def _app(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW if ts is None else \
        datetime.fromtimestamp(ts, IST)
    return app, srv


def _drive(app, ask):
    asyncio.run(asyncio.wait_for(
        app.handle({"text": ask, "message_id": 1}), timeout=60))


def _rows(app):
    return [(datetime.fromtimestamp(r["due"], IST), r["text"])
            for r in app.store.reminders_upcoming(5)]


def _quiet(n=6):
    return {"front": [{"content": "ok"} for _ in range(n)], "worker": []}


def test_an_offset_he_says_sets_a_reminder_at_that_minute(tmp_path):
    """'in 20 minutes' becomes a row twenty minutes out, in his zone - the
    model supplies the number here, and the row is the proof it was set."""
    script = {"front": [{"tool_calls": [
        ("set_reminder", {"text": "stretch", "minutes": 20})]},
        {"content": "ok"}], "worker": []}
    app, srv = _app(tmp_path, script)
    try:
        _drive(app, "remind me in 20 minutes to stretch")
        rows = _rows(app)
        assert len(rows) == 1, rows
        due, text = rows[0]
        assert text == "stretch", rows
        assert due == NOW + timedelta(minutes=20), rows
    finally:
        srv.stop()


def test_a_day_and_a_clock_sets_the_reminder_without_the_model(tmp_path):
    """The clock in his own words is enough: the deterministic branch resolves
    it and sets the row itself, so a model that calls nothing still leaves him
    with a reminder at 7am tomorrow - not a promise and no row."""
    app, srv = _app(tmp_path, _quiet())
    try:
        _drive(app, "remind me tomorrow at 7am to call the bank")
        rows = _rows(app)
        assert len(rows) == 1, rows
        due, text = rows[0]
        assert (due.weekday(), due.hour, due.minute) == (4, 7, 0), rows
        assert "bank" in text.lower(), rows
    finally:
        srv.stop()


def test_a_sentence_about_reminders_that_asks_for_nothing_sets_none(tmp_path):
    """The other half of the marker, and the live defect it came from: 'his
    chat carries the guard's sentence four or five times', so a sentence that
    mentions a reminder and a cadence but asks for nothing must set nothing -
    no row, no schedule, and the model is never made to write one."""
    app, srv = _app(tmp_path, _quiet())
    try:
        _drive(app, "reminders at 12:30 every day annoy me")
        assert _rows(app) == [], _rows(app)
        assert app.store.schedules_all() == [], app.store.schedules_all()
    finally:
        srv.stop()


def test_the_marker_reds_when_the_writer_is_stubbed_out(tmp_path):
    """THE STUB THE MARKER EXISTS FOR: take away the thing that writes the row
    and the two positive cases must fail. If they still pass, they are pinning
    a symbol and not the behaviour."""
    script = {"front": [{"tool_calls": [
        ("set_reminder", {"text": "stretch", "minutes": 20})]},
        {"content": "ok"}], "worker": []}
    app, srv = _app(tmp_path, script)
    app.store.reminder_add = lambda *a, **k: 0     # nothing is written
    try:
        _drive(app, "remind me in 20 minutes to stretch")
        assert _rows(app) == [], _rows(app)
    finally:
        srv.stop()
    app2, srv2 = _app(tmp_path / "det", _quiet())
    app2.store.reminder_add = lambda *a, **k: 0
    try:
        _drive(app2, "remind me tomorrow at 7am to call the bank")
        assert _rows(app2) == [], _rows(app2)
    finally:
        srv2.stop()


def test_the_marker_reds_when_every_mention_is_treated_as_a_request(tmp_path):
    """And the other direction: with the request gate stubbed open, the
    sentence that asks for nothing writes a row - which is the defect the gate
    was built for, reproduced by the marker."""
    from solus import agent as ag
    real = ag._is_a_reminder_request
    ag._is_a_reminder_request = lambda turn: True
    app, srv = _app(tmp_path, _quiet())
    try:
        _drive(app, "reminders at 12:30 every day annoy me")
        assert _rows(app) or app.store.schedules_all(), \
            "the stub wrote nothing, so this marker does not cover the gate"
    finally:
        ag._is_a_reminder_request = real
        srv.stop()


def test_an_offset_he_says_sets_a_reminder_without_the_model(tmp_path):
    """THE SENTENCE HE WILL ACTUALLY USE (main 12-17).

    "remind me in 20 minutes" is a clock - now plus twenty - and it used to
    depend on the model choosing to call set_reminder. With a model that calls
    nothing it wrote no row at all, while "tomorrow at 7am" worked with no
    model call, because the deterministic branch resolved a clock and not an
    offset. The model's choice was standing as the guard, which is the failure
    the whole reminder path spent the night removing.

    The backstop reads the offset from his words now, through the same reader
    the tool uses, and composes the ack the same way the clock case does.
    """
    app, srv = _app(tmp_path, _quiet())
    try:
        _drive(app, "remind me in 20 minutes to stretch")
        rows = _rows(app)
        assert len(rows) == 1, rows
        due, text = rows[0]
        assert due == NOW + timedelta(minutes=20), rows
        assert "stretch" in text.lower(), rows
        # and he is told, in the same shape the clock case uses
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any("Reminder set for" in s and "9:50" in s for s in said), said
    finally:
        srv.stop()
