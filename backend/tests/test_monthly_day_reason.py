"""A day of the month the parser will not schedule says why (12-19).

"the 31st of every month at 9am" read perfectly - day 31, 09:00 - and came
back "could not read the time", because the monthly branch keeps days 1-28
(a cron on the 31st silently skips seven months a year, and which day he
means in February is his call, not ours) and anything else fell through to
the generic usage line. _WhenError exists for exactly this: a phrase that read
fine and still cannot be used, with the reason. The reason names the cap and
what he can say instead, so the next message can be the right one.

The model's other natural order, "every month on the 5th at 10am", is the same
cadence and now reads as one.
"""
from datetime import datetime, timedelta, timezone

import pytest

from solus import agent as ag
from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 8, 0, tzinfo=IST).timestamp()


@pytest.mark.parametrize("phrase", [
    "the 31st of every month at 9am",
    "the 29th of each month 8:30am",
    "every month on the 30th at 10am",
])
def test_a_month_end_day_is_refused_with_the_reason(phrase):
    with pytest.raises(ag._WhenError) as e:
        ag._parse_when(phrase, "Asia/Kolkata", now=NOW)
    msg = str(e.value)
    assert "28" in msg, msg
    assert "could not read" not in msg, msg


def test_the_owner_lane_says_the_reason_not_could_not_read(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.timezone = "Asia/Kolkata"
        out = app.schedule_from_text("the 31st of every month at 9am",
                                     "pay the card bill")
    finally:
        srv.stop()
    assert out.startswith("error"), out
    assert "could not read" not in out and "28" in out, out
    assert app.store.schedules_all() == []


@pytest.mark.parametrize("phrase,cron", [
    ("every month on the 5th at 10am", "0 10 5 * *"),
    ("monthly on the 1st 9am", "0 9 1 * *"),
    ("each month on the 15th at 8:30am", "30 8 15 * *"),
    # the form that already read, unchanged
    ("the 1st of every month at 9am", "0 9 1 * *"),
])
def test_both_monthly_word_orders_read_as_one_cadence(phrase, cron):
    got = ag._parse_when(phrase, "Asia/Kolkata", now=NOW)
    assert got is not None and got[2] == cron, (phrase, got)
