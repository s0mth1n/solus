"""The object decides, not the words (main 12-17).

A schedule row is a JOB: it holds in quiet hours and it delegates when it
fires. A row in `reminders` is a reminder: it speaks at the time he named,
quiet hours or not - that ruling is untouched.

The defect this replaces: `_is_reminder_text` was `not _SCHED_TASK.search()`,
a phrase list of verbs, and it decided BOTH whether the quiet-hours hold
applied and whether the fire delegated. So a job whose text had none of its
verbs ("water the plants", "take vitamins", "boiler pressure") skipped the
hold, fired at 00:30, and sent a line that read exactly like the job working.
It never ran anything.
"""
import asyncio
import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stick import agent as _agent  # noqa: E402
from stick import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
#: 00:30 in his zone, inside quiet hours 23-7
NIGHT = datetime(2026, 12, 18, 0, 30, tzinfo=IST)
MORNING = datetime(2026, 12, 18, 7, 30, tzinfo=IST)


def _app(tmp_path, now=NIGHT):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Kolkata"
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    app._local_now = lambda ts=None: now
    app._schedule_runs = set()
    app._stopping = False
    app.trace = lambda *a, **k: None
    app._schedule_config_dead = lambda: False
    app._mark_deferred = lambda sid, t: None
    # the skew guard compares the real clock with his; a faked clock would be
    # "held" by it, and this file is not about that guard
    app._clock_ok = lambda now=None: (True, "")
    # `paused` is the ESTOP file's presence, not a flag; a fresh app has none
    app._takes_deferred_fire = lambda sid, due: False
    app.said, app.delegated = [], []

    async def say(text, **kw):
        app.said.append(text)
        return True
    app._say = say

    async def delegate(title, brief):
        app.delegated.append((title, brief))
        return 0, False
    app._delegate_fresh = delegate
    return app, srv


def test_a_job_at_an_hour_we_picked_is_still_held(tmp_path):
    """A job whose hour WE picked is held in quiet hours, on the record.

    The rule the words-are-not-the-object work established, and #286 keeps:
    a job at an hour we chose holds in quiet hours, writes a run row and a
    last_status, and is owed a sentence after the window. Driven through the
    loop, because the hold is the branch under test.
    """
    for text in ("water the plants", "take vitamins", "boiler pressure",
                 "check the boiler"):
        app, srv = _app(tmp_path / text.replace(" ", "_"))
        try:
            assert app._in_quiet_hours() is True
            # due a minute ago by the real clock, which is what the loop's
            # due scan reads; his clock says 00:30. time_from="model" is the
            # default, and it is what a row of unknown provenance gets.
            sid = app.store.schedule_add(86400, time.time() - 60, text)

            async def drive():
                t = asyncio.create_task(app._schedule_loop())
                await asyncio.sleep(0.5)
                app._stopping = True
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
            asyncio.run(drive())
            row = app.store.schedule_get(sid)
            held = datetime.fromtimestamp(row["next_due"], IST)
            assert (held.hour, held.minute) == (7, 0), (text, held)
            assert "held for quiet hours" in str(row["last_status"] or ""), (
                text, row["last_status"])
            runs = app.store.schedule_runs(sid)
            assert runs and "held for quiet hours" in runs[0]["status"], (
                text, runs)
            assert app.delegated == [], (text, app.delegated)
        finally:
            srv.stop()


def test_a_job_at_a_time_he_named_runs_inside_quiet_hours(tmp_path):
    """A fire at a time HE named runs at that time, quiet hours or not.

    Owner decision 12-21: quiet hours exist to stop us interrupting him, not
    to overrule a time he chose. time_from="owner" is what the parser writes
    for an explicit clock time or an explicit interval in his words.
    """
    app, srv = _app(tmp_path)
    try:
        assert app._in_quiet_hours() is True
        sid = app.store.schedule_add(86400, time.time() - 60, "water the plants",
                                     time_from="owner")

        async def drive():
            t = asyncio.create_task(app._schedule_loop())
            for _ in range(40):
                await asyncio.sleep(0.05)
                if app.delegated:
                    break
            app._stopping = True
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        asyncio.run(drive())
        assert app.delegated, "a job at a time he named was held anyway"
        row = app.store.schedule_get(sid)
        nxt = datetime.fromtimestamp(row["next_due"], IST)
        assert (nxt.hour, nxt.minute) != (7, 0), (
            "his time was moved to the quiet end", nxt)
        # the fire's own run row is expected; a HELD row is not
        assert not [r for r in app.store.schedule_runs(sid)
                    if "held for quiet hours" in str(r["status"] or "")], (
            "a fire that ran was recorded as held")
    finally:
        srv.stop()


def test_a_job_delegates_instead_of_sending_a_reminder_line(tmp_path):
    """The second half of the same defect: the fire sent a line instead of
    running the job, at every hour, not only at night."""
    app, srv = _app(tmp_path, now=MORNING)
    try:
        assert app._in_quiet_hours() is False
        # due a minute ago by the real clock (the loop's due scan uses it),
        # while his clock reads 07:30 so quiet hours are over
        app.store.schedule_add(86400, time.time() - 60, "water the plants")

        async def drive():
            t = asyncio.create_task(app._schedule_loop())
            for _ in range(40):
                await asyncio.sleep(0.05)
                if app.delegated:
                    break
            app._stopping = True
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        asyncio.run(drive())
        assert app.delegated, "the job did not run as a task"
        assert "water the plants" in app.delegated[0][1]
        assert not any("Water the plants" == s.strip() for s in app.said), \
            app.said
    finally:
        srv.stop()


