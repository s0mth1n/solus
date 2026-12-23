"""A recurring job's first fire is measured from the clock the caller
named, not from the wall clock behind it.

_parse_when says so in its own docstring: "`now` is the app's clock, so a
caller that already holds one hands it in rather than the parse reading the
wall clock behind it". Three branches broke that promise - the daily cron,
the weekday cron and a raw cron expression all called cron_next with no
`after`, so they measured from time.time() while every other branch and the
caller measured from the instant they were handed. When the named time has
already passed on the wall clock, the job's first fire lands in the past:
it fires on the next tick as a late run, and a daily job created after its
own hour runs twice in one day.

Measured against a clock six hours behind the wall clock, which is the
shape of the bug and not a made-up one: this box's clock was five and a
half hours out until 12-17, and every pinned-clock test hits it.
"""
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick.agent import _parse_when  # noqa: E402
from stick.cron import cron_next  # noqa: E402
from test_core import make_app  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
TZ = "Asia/Kolkata"


def _named_clock(hours_back=6):
    """An instant `hours_back` before the wall clock, and an hour of the day
    that has already passed on the wall clock but has not yet come round
    for that instant. The two clocks then disagree about the next fire by
    exactly one day."""
    real = time.time()
    now = real - hours_back * 3600
    hour = (datetime.fromtimestamp(real, IST) - timedelta(hours=1)).hour
    return now, f"{hour:02d}:00", hour


def test_a_daily_cron_is_measured_from_the_named_clock():
    now, clock, hour = _named_clock()
    parsed = _parse_when(f"every day at {clock}", TZ, now=now)
    assert parsed is not None, "the phrase was not understood at all"
    _every, due, cron = parsed
    assert cron == f"0 {hour} * * *", cron
    assert due == cron_next(cron, now, tz=TZ), (
        "first fire is not the one after the instant the caller named: "
        f"{datetime.fromtimestamp(due, IST)}")


def test_a_weekday_cron_is_measured_from_the_named_clock():
    now, clock, hour = _named_clock()
    parsed = _parse_when(f"every weekday at {clock}", TZ, now=now)
    assert parsed is not None
    _every, due, cron = parsed
    assert due == cron_next(cron, now, tz=TZ), (
        f"weekday fire {datetime.fromtimestamp(due, IST)} is not the next "
        "one after the named clock")


def test_a_raw_cron_is_measured_from_the_named_clock():
    now, clock, hour = _named_clock()
    parsed = _parse_when(f"{int(clock[3:])} {hour} * * *", TZ, now=now)
    assert parsed is not None
    _every, due, cron = parsed
    assert due == cron_next(cron, now, tz=TZ)


def test_the_job_created_after_its_own_hour_fires_tomorrow_not_now(tmp_path):
    """The user-visible half, through the front's own create path: a daily
    07:30 job created at 09:05 fires tomorrow, never in the past."""
    real = time.time()
    pinned = datetime.fromtimestamp(real - 6 * 3600, IST)
    clock = f"{(pinned.hour + 1) % 24:02d}:00"   # one hour after the pinned now
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: pinned
    try:
        out = app.schedule_from_text(f"every day at {clock}",
                                     "check the water filter")
        assert out.startswith("scheduled"), out
        row = app.store.db.execute(
            "SELECT * FROM schedules ORDER BY id DESC LIMIT 1").fetchone()
        # the next 20:00 after 19:28 is 32 minutes away, not a day away
        assert row["next_due"] == cron_next(row["cron"], pinned.timestamp(),
                                            tz=TZ), (
            "the first fire is not the next one after the app's clock: "
            f"{datetime.fromtimestamp(row['next_due'], IST)} against a "
            f"clock at {pinned}")
    finally:
        srv.stop()
