"""The quiet-hours note is said only when the row will actually be held.

Driven through make_app with quiet hours 23-07 and the clock at 09:05, both
at 23:30:
  "check the tank" - a job: the fire loop holds it, so the note belongs.
  "call the bank"  - reminder-shaped: _is_reminder_text is true, the fire
                     loop does not hold it, so it fires at 23:30 and the
                     note promised 07:00. The sentence lied about the row.

The note and the fire loop now ask the same predicate, so they cannot
disagree, and the row's own next_due is checked against whatever the
sentence claims.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import tools  # noqa: E402
from solus.agent import _is_reminder_text  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    app._local_now = lambda ts=None: (NOW if ts is None
                                      else datetime.fromtimestamp(ts, IST))
    return app, srv


def test_a_job_inside_quiet_hours_keeps_the_deferral_note(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 23:30", "check the tank")
        row = app.store.schedule_get(1)
    finally:
        srv.stop()
    assert _is_reminder_text("check the tank") is False
    assert "quiet hours" in out, out
    assert "starts at 07:00" in out, out
    # the row is due at 23:30 and the fire loop is what holds it, so the
    # sentence is describing the deferral, not the row's own next_due
    assert datetime.fromtimestamp(row["next_due"], IST).hour == 23


def test_a_reminder_inside_quiet_hours_promises_no_deferral(tmp_path):
    """The fire loop does not hold this row, so the sentence must not say it
    does: it fires at the time he asked for."""
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 23:30", "call the bank")
        row = app.store.schedule_get(1)
    finally:
        srv.stop()
    assert _is_reminder_text("call the bank") is True
    assert "quiet hours" not in out, out
    assert "starts at 07:00" not in out, out
    # and what the sentence names is what the row says
    assert "23:30" in out, out
    due = datetime.fromtimestamp(row["next_due"], IST)
    assert (due.hour, due.minute) == (23, 30)


def test_a_moved_reminder_promises_no_deferral_either(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every day at 08:30", "call the bank")
        ctx = tools.ToolContext(app.cfg, app.store)
        out = tools._schedule_move({"when": "23:30"}, ctx, "call the bank",
                                   app.store.schedules()[0], app=app)
    finally:
        srv.stop()
    assert "moved" in out, out
    assert "quiet hours" not in out, out


def test_a_moved_job_keeps_the_deferral_note(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every day at 08:30", "check the tank")
        ctx = tools.ToolContext(app.cfg, app.store)
        out = tools._schedule_move({"when": "23:30"}, ctx, "check the tank",
                                   app.store.schedules()[0], app=app)
    finally:
        srv.stop()
    assert "moved" in out, out
    assert "starts at 07:00" in out, out
