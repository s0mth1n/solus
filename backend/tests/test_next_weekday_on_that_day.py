""""next monday" said on a Monday is a week out, not this morning (12-19).

dates.py states the convention and the front prompt hands it to the model:
"next <weekday>" is the first such day AFTER today, so on Monday 21 Dec the
hint reads '"next monday" = Monday 2026-12-28'. The parser that actually sets
the row did not know the word "next" did anything: it matched it and threw it
away, so "remind me next monday at 9am to pay rent", said at 8am on a Monday,
was set for 9am that same morning - an hour out, a week early, and a different
day from the one the model had just been told.

A bare "monday 9am" said on a Monday morning still means today; only "next"
moves it, and on any other day "next monday" is the coming Monday, as before.
"""
import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from solus import agent as ag
from solus import dates
from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
TZ = "Asia/Kolkata"
MON8 = datetime(2026, 12, 21, 8, 0, tzinfo=IST)    # Monday 08:00, his zone

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday",
         "saturday", "sunday"]


def _day(phrase, now):
    got = ag._parse_when(phrase, TZ, now=now.timestamp())
    assert got is not None, phrase
    return datetime.fromtimestamp(got[1], IST)


@pytest.mark.parametrize("phrase,want", [
    ("next monday 9am", (28, 9, 0)),
    ("next monday at 9am", (28, 9, 0)),
    ("next monday 18:30", (28, 18, 30)),
    ("next monday morning", (28, 9, 0)),
    ("next monday evening", (28, 18, 0)),
    # no "next": today still counts while the time is ahead
    ("monday 9am", (21, 9, 0)),
    ("monday evening", (21, 18, 0)),
    # "next tuesday" on a Monday is tomorrow, unchanged
    ("next tuesday 9am", (22, 9, 0)),
])
def test_next_skips_today_and_nothing_else_does(phrase, want):
    d = _day(phrase, MON8)
    assert (d.day, d.hour, d.minute) == want, (phrase, d)


@pytest.mark.parametrize("today", range(7))
@pytest.mark.parametrize("target", _DAYS)
def test_the_row_lands_on_the_day_the_prompt_named(today, target):
    """The day the model is told (dates.resolve) and the day the row is set
    for (_parse_when) are one day, for every weekday said on every weekday."""
    now = datetime(2026, 12, 21 + today, 8, 0, tzinfo=IST)
    told = dict(dates.resolve(f"next {target}", now.date()))[f"next {target}"]
    assert _day(f"next {target} 9am", now).date() == told, (now, target)
    assert _day(f"next {target} morning", now).date() == told, (now, target)


def test_the_reminder_he_asks_for_is_set_a_week_out(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 6,
                                   "worker": []})
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: MON8 if ts is None else \
        datetime.fromtimestamp(ts, IST)
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "remind me next monday at 9am to pay rent",
             "message_id": 1}), timeout=60))
        rows = app.store.reminders_upcoming(5)
        scheds = app.store.schedules_all()
        dues = [r["due"] for r in rows] + [s["next_due"] for s in scheds]
        assert len(dues) == 1, (list(map(dict, rows)), list(map(dict, scheds)))
        d = datetime.fromtimestamp(dues[0], IST)
        assert (d.date(), d.hour) == (date(2026, 12, 28), 9), d
    finally:
        srv.stop()


def test_a_part_of_day_after_next_keeps_the_next(tmp_path):
    """The day-and-part-of-day lane in set_reminder rebuilds the phrase from
    the day word it found, and the day word it found was "monday" - so "next"
    was dropped there too, before the parser ever saw it."""
    script = {"front": [{"tool_calls": [("set_reminder", {
        "text": "pay rent", "when": "next monday morning"})]}]
        + [{"content": "ok"}] * 6, "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: MON8 if ts is None else \
        datetime.fromtimestamp(ts, IST)
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "remind me next monday morning to pay rent",
             "message_id": 1}), timeout=60))
        dues = [r["due"] for r in app.store.reminders_upcoming(5)] + \
            [s["next_due"] for s in app.store.schedules_all()]
        assert len(dues) == 1, dues
        d = datetime.fromtimestamp(dues[0], IST)
        assert (d.date(), d.hour) == (date(2026, 12, 28), 9), d
    finally:
        srv.stop()
