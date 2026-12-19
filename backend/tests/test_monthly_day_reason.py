"""Month-end days, and both monthly word orders (12-19).

UPDATE, 12-19 later: the owner left the month-end call to us, so the 29th to
31st now fire on the month's last day when it is shorter (cron.clamped_day)
rather than being refused; the history below is why the refusal existed.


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


@pytest.mark.parametrize("phrase,day", [
    ("the 31st of every month at 9am", 31),
    ("the 29th of each month 8:30am", 29),
    ("every month on the 30th at 10am", 30),
])
def test_a_month_end_day_lands_on_the_last_day_of_a_shorter_month(phrase,
                                                                   day):
    """THE OWNER'S CALL, 12-19 ("do whatever is best"): the 29th-31st fire
    on that day where the month has it and on the month's last day where it
    does not, instead of being refused. Walked a year from 21 Dec 2026."""
    import calendar
    from solus.cron import cron_next
    every, due, cron = ag._parse_when(phrase, "Asia/Kolkata", now=NOW)
    assert every is None and cron.split()[2] == f"{day}L", cron
    seen = []
    t = NOW
    for _ in range(12):
        t = cron_next(cron, t, tz="Asia/Kolkata")
        d = datetime.fromtimestamp(t, IST)
        seen.append(d)
        assert d.day == min(day, calendar.monthrange(d.year, d.month)[1]), d
    months = [(d.year, d.month) for d in seen]
    assert len(set(months)) == 12, months        # not one month skipped
    feb = next(d for d in seen if d.month == 2)
    assert feb.day == 28                          # 2027 is not a leap year
    if day >= 31:
        apr = next(d for d in seen if d.month == 4)
        assert apr.day == 30                      # a 30-day month


def test_the_confirmation_says_the_last_day_rule(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.timezone = "Asia/Kolkata"
        out = app.schedule_from_text("the 31st of every month at 9am",
                                     "pay the card bill")
    finally:
        srv.stop()
    assert not out.startswith("error"), out
    assert "31st of every month" in out and "last day" in out, out
    rows = app.store.schedules_all()
    assert len(rows) == 1 and rows[0]["cron"] == "0 9 31L * *", rows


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
