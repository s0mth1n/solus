"""A claim with no tool call behind it gets one more turn (12-17).

THE SHAPE THE BOX HIT, measured on bd13f357: his chat already contained the
guard's correction sentence four or five times, because the guard had written
it there on earlier turns. Ask "remind me to check the box at 12:30 every
day" again and the turn came back with effort_tier simple, light=false,
offered_n 30, tool_calls 0, no schedules row, and the sentence again. The
same ask on a clean DB calls the tool and writes the row.

So a clean fixture proves nothing here, which is why every test below seeds
the history with that sentence first. What the retry does is not teach the
model anything: it gives the turn one more pass with the tools in front of it
and says out loud that the answer described an outcome instead of calling
for it.

WHAT THIS CANNOT SAY: a scripted model shows the retry fires and that the
call it then makes writes the row. It cannot show the real model obeys on
that contaminated history; that is the box.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402
from solus.agent import CHAT_SESSION  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 23, 50, tzinfo=IST)
ASK = "remind me to check the box at 12:30 every day"

# the guard's own line, as it sits in his history
CORRECTION = ("I did not change your reminders: nothing was written, so "
              "nothing changed.")


def _drive(tmp_path, ask, steps, history=5):
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    for _ in range(history):
        app.store.add_message(CHAT_SESSION, "user", ask)
        app.store.add_message(CHAT_SESSION, "assistant", CORRECTION)
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def say(t, reply_to=None, **kw):
        return True
    app._say = say

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, srv, events


def test_a_claim_with_no_call_is_re_run_and_the_call_writes_the_row(tmp_path):
    app, srv, events = _drive(
        tmp_path, ASK,
        [{"content": CORRECTION},
         {"tool_calls": [("set_reminder", {"text": "check the box"})]},
         {"content": "Set for 12:30 every day."}])
    fired = [f for e, f in events if e == "claim_without_call_retry"]
    assert fired, ("the unbacked claim was answered as if it were a reply: "
                   + str([e for e, _f in events][-12:]))
    assert len(srv.requests) >= 2, "no second request reached the model"
    # the second request carries the note and the tools
    body = srv.requests[1]
    said = " ".join(str(m.get("content") or "")
                    for m in (body.get("messages") or []))
    assert "without calling any tool" in said, said[-600:]
    assert body.get("tools"), "the retry went out with no tools to call"
    calls = [f for e, f in events if e == "tool_call"]
    assert [c for c in calls if c.get("tool") == "set_reminder"], calls
    rows = app.store.db.execute(
        "SELECT text, every_seconds, cron FROM schedules").fetchall()
    assert rows, ("the contaminated history produced no schedule row: "
                  + str([e for e, _f in events][-12:]))


def test_the_retry_is_bounded_to_one_per_turn(tmp_path):
    """Two claims in a row must not become a loop: the second claim stands
    (wrong, and the guard still backstops it) rather than re-asking forever."""
    app, srv, events = _drive(
        tmp_path, ASK,
        [{"content": CORRECTION}, {"content": CORRECTION},
         {"content": CORRECTION}, {"content": CORRECTION}])
    fired = [f for e, f in events if e == "claim_without_call_retry"]
    assert len(fired) == 1, fired
    assert len(srv.requests) <= 3, len(srv.requests)


def test_a_turn_that_called_a_tool_is_not_re_run(tmp_path):
    """A real call followed by a sentence about what it did is an answer, not
    a claim: re-running it would double the work."""
    app, srv, events = _drive(
        tmp_path, ASK,
        [{"tool_calls": [("set_reminder", {"text": "check the box"})]},
         {"content": "Done: check the box at 12:30 every day."}])
    assert not [f for e, f in events if e == "claim_without_call_retry"]
    rows = app.store.db.execute("SELECT text FROM schedules").fetchall()
    assert rows, [e for e, _f in events][-10:]
