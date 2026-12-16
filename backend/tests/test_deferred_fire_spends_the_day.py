"""A fire deferred out of quiet hours spends that day.

A daily 23:30 job held to 07:00 runs once that morning. What happened next
was that schedule_fired recomputed the next slot from the moment it ran, so
next_due came back 23:30 the SAME day. Nothing double-fired only because
23:30 was inside quiet hours again and was deferred again - so the one-run
rule was really the quiet window's doing, not the job's. Narrow the window
so 23:30 is not quiet, and that day got a 07:00 run and a 23:30 run: two
runs for one day, the thing the deferral exists to avoid.

Now a deferred fire marks the day as spent, and the next due is the first
slot on a later day.
"""
import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def _boot(tmp_path, clock, monkeypatch, quiet=(23, 7)):
    # the scheduler reads time.time(), so the fake clock has to be the
    # module's clock and not only the app's _local_now
    monkeypatch.setattr(time, "time", clock)
    app, srv = make_app(tmp_path, {"front": [{"content": "done"}],
                                   "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app.cfg.quiet_start, app.cfg.quiet_end = quiet
    app._local_now = lambda ts=None: datetime.fromtimestamp(
        ts if ts is not None else clock.at, IST)
    app.trace = lambda *a, **k: None
    app._stopping = False
    app._schedule_runs = set()
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    return app, srv


async def _tick(app):
    app._stopping = False
    t = asyncio.create_task(app._schedule_loop())
    for _ in range(30):
        await asyncio.sleep(0.03)
    app._stopping = True
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass


def _runs_on(app, sid, day):
    n = 0
    for r in app.store.schedule_runs(sid, 20):
        if r.get("ts") and datetime.fromtimestamp(r["ts"], IST).date() == day:
            n += 1
    return n


def test_a_deferred_fire_does_not_come_round_again_the_same_day(
        tmp_path, monkeypatch):
    clock = Clock(datetime(2026, 12, 17, 23, 31, tzinfo=IST).timestamp())
    app, srv = _boot(tmp_path, clock, monkeypatch)

    async def go():
        sid = app.store.schedule_add(
            None, datetime(2026, 12, 17, 23, 30, tzinfo=IST).timestamp(),
            "check the tank", cron="30 23 * * *", creator="owner",
            full_tools=True)

        async def ok(*a, **k):
            return (1, True)
        app._delegate_fresh = ok

        await _tick(app)                      # 23:31 - held for quiet hours
        row = app.store.schedule_get(sid)
        assert datetime.fromtimestamp(row["next_due"], IST) == \
            datetime(2026, 12, 18, 7, 0, tzinfo=IST), row["next_due"]

        # he narrows the window: 23:30 is no longer quiet
        app.cfg.quiet_start, app.cfg.quiet_end = 0, 6
        clock.at = row["next_due"]            # 18 Dec 07:00
        await _tick(app)                      # it runs, late
        after = app.store.schedule_get(sid)
        nxt = datetime.fromtimestamp(after["next_due"], IST)
        assert nxt.date() > datetime(2026, 12, 18).date(), (
            f"the next fire is {nxt}, still on the day the deferred run "
            "happened: that day gets two runs")

        clock.at = datetime(2026, 12, 18, 23, 31, tzinfo=IST).timestamp()
        await _tick(app)
        assert _runs_on(app, sid, datetime(2026, 12, 18).date()) == 1, (
            app.store.schedule_runs(sid, 20))

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_job_that_was_never_deferred_keeps_its_own_slot(tmp_path,
                                                           monkeypatch):
    """The rule is about a deferred fire, not about every fire: a 23:30 job
    with a quiet window that does not cover it runs at 23:30 and comes back
    at 23:30 the next day, unchanged."""
    clock = Clock(datetime(2026, 12, 17, 23, 31, tzinfo=IST).timestamp())
    app, srv = _boot(tmp_path, clock, monkeypatch, quiet=(0, 6))

    async def go():
        sid = app.store.schedule_add(
            None, datetime(2026, 12, 17, 23, 30, tzinfo=IST).timestamp(),
            "check the tank", cron="30 23 * * *", creator="owner",
            full_tools=True)

        async def ok(*a, **k):
            return (1, True)
        app._delegate_fresh = ok
        await _tick(app)
        row = app.store.schedule_get(sid)
        assert datetime.fromtimestamp(row["next_due"], IST) == \
            datetime(2026, 12, 18, 23, 30, tzinfo=IST), row["next_due"]

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_twice_daily_job_keeps_its_second_run(tmp_path, monkeypatch):
    """Held out of quiet hours, a 08:00/20:00 job runs late that morning
    and STILL runs at 20:00: the second run is one he scheduled and did not
    get, not a slot delivered twice. Only a job with one fire that day has
    a slot to skip."""
    # quiet 07-09, so the 08:00 fire is held to 09:00 and the 20:00 one
    # is not held at all
    clock = Clock(datetime(2026, 12, 17, 8, 1, tzinfo=IST).timestamp())
    app, srv = _boot(tmp_path, clock, monkeypatch, quiet=(7, 9))

    async def go():
        sid = app.store.schedule_add(
            None, datetime(2026, 12, 17, 8, 0, tzinfo=IST).timestamp(),
            "check the tank", cron="0 8,20 * * *", creator="owner",
            full_tools=True)

        async def ok(*a, **k):
            return (1, True)
        app._delegate_fresh = ok
        await _tick(app)                   # 08:00 is inside quiet: held
        row = app.store.schedule_get(sid)
        assert datetime.fromtimestamp(row["next_due"], IST) == \
            datetime(2026, 12, 17, 9, 0, tzinfo=IST), row["next_due"]
        clock.at = row["next_due"]         # 09:00: it runs
        await _tick(app)
        after = app.store.schedule_get(sid)
        nxt = datetime.fromtimestamp(after["next_due"], IST)
        assert nxt == datetime(2026, 12, 17, 20, 0, tzinfo=IST), (
            f"the second run of the day was taken away: next is {nxt}")

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_two_slot_day_keeps_the_slot_that_was_not_held(tmp_path,
                                                         monkeypatch):
    """The gate's measurement: 09:00 and 23:00, the 23:00 held to 07:00 the
    next day. The 07:00 run must not take Friday's 09:00 with it - that is
    a run he scheduled and did not get."""
    clock = Clock(datetime(2026, 12, 17, 23, 1, tzinfo=IST).timestamp())
    app, srv = _boot(tmp_path, clock, monkeypatch)      # quiet 23-7

    async def go():
        sid = app.store.schedule_add(
            None, datetime(2026, 12, 17, 23, 0, tzinfo=IST).timestamp(),
            "check the tank", cron="0 9,23 * * *", creator="owner",
            full_tools=True)

        async def ok(*a, **k):
            return (1, True)
        app._delegate_fresh = ok
        await _tick(app)                     # 23:00 is quiet: held
        row = app.store.schedule_get(sid)
        assert datetime.fromtimestamp(row["next_due"], IST) == \
            datetime(2026, 12, 18, 7, 0, tzinfo=IST), row["next_due"]
        clock.at = row["next_due"]           # Fri 07:00: it runs, late
        await _tick(app)
        after = app.store.schedule_get(sid)
        nxt = datetime.fromtimestamp(after["next_due"], IST)
        assert nxt == datetime(2026, 12, 18, 9, 0, tzinfo=IST), (
            f"Friday's 09:00 run was taken away: next is {nxt}")
        # and that 09:00 really fires
        clock.at = nxt.timestamp()
        await _tick(app)
        assert _runs_on(app, sid, datetime(2026, 12, 18).date()) == 2, (
            app.store.schedule_runs(sid, 20))

    try:
        asyncio.run(go())
    finally:
        srv.stop()
