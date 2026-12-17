"""Changing a recurring job from chat: the cadence he names is the cadence it keeps.

Board 39's two gaps (main 12-17). Both are one promise.

1. A change to a job he already has used to make a SECOND job. "every 2
   hours, check the boiler" then "every 3 hours, check the boiler" left two
   live rows and said nothing about the first, so the work doubled and he
   believed he had changed it. The repeat is now edited where it lives:
   same id, same run history, same pause state.
2. "daily 08:00" - the form the tool description itself advertises - used to
   be stored as a 24-hour interval, and an interval advances from the moment
   it fires, so a run 25 minutes late moved every later fire 25 minutes
   late. It is a cron now, like "every day at 8am" always was.

The pause case is its own test because a cadence change is not a resume, and
the count case because "missed 08:00" on an hourly job that was down two days
hides forty-seven more runs.
"""
import asyncio
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from solus.cron import cadence_words
from solus.store import Store
from solus.tools import ToolContext, run_tool
from test_core import make_app

IST = ZoneInfo("Asia/Kolkata")


def _app(tmp_path, now=None):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Kolkata"
    if now is not None:
        app._local_now = lambda ts=None: now
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    return app, srv


def _live(app):
    return app.store.db.execute(
        "SELECT * FROM schedules WHERE active=1 ORDER BY id").fetchall()


def _ctx(app, tmp_path):
    return ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                       timezone="Asia/Kolkata"), app.store)


def _manage(app, tmp_path, **args):
    return asyncio.run(run_tool("manage_schedule", args, _ctx(app, tmp_path),
                                app=app))


def test_the_same_words_are_the_same_job(tmp_path):
    """The drive main asked for: one live row at 10800, not two rows and not
    silence."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        first = app.schedule_from_text("every 2 hours", "check the boiler")
        assert first.startswith("scheduled #"), first
        sid = _live(app)[0]["id"]
        again = app.schedule_from_text("every 3 hours", "check the boiler")
        rows = _live(app)
        assert len(rows) == 1, [dict(r) for r in rows]
        assert rows[0]["id"] == sid                 # the same job, not a new one
        assert rows[0]["every_seconds"] == 10800
        # and it says what it did, both cadences, so he can see the change
        assert "changed #" in again and "every 2 hours" in again \
            and "every 3 hours" in again, again
    finally:
        srv.stop()


def test_a_different_job_is_still_a_second_job(tmp_path):
    """The guard is the words he uses, not a blanket one-job rule."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        app.schedule_from_text("every 2 hours", "check the boiler")
        app.schedule_from_text("every 2 hours", "check the boiler pressure")
        assert len(_live(app)) == 2
    finally:
        srv.stop()


def test_a_cadence_change_keeps_the_id_the_history_and_the_pause(tmp_path):
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        app.schedule_from_text("every 2 hours", "check the boiler")
        row = _live(app)[0]
        sid = row["id"]
        app.store.schedule_run_add(sid, "ok", note="ran")
        app.store.schedule_set_active(sid, False, tz="Asia/Kolkata")
        out = _manage(app, tmp_path, action="change", query="boiler",
                      when="every 3 hours")
        after = app.store.schedule_get(sid)
        assert after["every_seconds"] == 10800
        assert after["active"] == 0, "a cadence change resumed a paused job"
        assert "paused" in out and "every 2 hours" in out \
            and "every 3 hours" in out, out
        # the run history is the job's, so it came with it
        runs = app.store.schedule_runs(sid, 5)
        assert runs and runs[0]["status"] == "ok", runs
    finally:
        srv.stop()


def test_the_next_fire_comes_from_his_clock_not_from_the_edit(tmp_path):
    """"every day at 8" is eight in the morning, not eight hours from now."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 15, 30, tzinfo=IST))
    try:
        app.schedule_from_text("every 2 hours", "check the boiler")
        out = _manage(app, tmp_path, action="change", query="boiler",
                      when="every day at 8am")
        row = _live(app)[0]
        when = datetime.fromtimestamp(row["next_due"], IST)
        assert row["cron"] == "0 8 * * *", dict(row)
        assert (when.hour, when.minute) == (8, 0), when
        assert when > datetime(2026, 12, 17, 15, 30, tzinfo=IST)
        assert "every day at 08:00" in out, out
    finally:
        srv.stop()


def test_move_with_a_cadence_is_a_change_not_a_refusal(tmp_path):
    """"move it to every 3 hours" used to be refused with delete-and-
    recreate, which is the half-step that made the duplicate."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        app.schedule_from_text("every 2 hours", "check the boiler")
        out = _manage(app, tmp_path, action="move", query="boiler",
                      when="every 3 hours")
        rows = _live(app)
        assert len(rows) == 1 and rows[0]["every_seconds"] == 10800, out
        assert out.startswith("changed"), out
    finally:
        srv.stop()


def test_a_cadence_change_on_a_worker_is_refused(tmp_path):
    """A task never edits his schedules; the refusal comes before any card."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        app.schedule_from_text("every 2 hours", "check the boiler")
        sid = _live(app)[0]["id"]
        ctx = _ctx(app, tmp_path)
        ctx.task_id = 3
        out = asyncio.run(run_tool("manage_schedule",
                                   {"action": "change", "schedule_id": sid,
                                    "when": "every 3 hours"}, ctx, app=app))
        assert out.startswith("error: manage_schedule is not a tool a worker")
        assert _live(app)[0]["every_seconds"] == 7200
    finally:
        srv.stop()


def test_daily_clock_holds_its_clock_across_a_late_run(tmp_path):
    """The drift: an interval slides from the moment it fires, a cron does
    not. "daily 08:00" is the form the tool description advertises."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        app.schedule_from_text("daily 08:00", "check the boiler")
        row = _live(app)[0]
        assert row["cron"] == "0 8 * * *" and row["every_seconds"] is None, \
            dict(row)
        # it fired 25 minutes late; the next fire is still 08:00
        app.store.schedule_fired(row["id"], row["every_seconds"],
                                 cron=row["cron"], tz="Asia/Kolkata")
        after = app.store.schedule_get(row["id"])
        nxt = datetime.fromtimestamp(after["next_due"], IST)
        assert (nxt.hour, nxt.minute) == (8, 0), nxt
    finally:
        srv.stop()


def test_a_skip_says_how_many_runs_went_by(tmp_path):
    """An hourly job down for 3.5 hours missed four slots, not one."""
    app, srv = _app(tmp_path, datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    try:
        now = time.time()
        sid = app.store.schedule_add(3600, now - 3.5 * 3600, "check the boiler")
        row = app.store.schedule_get(sid)
        assert app._missed_slots(row, now) == 4
        from solus import backonline
        line = backonline.missed_line("check the boiler", "06:30", "11:00",
                                      n=4)
        assert "4 of its runs" in line, line
        # one slot still reads as the old sentence
        assert "next at" in backonline.missed_line("x", "06:30", "11:00")
    finally:
        srv.stop()


def test_cadence_words_says_both_sides_plainly():
    assert cadence_words(None, "0 8 * * *") == "every day at 08:00"
    assert cadence_words(7200, None) == "every 2 hours"
    assert cadence_words(86400, None) == "every day"
    assert cadence_words(None, "*/15 * * * *") == "on the cron */15 * * * *"
