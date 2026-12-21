"""A time that points backwards is not a time in the future (main 12-21).

"remind me in -3 minutes to stretch" set a row three minutes AFTER now and
answered "Reminder set for 23:50 (in 3 minutes): stretch". _relative_minutes
read the quantity and dropped the minus, so the one offset that can never be a
future time became exactly that.

TWO PATHS WRITE THAT ROW, AND BOTH ARE DRIVEN HERE: set_reminder when the
model calls it, and _reminder_backstop when it does not - the backstop exists
so the row is written whether or not the model cooperates, so a fix in the
tool alone would leave the live symptom in place.

A backwards offset is refused in the shape a passed clock already gets: no
row, and a question naming what he said and what the forward reading would be.
"""
import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

TZ = "Asia/Calcutta"
NOW = datetime(2026, 12, 21, 23, 47, tzinfo=ZoneInfo(TZ))
ASK = "remind me in -3 minutes to stretch"
REFUSAL = "in -3 minutes has passed - did you mean in 3 minutes?"


def _drive(tmp_path, ask, steps):
    """His turn, driven the way the reminder tests drive it: a pinned clock,
    a scripted model, and what _say was given."""
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: NOW
    said = []

    async def say(t, reply_to=None, **kw):
        said.append(t)
        return 1
    app._say = say

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, said


def test_the_tool_sets_no_row_for_a_backwards_offset(tmp_path):
    """Path 1: the model makes the call, and the minutes come back from his
    own words. Before the fix this was the row three minutes out and the ack
    naming it."""
    app, said = _drive(tmp_path, ASK, [
        {"tool_calls": [("set_reminder", {"text": "stretch",
                                          "minutes": 60})]},
        {"content": "ok"}])
    assert [dict(r) for r in app.store.reminders_upcoming(5)] == [], said
    assert any(REFUSAL in s for s in said), said
    assert not any("Reminder set" in s for s in said), said


def test_the_backstop_sets_no_row_for_a_backwards_offset(tmp_path):
    """Path 2, with no model call at all: the backstop alone wrote the row
    three minutes out, so the fix has to live there too."""
    app, said = _drive(tmp_path, ASK, [{"content": "ok"}])
    assert [dict(r) for r in app.store.reminders_upcoming(5)] == [], said
    assert any(REFUSAL in s for s in said), said


def test_the_reader_keeps_the_minus_and_still_reads_the_forward_one():
    """The reader itself, both ways. A minus with no "in" is not an offset at
    all - the phrase has to carry the "in" that makes it one - so that
    sentence is asserted here too rather than assumed."""
    from solus import agent as ag
    assert ag._relative_minutes("in -3 minutes") == -3
    assert ag._relative_minutes("remind me in -2 hours to stretch") == -120
    assert ag._relative_minutes("remind me in 3 minutes to stretch") == 3
    assert ag._relative_minutes("remind me in an hour and a half") == 90
    assert ag._relative_minutes("-3 minutes") is None


def test_the_forward_offset_still_sets_its_row(tmp_path):
    """The refusal is for a backwards offset only: the same sentence with the
    minus taken off is a reminder at now plus three, and it is set."""
    app, said = _drive(tmp_path, "remind me in 3 minutes to stretch",
                       [{"content": "ok"}])
    rows = [dict(r) for r in app.store.reminders_upcoming(5)]
    assert len(rows) == 1, said
    assert rows[0]["text"] == "stretch", rows
    assert datetime.fromtimestamp(rows[0]["due"], ZoneInfo(TZ)) == \
        NOW + timedelta(minutes=3), rows
