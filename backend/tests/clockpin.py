"""One way to pin the clock in a test, and one way to state a time expectation.

A test whose result depends on when it runs is not a test.

THE COUNT, and how to get it: run `python scripts/clock_audit.py` from
backend/. It printed this on 12-17, and its definitions live in the script,
not in this sentence, because a number in a docstring that nobody can
re-derive is a claim:

    test functions scanned: 7062
    pin the clock in some form (any test): 294
    touch a date/clock token: 554
      of those, pinned: 76
      of those, no pin of any kind: 478
        with a calendar literal: 261
        and a real clock read: 5

An earlier pass of this same audit reported 949 touching a clock, 24 pinned,
423 reading the real one and 502 never reading it. Those are withdrawn. It
counted fromtimestamp() as a clock read, when it formats a value the test
already holds, and it missed now= and app._local_now, which are how this
suite actually pins. Two wrong definitions, in opposite directions.

THE POLICY, so nobody has to rediscover it:
- New tests that touch a date, a clock or a relative day word pin the clock
  through this module. One way in, not four.
- The tests that never read the real clock are NOT retrofitted. They are
  green for reasons that have nothing to do with time, and they stand as they
  are until one of them fails. Do not convert them to use this file: a test
  that does not read the clock has nothing to pin.
- The five that both assert a calendar literal and read the real clock were
  triaged, not converted: each passed with the process clock pinned to 06:00,
  to 22:00 and to a different date. A population that cannot go red is not
  work, and converting it would raise a number without changing an outcome.
- An expectation is DERIVED from the pinned moment (`next_daily`, `when_str`)
  rather than written as a calendar date. A literal date in a test is a fact
  about the day it was written, and it stops being true on the next one.

Two ways in, because the product reads the clock two ways:
  pin_clock(monkeypatch, when)   patches time.time, for anything that reads
                                 the process clock directly (parse_when, the
                                 store, the tools).
  pin_app_clock(app, when)       sets app._local_now, for the front door,
                                 which hands its own clock down to the tool.
  pin_both(monkeypatch, app, when) does both, and returns the timestamp.

Both sides of an edge: a test that only ever pins the moment on one side of
the hour it names passes on the broken code too. Pin the far side as well
(`sides()` below) and derive each expectation, so the test states the rule
("7am means the next 7am") instead of the calendar.
"""

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def pin_clock(monkeypatch, when):
    """Patch the process clock every module reads. Returns the timestamp."""
    ts = when.timestamp()
    monkeypatch.setattr(time, "time", lambda: ts)
    return ts


def pin_app_clock(app, when):
    """Give the app its own clock, the way the deployed front door reads it."""
    app._local_now = lambda ts=None: when
    return when.timestamp()


def pin_both(monkeypatch, app, when):
    pin_clock(monkeypatch, when)
    return pin_app_clock(app, when)


def next_daily(now, hour, minute=0):
    """The next `hour:minute` after `now`, today if it is still ahead."""
    cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return cand if cand > now else cand + timedelta(days=1)


def when_str(when):
    """The product's own wording for a fire time: 'Thu 17 Dec 07:00'."""
    return when.strftime("%a %d %b %H:%M")


def sides(day, hour, minute=0):
    """Two pinned moments on either side of `hour:minute`, same date.

    Use it to parameterise a test so the far side of the window is covered:
    the earlier moment puts the named time ahead (today), the later one puts
    it behind (tomorrow), and a derived expectation is right for both.
    """
    edge = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (edge - timedelta(hours=1), edge + timedelta(hours=1))


def local(app, ts):
    return datetime.fromtimestamp(ts, ZoneInfo(app.cfg.timezone))
