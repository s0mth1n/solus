"""The turn trace names the tools the model was given (12-17).

"No tool was called" and "the tool was not offered" look identical in a log
that records only the call. That question cost three rounds tonight: he
asked for a reminder, no tool ran, and nothing in the trace could say
whether set_reminder had been on the list at all.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 23, 50, tzinfo=IST)


def _drive(tmp_path, text):
    app, srv = make_app(tmp_path, {"front": [lambda b: {"content": "ok"}],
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
        await app.handle({"text": text, "message_id": 1})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return events


def test_the_trace_names_the_tools_the_model_was_given(tmp_path):
    events = _drive(tmp_path, "set a daily reminder at 12:30 am to check the box")
    turns = [f for e, f in events if e == "llm_turn"]
    assert turns, [e for e, _f in events]
    turn = turns[0]
    assert "set_reminder" in (turn.get("offered") or []), turn.get("offered")
    names = turn.get("offered") or []
    assert turn.get("offered_n") == 30, turn.get("offered_n")
    assert len(names) == 30, (len(names), turn["offered_n"])
    # the front-only rule still holds on the same line, so one log line
    # answers both questions: what was offered, and whether the turn could
    # hand its ask away
    assert "delegate_task" not in (turn.get("offered") or []), turn


def test_the_trace_keeps_both_ends_of_a_long_tool_list():
    """A prefix hid manage_schedule at index 42 - the tool a "cancel my 5pm"
    turn needs - while the field was added to answer exactly that question.
    Both ends are kept, and the count is a separate field."""
    from solus.agent import _offered_names
    many = [{"function": {"name": f"t{i}"}} for i in range(60)]
    got = _offered_names(many)
    assert got[:20] == [f"t{i}" for i in range(20)], got[:20]
    assert got[-20:] == [f"t{i}" for i in range(40, 60)], got[-20:]
    assert "t42" in got, got
    short = [{"function": {"name": f"s{i}"}} for i in range(12)]
    assert _offered_names(short) == [f"s{i}" for i in range(12)]
