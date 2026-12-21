"""'every day at 12:30 am remind me to check the box' is a daily at 00:30.

He sent it twice and both times got "That reminder change did not go
through". Three things were wrong on the way, and none of them is the
model's arithmetic:

1. The one-off clock branch of _parse_when handled "pm" and not "am", and
   never the 12 o'clock edge, so "at 12:30 am" was 12:30 - noon. The same
   bug sat in the "tomorrow HH:MM am/pm" branch.
2. The reminder lane rewrote the time from his message into "at 12:30am"
   and dropped the cadence, so "every day" became a single reminder.
3. When the model passes its own minutes instead of a when, the phrase in
   his words is what should win - including the recurrence in it.

Driven from the message, with the model call a model actually makes.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus.agent import _parse_when  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)
MSG1 = "every day at 12:30 am remind me to check the box"
MSG2 = "set a daily reminder at 12:30 am to check the box"


def _turn(tmp_path, msg, tool, args):
    step = [{"tool_calls": [(tool, args)]}, {"content": "Done - that is set."}]
    app, srv = make_app(tmp_path, {"front": list(step), "worker": list(step)})
    app.cfg.timezone = "Asia/Calcutta"
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    app._local_now = lambda ts=None: NOW

    async def ask(summary, action_key="", **kw):
        return True
    app._ask_request = ask
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)
        return True
    app._say = say

    async def go():
        await app.handle({"text": msg, "message_id": 1})
        for _ in range(100):
            await asyncio.sleep(0.02)
            if app.store.schedules_all():
                break
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, said


def _only(app):
    rows = app.store.schedules_all()
    assert len(rows) == 1, rows
    return rows[0]


def test_the_message_with_the_models_own_minutes_is_a_daily_at_half_past_midnight(
        tmp_path):
    app, said = _turn(tmp_path, MSG1, "set_reminder",
                      {"minutes": 930, "text": "check the box"})
    row = _only(app)
    assert row["cron"] == "30 0 * * *", (row["cron"], row["every_seconds"])
    due = datetime.fromtimestamp(row["next_due"], IST)
    assert due == datetime(2026, 12, 18, 0, 30, tzinfo=IST), due


def test_his_words_keep_the_cadence_when_the_model_passes_only_minutes(
        tmp_path):
    app, said = _turn(tmp_path, MSG2, "set_reminder",
                      {"minutes": 930, "text": "check the box"})
    row = _only(app)
    assert row["cron"] == "30 0 * * *", (row["cron"], row["every_seconds"])


def test_the_models_daily_without_at_is_still_half_past_midnight(tmp_path):
    """"daily HH:MM" is stored as a 24-hour interval rather than a cron, by
    design; what matters is that the clock time is 00:30 and the cadence is
    a day."""
    app, said = _turn(tmp_path, MSG2, "set_reminder",
                      {"when": "daily 12:30 am", "text": "check the box"})
    row = _only(app)
    assert (row["cron"] == "30 0 * * *"
            or row["every_seconds"] == 86400), (row["cron"],
                                                row["every_seconds"])
    due = datetime.fromtimestamp(row["next_due"], IST)
    assert due == datetime(2026, 12, 18, 0, 30, tzinfo=IST), due


def test_twelve_thirty_am_is_half_past_midnight_not_noon():
    now = NOW.timestamp()
    for phrase in ("at 12:30 am", "12:30am", "at 12:30am"):
        _e, due, _c = _parse_when(phrase, "Asia/Calcutta", now=now)
        assert datetime.fromtimestamp(due, IST) == \
            datetime(2026, 12, 18, 0, 30, tzinfo=IST), (phrase, due)


def test_twelve_am_is_midnight():
    _e, due, _c = _parse_when("at 12 am", "Asia/Calcutta",
                              now=NOW.timestamp())
    assert datetime.fromtimestamp(due, IST) == \
        datetime(2026, 12, 18, 0, 0, tzinfo=IST), due


def test_tomorrow_half_past_midnight():
    _e, due, _c = _parse_when("tomorrow 12:30 am", "Asia/Calcutta",
                              now=NOW.timestamp())
    assert datetime.fromtimestamp(due, IST) == \
        datetime(2026, 12, 18, 0, 30, tzinfo=IST), due


def test_noon_is_still_noon():
    for phrase in ("at 12:30 pm", "12:30pm"):
        _e, due, _c = _parse_when(phrase, "Asia/Calcutta", now=NOW.timestamp())
        assert datetime.fromtimestamp(due, IST) == \
            datetime(2026, 12, 17, 12, 30, tzinfo=IST), (phrase, due)


def test_the_half_past_midnight_job_runs_at_the_time_he_named(
        tmp_path, monkeypatch):
    """00:30 is inside quiet hours 23-7, and that time is HIS.

    This test read "held to 07:00" until the owner decided the policy on
    12-21 (#286): a fire at a time he chose runs at that time - quiet hours
    exist to stop us interrupting him, not to overrule him - so the job
    fires at 00:30, once, and the next slot is the following night. The
    held half of the policy (a time WE chose) is pinned in
    tests/test_a_quiet_hold_is_on_the_record.py."""
    import time as _time

    class Clock:
        def __init__(self, at):
            self.at = at

        def __call__(self):
            return self.at

    clock = Clock(NOW.timestamp())
    monkeypatch.setattr(_time, "time", clock)
    app, said = _turn(tmp_path, MSG1, "set_reminder",
                      {"minutes": 930, "text": "check the box"})
    app._local_now = lambda ts=None: datetime.fromtimestamp(
        ts if ts is not None else clock.at, IST)
    sid = _only(app)["id"]
    app.trace = lambda *a, **k: None

    async def ok(*a, **k):
        return (1, True)
    app._delegate_fresh = ok

    async def tick():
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

    async def go():
        clock.at = datetime(2026, 12, 18, 0, 31, tzinfo=IST).timestamp()
        await tick()                        # 00:30 was his time: it fires
        after = app.store.schedule_get(sid)
        assert "held for quiet hours" not in (after["last_status"] or ""), \
            after["last_status"]
        assert after["last_status"] or app.store.schedule_runs(sid, 5), after
        nxt = datetime.fromtimestamp(after["next_due"], IST)
        assert nxt == datetime(2026, 12, 19, 0, 30, tzinfo=IST), nxt
        assert app.store.schedule_get(sid)["active"] == 1

    asyncio.run(go())


def test_a_bare_twelve_tomorrow_is_a_question_not_noon():
    """"tomorrow 12" is midnight or noon. The second parser read it as
    noon without asking, and it also had only the pm rule."""
    from solus.agent import _WhenError
    import pytest
    with pytest.raises(_WhenError) as e:
        _parse_when("tomorrow 12", "Asia/Calcutta", now=NOW.timestamp())
    assert "midnight or noon" in str(e.value), str(e.value)


def test_tomorrow_twelve_am_and_pm_are_both_right():
    for phrase, want in (("tomorrow 12am", datetime(2026, 12, 18, 0, 0,
                                                    tzinfo=IST)),
                         ("tomorrow 12pm", datetime(2026, 12, 18, 12, 0,
                                                    tzinfo=IST)),
                         ("tomorrow 12:30", datetime(2026, 12, 18, 12, 30,
                                                     tzinfo=IST)),
                         # main 12-17: a bare hour after a day word follows
                         # the one-off pm-if-ahead rule, so "tomorrow 7" is
                         # 19:00 and the ack names it. It was 07:00 here
                         # before that ruling.
                         ("tomorrow 7", datetime(2026, 12, 18, 19, 0,
                                                 tzinfo=IST))):
        _e, due, _c = _parse_when(phrase, "Asia/Calcutta",
                                  now=NOW.timestamp())
        assert datetime.fromtimestamp(due, IST) == want, (phrase, due)
