"""A one-shot fires at the hour he said, in HIS zone (12-16).

Two questions in one file, because they are the same question asked twice:

1. **Which zone?** The box runs UTC; he does not. "remind me at 5pm" has to
   resolve in his zone, not the process's, and the test proves it by parsing
   under TZ=UTC and checking the epoch against Asia/Kolkata.
2. **Which phrasings?** "tomorrow at 5pm" - the most natural way to say it -
   used to fall through to the usage line while "tomorrow 5pm" worked, because
   the weekday rule accepted an "at" and the relative-day rule did not. The
   zone question was already answered correctly; this half was the defect, so
   the zone test uses the phrasing that always parsed and passes on main.
"""
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from test_core import make_app

IST = ZoneInfo("Asia/Kolkata")


def _app(tmp_path, tz="Asia/Kolkata"):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = tz
    return app, srv


def _due(app, when):
    """The epoch a one-shot resolves to, or None when the parse refuses."""
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    out = app.schedule_from_text(when, "x")
    row = app.store.db.execute(
        "SELECT next_due FROM schedules ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        assert str(out).startswith("error"), out
        return None
    return row["next_due"]


def test_a_one_shot_resolves_in_his_zone_while_the_box_is_utc(tmp_path):
    app, srv = _app(tmp_path)
    keep = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "UTC"
        time.tzset()
        due = _due(app, "tomorrow 5pm")
        assert due is not None
        local = datetime.fromtimestamp(due, IST)
        assert (local.hour, local.minute) == (17, 0), local
        # and it is tomorrow in his zone, not the process's idea of tomorrow
        assert local.date() == (datetime.now(IST) + timedelta(days=1)).date()
    finally:
        if keep is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = keep
        time.tzset()
        srv.stop()


@pytest.mark.parametrize("when,hour,minute", [
    ("tomorrow at 5pm", 17, 0),
    ("tomorrow at 5 pm", 17, 0),
    ("tomorrow at 17:00", 17, 0),
    ("tomorrow at 8:30am", 8, 30),
    ("tomorrow 5pm", 17, 0),          # the form that always worked
    ("day after tomorrow at 5pm", 17, 0),
    ("friday at 8am", 8, 0),
])
def test_the_phrasings_he_uses_all_resolve(when, hour, minute, tmp_path):
    app, srv = _app(tmp_path)
    try:
        due = _due(app, when)
        assert due is not None, when
        local = datetime.fromtimestamp(due, IST)
        assert (local.hour, local.minute) == (hour, minute), (when, local)
    finally:
        srv.stop()


def test_today_with_a_clock_is_today_or_refused_never_tomorrow(tmp_path):
    """Rolling "today at 5pm" to tomorrow would be a different day from the
    one he said.

    The reference clock is the app's, pinned at 6pm on a fixed day: this
    used datetime.now(), so two hours before it crossed midnight and "the
    past" landed on tonight, which is still ahead - the test was green in
    the evening and red just after midnight (12-17)."""
    app, srv = _app(tmp_path)
    try:
        now = datetime(2026, 12, 16, 18, 0, tzinfo=IST)
        app._local_now = lambda ts=None: now
        later = (now + timedelta(hours=2)).strftime("%-I%p").lower()
        due = _due(app, f"today at {later}")
        if due is not None:
            assert datetime.fromtimestamp(due, IST).date() == now.date()
        # a time already gone today is refused, not moved
        past = (now - timedelta(hours=2)).strftime("%-I%p").lower()
        assert _due(app, f"today at {past}") is None
    finally:
        srv.stop()


def test_tonight_is_tonight(tmp_path):
    app, srv = _app(tmp_path)
    try:
        due = _due(app, "tonight at 11pm")
        if due is not None:      # refused once 11pm has passed, never moved
            local = datetime.fromtimestamp(due, IST)
            assert (local.hour, local.minute) == (23, 0), local
            assert local.date() == datetime.now(IST).date(), local
    finally:
        srv.stop()
