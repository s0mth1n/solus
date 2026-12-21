"""The quiet-hours note is said only when the row will actually be held.

THE OBJECT DECIDES, NOT THE WORDS (main 12-17). Both cases below are rows in
`schedules`, so both are JOBS: the fire loop holds them in quiet hours and the
note belongs on both. What this file used to pin was the opposite - "call the
bank" was taken for a reminder by a phrase list, fired at 23:30 while the
sentence promised 07:00 - and the phrase list is gone. A reminder is a row in
`reminders`, which speaks at the time he named and is not this file's subject.
"""

import sys
from datetime import datetime, timedelta, timezone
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
    assert "quiet hours" in out, out
    assert "starts at 07:00" in out, out
    # the row is due at 23:30 and the fire loop is what holds it, so the
    # sentence is describing the deferral, not the row's own next_due
    assert datetime.fromtimestamp(row["next_due"], IST).hour == 23


def test_a_job_whose_words_sound_like_a_reminder_is_still_a_job(tmp_path):
    """The words no longer decide: "call the bank" as a schedule row is a job,
    so it is held and the sentence says so. It used to fire at 23:30 while
    the note promised 07:00 - the sentence lied about the row."""
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 23:30", "call the bank")
        row = app.store.schedule_get(1)
    finally:
        srv.stop()
    assert "quiet hours" in out, out
    assert "starts at 07:00" in out, out
    # the row is still due at 23:30; the loop is what holds it, so the
    # sentence describes the deferral rather than the row's own next_due
    due = datetime.fromtimestamp(row["next_due"], IST)
    assert (due.hour, due.minute) == (23, 30)


def test_a_moved_job_gets_no_deferral_note_whatever_its_words(tmp_path):
    """A move is HIM choosing the time (owner decision 12-21, #286).

    This read "starts at 07:00" until the policy was decided: the row now
    carries his clock phrase and fires at 23:30, so a note promising the
    quiet end is the reply lying about the row. The words still decide
    nothing - the object does - so both cases read the same.
    """
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every day at 08:30", "call the bank")
        ctx = tools.ToolContext(app.cfg, app.store)
        row = app.store.schedule_get(app.store.schedules()[0]["id"])
        from solus.agent import _TURN_TEXT
        token = _TURN_TEXT.set("move it to 23:30")
        try:
            out = tools._schedule_move({"when": "23:30"}, ctx,
                                       "call the bank", row, app=app)
        finally:
            _TURN_TEXT.reset(token)
        after = app.store.schedule_get(row["id"])
    finally:
        srv.stop()
    assert "moved" in out, out
    assert "quiet" not in out.lower(), out
    assert after["time_from"] == "owner", after["time_from"]


def test_a_moved_job_is_his_time_and_keeps_no_deferral_note(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every day at 08:30", "check the tank")
        ctx = tools.ToolContext(app.cfg, app.store)
        row = app.store.schedule_get(app.store.schedules()[0]["id"])
        from solus.agent import _TURN_TEXT
        token = _TURN_TEXT.set("move it to 23:30")
        try:
            out = tools._schedule_move({"when": "23:30"}, ctx,
                                       "check the tank", row, app=app)
        finally:
            _TURN_TEXT.reset(token)
        after = app.store.schedule_get(row["id"])
    finally:
        srv.stop()
    assert "moved" in out, out
    assert "starts at 07:00" not in out, out
    assert after["time_from"] == "owner", after["time_from"]