def test_a_reminder_still_speaks_at_the_time_he_named(tmp_path):
    """The ruling is untouched: a reminder he set speaks, quiet hours or not.
    It is a row in `reminders`, not a schedule row with the wrong words."""
    app, srv = _app(tmp_path)
    try:
        rid = app.store.reminder_add(NIGHT.timestamp(), "call the bank")
        app.store.reminder_fire(rid)
        due = app.store.db.execute(
            "SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
        assert due is not None and due["fired"] == 1
        # and the job table is untouched by it
        assert app.store.db.execute(
            "SELECT COUNT(*) AS n FROM schedules").fetchone()["n"] == 0
    finally:
        srv.stop()


def test_the_confirmation_note_applies_to_every_job(tmp_path):
    """The note used to be suppressed for reminder-shaped text, which meant
    the sentence and the row disagreed."""
    app, srv = _app(tmp_path)
    try:
        # the note is computed for the FIRE's hour, so the clock it asks is
        # the one at that instant
        app._local_now = lambda ts=None: (
            MORNING if ts and ts >= MORNING.timestamp() else NIGHT)
        note = app._quiet_note(NIGHT.timestamp(), "water the plants")
        assert "quiet hours" in note, note
        assert "07:00" in note, note
        assert app._quiet_note(MORNING.timestamp(), "water the plants") == ""
    finally:
        srv.stop()


def test_the_old_shape_is_only_used_to_find_the_damaged_rows(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.schedule_add(86400, time.time() + 60, "water the plants")
        app.store.schedule_add(86400, time.time() + 60, "check the boiler")
        rows = _agent.downgraded_jobs(app.store)
        assert [r["text"] for r in rows] == ["water the plants"], rows
    finally:
        srv.stop()


def test_he_is_told_once_about_the_jobs_that_never_ran(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.schedule_add(86400, time.time() + 60, "water the plants")
        asyncio.run(app._downgraded_notice())
        assert len(app.said) == 1 and "water the plants" in app.said[0], app.said
        assert "not done anything" in app.said[0], app.said[0]
        asyncio.run(app._downgraded_notice())
        assert len(app.said) == 1, "the notice repeated itself"
    finally:
        srv.stop()

def test_a_notice_that_failed_to_send_is_still_owed(tmp_path):
    """THE FLAG LANDS WITH THE NOTICE, NOT BEFORE IT (gate 12-17).

    It was set before the send, so a send that failed marked him as told when
    he was not, and the notice could never come again - a message that says
    something went when it did not, in the one notice whose whole point is
    that it cannot be lost. A failed say must leave the flag unset, and the
    next boot (the same function) must say it."""
    app, srv = _app(tmp_path)
    try:
        app.store.schedule_add(86400, time.time() + 60, "water the plants")

        async def refuse(text, **kw):
            app.said.append(text)
            return False
        app._say = refuse
        asyncio.run(app._downgraded_notice())
        assert app.said and "water the plants" in app.said[0], app.said
        assert not app.store.kv_get("downgraded_notice"), \
            "a failed send marked him as told"

        # the next boot says it, and now it lands
        app.said = []

        async def take(text, **kw):
            app.said.append(text)
            return True
        app._say = take
        asyncio.run(app._downgraded_notice())
        assert len(app.said) == 1 and "water the plants" in app.said[0], app.said
        assert app.store.kv_get("downgraded_notice")
        # and only once
        asyncio.run(app._downgraded_notice())
        assert len(app.said) == 1, "the notice repeated itself"
    finally:
        srv.stop()


# ---- the object is what is left after the time (same family) ----

def test_the_time_is_removed_as_he_said_it_not_as_it_resolved():
    """The gate's case: "remind me tomorrow at 7 to take the bins out" stored
    "7 to take the bins out", because the strip used the RESOLVED cadence's
    tokens and they were not his words. A reminder whose text begins with the
    hour is the same family as the phrase list: the time never came out of the
    object. Matched by span in his own words, so the resolver's phrasing
    cannot decide it."""
    f = _agent._strip_leading_time
    assert f("tomorrow at 7 to take the bins out") == "take the bins out"
    assert f("at 7 to take the bins out") == "take the bins out"
    assert f("7 to take the bins out") == "take the bins out"
    assert f("at 6pm call mom") == "call mom"
    assert f("in 20 minutes to stretch") == "stretch"
    assert f("every day at 8am to water the plants") == "water the plants"
    assert f("friday 8am call the plumber") == "call the plumber"
    # the cue alone, with no time in front, is not the time coming out
    assert f("to take the bins out") == "take the bins out"
    assert f("take the bins out") == "take the bins out"
    # A TIME LATER IN THE SENTENCE CAN BE THE OBJECT, so only a leading
    # expression is removed: this one is a real clock he wants in the text.
    assert f("check the box at 12:30") == "check the box at 12:30"


def test_the_reminder_row_does_not_start_with_the_hour(tmp_path):
    """Driven through the tool, not the helper: this is the row the gate saw
    ("7 to take the bins out"), and the object it stores is the bins."""
    app, srv = _app(tmp_path, now=MORNING)
    try:
        app._current_msg_id = 7
        app._reminder_ack_mids = set()
        app.tg.sent = []
        _agent._TURN_TEXT.set("remind me tomorrow at 7 to take the bins out")
        asyncio.run(tools._set_reminder({"minutes": 60,
                                 "text": "7 to take the bins out"},
                                tools.ToolContext(None, app.store), app))
        row = app.store.db.execute(
            "SELECT text FROM reminders").fetchone()
    finally:
        _agent._TURN_TEXT.set("")
        srv.stop()
    assert row["text"] == "take the bins out", row["text"]
