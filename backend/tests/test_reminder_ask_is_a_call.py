"""A reminder ask is a call, and the two tools say which is which (12-17).

He asked "set a daily reminder at 12:30 am to check the box" and heard the
guard's own sentence. The trace said the tool was offered, the model was the
normal model with light off, and it made zero calls. Two phrasings failed the
same way.

The prompt sent "every X" to schedule_task, described as work, while
set_reminder described a one-shot with nothing about a cadence. A DAILY
REMINDER fitted neither description, so there was no obvious call to make.

WHAT THIS FILE CAN AND CANNOT SAY: a scripted model shows the call is
possible and that the instruction is in front of it. It cannot show the real
model obeys; that needs the box. But one thing it can do that source-reading
cannot: assert the strings in the REQUEST the model receives, because the
first attempt at this fixed a description the model never saw - the map is
what reaches the tools array, not the schema text above it.
"""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 23, 50, tzinfo=IST)
ASK = "set a daily reminder at 12:30 am to check the box"


def _drive(tmp_path, ask, steps):
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def say(t, reply_to=None, **kw):
        return True
    app._say = say

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, srv, events


def _sent(app, srv, events):
    """The tools array and the system message, as the model received them."""
    body = srv.requests[0]
    tools = {((t or {}).get("function") or {}).get("name"):
             ((t or {}).get("function") or {}).get("description")
             for t in (body.get("tools") or [])}
    system = " ".join(str(m.get("content") or "")
                      for m in (body.get("messages") or [])
                      if m.get("role") == "system")
    return tools, system


def test_the_sent_schema_says_a_repeating_reminder_is_this_tool(tmp_path):
    """In the REQUEST, not in the source: the first version of this changed a
    description the model never received.

    THE ASK HAS NO TIME ON PURPOSE (12-17). A cadence with a resolved time is
    set by the product now, without a model call, so a test that reads the
    REQUEST must use an ask the model still gets: "remind me to check the box"
    resolves to no time, so the turn reaches the model and its tools array.
    """
    app, srv, events = _drive(tmp_path, "remind me to check the box",
                              [{"content": "ok"}])
    tools, system = _sent(app, srv, events)
    desc = (tools.get("set_reminder") or "").lower()
    assert "repeating" in desc, desc
    assert "schedule_task" in desc, (
        "the description has to name the tool a repeating reminder is not: "
        + desc)


def test_the_sent_prompt_names_the_word_that_decides(tmp_path):
    app, srv, events = _drive(tmp_path, "remind me to check the box",
                              [{"content": "ok"}])
    tools, system = _sent(app, srv, events)
    assert "never a description" in system, system[-400:]
    assert "nothing was set" in system, system[-400:]
    # the rule the model can apply, rather than a judgement: the word
    # "remind" decides, and a job he wants done is schedule_task
    assert '"remind"' in system or "remind" in system, system[-600:]
    assert "schedule_task" in system, system[-600:]


def test_a_reminder_ask_reaches_set_reminder_with_a_cadence(tmp_path):
    app, srv, events = _drive(
        tmp_path, "remind me every day at 8 to check the box",
        [{"tool_calls": [("set_reminder",
                          {"when": "every day at 8",
                           "text": "check the box"})]},
         {"content": "Set for 8am every day."}])
    calls = [f for e, f in events if e == "tool_call"]
    mine = [c for c in calls if c.get("tool") == "set_reminder"]
    assert mine, calls
    assert mine[0].get("ok"), mine
    # THE ROW IS THE ASSERTION, UNCONDITIONALLY (gate 12-17): a guarded read
    # made "no row" look like "nothing to check", and the test passed while
    # the cadence was being thrown away and the reminder landed an hour
    # later. A daily reminder that fires once is the bug.
    rows = app.store.db.execute(
        "SELECT text, every_seconds, cron FROM schedules").fetchall()
    assert rows, ("a daily reminder wrote no schedule row: "
                  + str([e for e, _f in events][-10:]))
    assert any(r["every_seconds"] or r["cron"] for r in rows), \
        [dict(r) for r in rows]


def test_a_work_ask_on_a_cadence_reaches_schedule_task(tmp_path):
    """The other side of the same line: "check the box every day at 8" is a
    job he wants done, so it is schedule_task and not a reminder. A prompt
    that fixes one by breaking the other is the trade nobody wants."""
    app, srv, events = _drive(
        tmp_path, "check the box every day at 8",
        [{"tool_calls": [("schedule_task",
                          {"when": "every day at 8",
                           "text": "check the box"})]},
         {"content": "Scheduled."}])
    calls = [f for e, f in events if e == "tool_call"]
    sched = [c for c in calls if c.get("tool") == "schedule_task"]
    assert sched, calls
    # the call went through as work: the store read is left to the schedule
    # suite, because a second Store in the same process races the schema
    # migration here (duplicate column full_tools) and that is a harness
    # artefact, not this rule
    assert sched[0].get("ok"), sched


def test_a_bare_number_without_at_is_not_a_time():
    """The reader takes a bare hour only after "at", and only 0-23. With the
    "at" optional and the number unbounded, "every day 8 times" became 08:00
    and "every day 2 hours of study" became 02:00."""
    from stick.agent import _recurrence_from_turn
    assert _recurrence_from_turn("remind me every day at 8 to check the box") \
        == "every day at 8"
    assert _recurrence_from_turn("daily at 8") == "daily at 8"
    assert _recurrence_from_turn("every day 8 times") is None
    assert _recurrence_from_turn("every day 2 hours of study") is None
    # no cadence, no recurrence: the one-shot path is right for this one
    assert _recurrence_from_turn("remind me at 8 to check the box") is None


def test_the_row_assertion_reds_when_the_row_is_missing(tmp_path):
    """The assertion that caught the last cut: a set_reminder call that
    reports ok but writes no schedule row fails here."""
    app, srv, events = _drive(
        tmp_path, "remind me every day at 8 to check the box",
        [{"tool_calls": [("set_reminder",
                          {"when": "every day at 8",
                           "text": "check the box"})]},
         {"content": "Set."}])
    rows = app.store.db.execute(
        "SELECT text, every_seconds, cron FROM schedules").fetchall()
    assert rows, "a daily reminder wrote no schedule row"
    assert any(r["cron"] == "0 8 * * *" for r in rows), [dict(r) for r in rows]


def test_the_reader_supplies_the_cadence_when_the_model_passes_no_when(tmp_path):
    """THE SHAPE THE BOX ACTUALLY HIT (gate 12-17): the model calls
    set_reminder with only the text, and the cadence comes from his own words
    through _recurrence_from_turn. Every scripted call above passes when=
    itself, so the row came from _parse_when(when) and the reader was never
    consulted on the tool path - mutating it to None left the file green."""
    app, srv, events = _drive(
        tmp_path, "remind me every day at 8 to check the box",
        [{"tool_calls": [("set_reminder", {"text": "check the box"})]},
         {"content": "Set for 8 every morning."}])
    rows = app.store.db.execute(
        "SELECT text, every_seconds, cron FROM schedules").fetchall()
    assert rows, ("a daily reminder with no 'when' from the model wrote no "
                  "schedule row: " + str([e for e, _f in events][-10:]))
    assert any(r["cron"] == "0 8 * * *" for r in rows), [dict(r) for r in rows]
