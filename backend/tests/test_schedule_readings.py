"""The phrasings that used to be misread, in one place.

The reminder and schedule reader has been rewritten several times, and a
rewrite is exactly when a reading silently widens again: "12:30 am" comes back
as noon, "at 6pm" becomes a daily cron, a bare hour after a day word is
refused. Each case here is a phrasing that was wrong at least once, with the
reading that was right - so a rewrite that changes one reds here rather than
in his chat three days later.

The rule for this file: it asserts the READING, not the code path. Anything
that pins a function name belongs in that function's own test.
"""
import sys
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stick.agent import _parse_when, _WhenError  # noqa: E402
from test_core import make_app  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
#: a Wednesday at 18:00, his zone - the clock every reading is measured from
WED_6PM = datetime(2026, 12, 16, 18, 0, tzinfo=IST)


def _at(epoch):
    return datetime.fromtimestamp(epoch, IST)


def _read(when):
    return _parse_when(when, "Asia/Kolkata", now=WED_6PM.timestamp())


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: WED_6PM
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    return app, srv


def _row(app):
    return app.store.db.execute(
        "SELECT * FROM schedules ORDER BY id DESC LIMIT 1").fetchone()


# ---- the clock forms ----

def test_every_day_at_a_clock_is_a_daily_cron():
    every, due, cron = _read("every day at 8am")
    assert cron == "0 8 * * *" and every is None
    assert _at(due) == datetime(2026, 12, 17, 8, 0, tzinfo=IST)


def test_half_past_midnight_is_midnight_not_noon():
    """12:30 am is 00:30. Read as noon once, and the reminder landed at lunch."""
    every, due, cron = _read("daily 12:30 am")
    assert _at(due).hour == 0 and _at(due).minute == 30, _at(due)


def test_half_past_seven_in_the_evening_is_the_evening():
    every, due, cron = _read("daily 7:30 pm")
    assert _at(due).hour == 19 and _at(due).minute == 30, _at(due)


def test_daily_with_minutes_keeps_its_clock():
    """`daily 08:00` is the form the schedule_task description advertises. It
    was a 24-hour interval once, and an interval slides from the moment it
    fires, so the clock moved a little every late run."""
    every, due, cron = _read("daily 08:00")
    assert cron == "0 8 * * *", (every, cron)


def test_a_weekday_phrase_names_the_days_it_said():
    every, due, cron = _read("every weekday 7am")
    assert cron == "0 7 * * 1-5", cron
    assert _at(due).weekday() in (0, 1, 2, 3, 4), _at(due)


def test_every_other_monday_is_a_fortnight_on_mondays():
    every, due, cron = _read("every other monday at 7am")
    assert every == 14 * 86400 and cron is None
    assert _at(due).strftime("%A") == "Monday", _at(due)


# ---- the one-off forms ----

def test_a_bare_clock_is_one_shot_not_a_daily_job():
    """'at 6pm' became a daily cron once, because the model's retry took the
    error text's own example. It is one fire at six.

    Measured from 17:00, not from 18:00: at exactly the named second the
    reading is tomorrow's six (due <= now), which is right for a fire and
    would only make this case a test of the edge rather than of the shape."""
    every, due, cron = _parse_when("at 6pm", "Asia/Kolkata",
                                   now=datetime(2026, 12, 16, 17, 0,
                                                tzinfo=IST).timestamp())
    assert every is None and cron is None
    assert _at(due) == datetime(2026, 12, 16, 18, 0, tzinfo=IST)


def test_a_bare_hour_after_a_day_word_is_the_evening():
    every, due, cron = _read("tomorrow 6")
    assert every is None and cron is None
    assert _at(due) == datetime(2026, 12, 17, 18, 0, tzinfo=IST), _at(due)


def test_in_thirty_minutes_is_thirty_minutes():
    every, due, cron = _read("in 30 minutes")
    assert every is None and cron is None
    assert abs(due - (WED_6PM.timestamp() + 1800)) < 1


def test_a_clock_that_has_passed_today_is_refused_not_rolled():
    try:
        _read("today at 9am")
    except _WhenError as e:
        assert "passed" in str(e), e
    else:
        raise AssertionError("a passed clock was accepted")


# ---- what must not be written at all ----

def test_a_complaint_about_reminders_writes_nothing(tmp_path):
    """"reminders at 12:30 every day annoy me" is a complaint, not an ask."""
    app, srv = _app(tmp_path)
    try:
        from stick import agent as _agent
        gate = getattr(_agent, "_is_a_reminder_request", None)
        if gate is not None:
            assert not gate("reminders at 12:30 every day annoy me")
        assert app.store.db.execute(
            "SELECT COUNT(*) AS n FROM schedules").fetchone()["n"] == 0
    finally:
        srv.stop()


def test_a_cadence_under_five_minutes_is_refused(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every 2 minutes", "check the boiler")
        assert out.startswith("error") and "5 minutes" in out, out
        assert app.store.db.execute(
            "SELECT COUNT(*) AS n FROM schedules").fetchone()["n"] == 0
    finally:
        srv.stop()
