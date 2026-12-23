"""A cadence the parser reads is a cadence he gave (12-19).

set_reminder refuses a cadence the model offers unless his own words name one,
and it asks _recurrence_from_turn whether they do. That reader knew "every
day", "every weekday" and the weekday names; the parser behind it also reads
hourly intervals, "the 1st of every month", "every weekend" and "every other
tuesday". Every one of those was refused as "his message gives no cadence".


"remind me every 2 hours to drink water" is the plainest repeating reminder
there is, and on main it was refused: the model's set_reminder call carried
"every 2 hours", the cadence guard asked _recurrence_from_turn whether his
words named a cadence, and that reader only knew "every day", "every weekday"
and the weekday names - so the answer was "his message gives no cadence. Ask
him when", to a message that had just said when. "every hour" was refused the
same way, and the parser could not read it (nor "hourly", nor "every 2 hrs")
even when it got that far.

The guard itself stays: a cadence the model offers for an untimed ask is still
an invention and still refused.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from stick import agent as ag
from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 8, 0, tzinfo=IST)     # Monday morning, his zone


def _drive(tmp_path, ask, calls):
    script = {"front": ([{"tool_calls": calls}] if calls else [])
              + [{"content": "ok"} for _ in range(6)], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: NOW if ts is None else \
        datetime.fromtimestamp(ts, IST)
    try:
        asyncio.run(asyncio.wait_for(
            app.handle({"text": ask, "message_id": 1}), timeout=60))
        return (app.store.reminders_upcoming(5),
                [dict(s) for s in app.store.schedules_all()])
    finally:
        srv.stop()


@pytest.mark.parametrize("phrase,every", [
    ("every hour", 3600),
    ("hourly", 3600),
    ("every 2 hours", 7200),
    ("every 2 hrs", 7200),
    ("every 3 hr", 10800),
    ("every 90 minutes", 5400),
])
def test_the_parser_reads_an_hourly_cadence(phrase, every):
    got = ag._parse_when(phrase, "Asia/Kolkata", now=NOW.timestamp())
    assert got is not None, phrase
    assert got[0] == every and got[2] is None, (phrase, got)
    assert got[1] == NOW.timestamp() + every, (phrase, got)


def test_a_day_with_no_clock_is_still_a_question():
    # "every day" names no time of day: an interval from now would be a clock
    # he never chose, so this stays unreadable and the lane asks
    assert ag._parse_when("every day", "Asia/Kolkata",
                          now=NOW.timestamp()) is None


@pytest.mark.parametrize("ask,when,obj,every", [
    ("remind me every 2 hours to drink water", "every 2 hours",
     "drink water", 7200),
    ("remind me every hour to stretch", "every hour", "stretch", 3600),
    ("remind me to stand up every 45 minutes", "every 45 minutes",
     "stand up", 2700),
])
def test_an_interval_he_said_is_set(tmp_path, ask, when, obj, every):
    rows, scheds = _drive(tmp_path, ask,
                          [("set_reminder", {"text": obj, "when": when})])
    assert len(scheds) == 1, (rows, scheds)
    s = scheds[0]
    assert s["every_seconds"] == every and not s["cron"], s
    assert s["next_due"] == NOW.timestamp() + every, s
    assert obj in s["text"], s
    assert rows == [], rows


def test_an_interval_is_set_when_the_model_calls_nothing(tmp_path):
    """The deterministic lane reads the cadence from his words, the same way
    it already does for "every day at 8"."""
    rows, scheds = _drive(tmp_path, "remind me every 2 hours to drink water",
                          [])
    assert len(scheds) == 1, (rows, scheds)
    assert scheds[0]["every_seconds"] == 7200, scheds
    assert scheds[0]["text"].strip().lower() == "drink water", scheds


def test_a_cadence_he_did_not_say_is_still_refused(tmp_path):
    rows, scheds = _drive(tmp_path, "remind me to drink water", [
        ("set_reminder", {"text": "drink water", "when": "every 2 hours"})])
    assert scheds == [] and list(rows) == [], (rows, scheds)


def test_an_interval_in_a_statement_is_not_an_ask(tmp_path):
    rows, scheds = _drive(tmp_path, "I drink water every 2 hours", [
        ("set_reminder", {"text": "drink water", "when": "every 2 hours"})])
    assert scheds == [] and list(rows) == [], (rows, scheds)


@pytest.mark.parametrize("ask,when,obj,cron,every", [
    ("remind me on the 1st of every month at 9am to pay the rent",
     "the 1st of every month at 9am", "pay the rent", "0 9 1 * *", None),
    ("remind me every month on the 5th at 10am to pay the electricity bill",
     "the 5th of every month at 10am", "pay the electricity bill",
     "0 10 5 * *", None),
    ("remind me every weekend at 10am to call mom",
     "every weekend at 10am", "call mom", "0 10 * * 0,6", None),
    ("remind me every other tuesday at 7pm to take out the recycling",
     "every other tuesday 7pm", "take out the recycling", None, 14 * 86400),
])
def test_a_cadence_the_parser_reads_is_not_refused(tmp_path, ask, when, obj,
                                                   cron, every):
    rows, scheds = _drive(tmp_path, ask,
                          [("set_reminder", {"text": obj, "when": when})])
    assert len(scheds) == 1, (rows, scheds)
    s = scheds[0]
    assert (s["cron"] or None) == cron, s
    assert (s["every_seconds"] or None) == every, s
    assert s["text"].strip().lower() == obj, s


def test_a_monthly_reminder_keeps_its_words_when_the_model_calls_nothing(
        tmp_path):
    """The deterministic lane strips the time out of the object; a day of the
    month goes as one span, so "pay the rent" keeps its "the"."""
    rows, scheds = _drive(
        tmp_path, "remind me on the 1st of every month at 9am to pay the rent",
        [])
    assert len(scheds) == 1, (rows, scheds)
    assert scheds[0]["cron"] == "0 9 1 * *", scheds
    assert scheds[0]["text"].strip().lower() == "pay the rent", scheds
    nxt = datetime.fromtimestamp(scheds[0]["next_due"], IST)
    assert (nxt.month, nxt.day, nxt.hour) == (1, 1, 9), nxt
