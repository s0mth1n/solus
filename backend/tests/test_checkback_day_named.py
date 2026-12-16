"""A promised check-back names the day it actually landed on.

The roll is right: "I'll check back today at 6pm" said at 6pm is tomorrow
6pm, because today's 6pm has gone. The sentence was what lied - the reply
he kept still said "today" while the reminder sat on tomorrow (12-16).
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def _promise(reply, hour, text="call the bank"):
    """The reply after the promise check, and the reminder days behind it."""
    app, srv = make_app(_tmp(), {"front": []})
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: datetime(2026, 12, 16, hour, 0,
                                             tzinfo=IST)
    app._turn_reminder_wm = 0
    try:
        out = app._back_check_back_promise(reply, text)
        days = [datetime.fromtimestamp(r["due"], IST).strftime("%a %H:%M")
                for r in app.store.reminders_upcoming(10)]
    finally:
        srv.stop()
    return out, days


def _tmp():
    import tempfile
    return tempfile.mkdtemp()


def test_a_passed_today_is_named_tomorrow_in_the_reply():
    out, days = _promise("I'll check back today at 6pm.", 18)
    assert out == "I'll check back tomorrow at 6pm.", out
    assert days == ["Thu 18:00"], days      # the row is tomorrow's
    assert "today" not in out


def test_a_passed_tonight_is_named_tomorrow_night():
    out, days = _promise("I'll check back tonight at 9pm.", 22)
    assert out == "I'll check back tomorrow night at 9pm.", out
    assert days == ["Thu 21:00"], days


def test_a_passed_part_of_day_is_named_tomorrow():
    out, days = _promise("I'll check back this morning.", 18)
    assert out == "I'll check back tomorrow morning.", out
    assert days == ["Thu 09:00"], days


def test_a_today_still_ahead_keeps_its_word():
    out, days = _promise("I'll check back today at 11pm.", 18)
    assert out == "I'll check back today at 11pm.", out
    assert days == ["Wed 23:00"], days


def test_a_promise_that_already_says_tomorrow_is_untouched():
    out, days = _promise("I'll check back tomorrow morning.", 18)
    assert out == "I'll check back tomorrow morning.", out
    assert days == ["Thu 09:00"], days
