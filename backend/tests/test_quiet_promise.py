"""A job that lands inside his quiet hours starts when they end, and the
reply says so.

Quiet hours defer a job start: a 23:30 job is held and runs at 07:00, which
is right. What was wrong was the confirmation - "first fire Thu 17 Dec,
23:30" - which promised a time the job would not keep. He would look for
it at 23:30, find nothing, and have no way to know it had been held rather
than dropped. A job outside the window says nothing extra.
"""
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    # the app's clock, and the same clock asked for a given instant: a stub
    # that ignores ts makes every hour look like the pinned one
    app._local_now = lambda ts=None: (NOW if ts is None
                                      else datetime.fromtimestamp(ts, IST))
    return app, srv


def test_a_job_inside_quiet_hours_says_when_it_will_really_start(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 23:30", "check the tank")
        assert out.startswith("scheduled"), out
        assert "quiet" in out.lower(), out
        assert "07:00" in out, out
    finally:
        srv.stop()


def test_a_job_outside_quiet_hours_says_nothing_extra(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 07:30", "check the tank")
        assert out.startswith("scheduled"), out
        assert "quiet" not in out.lower(), out
    finally:
        srv.stop()


def test_a_move_into_quiet_hours_makes_the_time_his(tmp_path):
    """A move is him choosing the time (owner decision 12-21, #286).

    This read "quiet ... 07:00" until the policy was decided: a time he
    names fires then, quiet hours or not, so the reply must not promise a
    hold the row will not keep.
    """
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every day at 07:30", "check the tank")
        ctx = tools.ToolContext(app.cfg, app.store)
        from solus.agent import _TURN_TEXT
        token = _TURN_TEXT.set("move it to 23:45")
        try:
            out = tools._schedule_move({"when": "23:45"},
                                       ctx, "check the tank",
                                       app.store.schedules()[0], app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("moved"), out
        assert "quiet" not in out.lower(), out
        assert "07:00" not in out, out
        row = app.store.schedule_get(app.store.schedules()[0]["id"])
        assert row["time_from"] == "owner", row["time_from"]
    finally:
        srv.stop()
