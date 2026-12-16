"""A worker that needs a front-only tool hands the piece back.

The refusal loses the ask at the point where the model had already decided
the work was delegable, and it loses it invisibly: the worker says "not a
tool a worker can use", the model says it did the thing, and nothing
happened. The hand-back keeps the work: the worker's call is recorded
against the task, and the front performs that piece with its own tools
before the result is delivered.

send_person is the case that matters most - it is an action on another
person, so a silent loss is a social cost and not just a wasted ask.

The hand-back runs the tool directly, never through the model: a direct
call cannot re-delegate, so a hand-back cannot become a second round trip
or a re-delegation loop.
"""
import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)
MSG = "tell Priya I will be late, and confirm it went"
ARGS = {"name": "Priya", "words": "I will be late"}
STEPS = [{"tool_calls": [("send_person", ARGS)]},
         {"content": "I asked the front to send it."}]


class Harness:
    def __init__(self, tmp_path, fake=None):
        front = [{"tool_calls": [("delegate_task",
                                  {"title": "tell Priya", "brief": MSG})]},
                 {"content": "On it."}]
        self.app, self.srv = make_app(tmp_path, {"front": list(front),
                                                "worker": list(STEPS)})
        self.app.cfg.timezone = "Asia/Calcutta"
        self.app._local_now = lambda ts=None: NOW
        self.events = []
        self.calls = []
        orig = self.app.trace

        def trace(event, **fields):
            self.events.append((event, fields))
            return orig(event, **fields)
        self.app.trace = trace

        def fake_send_person(args, ctx, ap):
            self.calls.append(dict(args))
            return "Sent to Priya: I will be late."

        tools._IMPLS["send_person"] = fake or fake_send_person

    def names(self):
        return [e for e, _f in self.events]

    def worker_tool_results(self):
        """Every tool result the worker was handed, as the model saw it."""
        out = []
        for r in self.srv.requests:
            for m in (r.get("messages") or []):
                if (m or {}).get("role") == "tool":
                    out.append(str(m.get("content") or ""))
        return out

    def turn(self, deliver=True, text="I asked the front to send it."):
        """The front turn, the worker's call, and the delivery, in one loop.

        The worker runs on the turn's loop: a wait that starts a new loop
        after handle() returns leaves the worker task cancelled and reads as
        a worker that never asked (measured 12-17)."""
        async def go():
            await self.app.handle({"text": MSG, "message_id": 1})
            for _ in range(600):
                await asyncio.sleep(0.02)
                if "handback_requested" in self.names():
                    break
            if deliver and "handback_requested" in self.names():
                tid = self.app.store.tasks(5)[0]["id"]
                await self.app._deliver({"task_id": tid, "ok": True,
                                         "text": text})
            return "handback_requested" in self.names()
        return asyncio.run(go())

    def close(self):
        tools._IMPLS.pop("send_person", None)
        self.srv.stop()


def test_a_front_only_call_is_handed_back_and_the_front_does_it(tmp_path):
    """The whole shape: the worker asks for send_person, the call is kept
    against the task, and the delivery performs it with the front's tools."""
    h = Harness(tmp_path)
    try:
        assert h.turn(), h.names()[-6:]
        assert h.calls, "the front never ran send_person"
        assert h.calls[0].get("name") == "Priya", h.calls
        said = " ".join(b for _k, b in h.app.tg.sent)
        assert "Priya" in said, said
        assert "handback_done" in h.names(), h.names()[-8:]
    finally:
        h.close()


def test_the_worker_is_told_it_was_handed_back_not_that_it_was_done(tmp_path):
    """The worker must not be able to read its call as done: the trace names
    the tool, and the worker is told the front will do that piece."""
    h = Harness(tmp_path)
    try:
        assert h.turn(deliver=False), h.names()[-6:]
        asked = [f for e, f in h.events if e == "handback_requested"]
        assert asked and asked[0].get("tool") == "send_person", asked
        told = " ".join(h.worker_tool_results()).lower()
        assert "handed back" in told, h.worker_tool_results()[-3:]
        assert "done" not in told.split("handed back")[1][:40], told[-400:]
    finally:
        h.close()


def test_delegation_itself_is_never_handed_back(tmp_path):
    """A hand-back of delegate_task would start a task from inside a
    delivery: it is refused and traced instead, and the result is untouched."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    events = []
    orig = app.trace
    app.trace = lambda event, **f: (events.append(event), orig(event, **f))
    app.handback(7, "delegate_task", {"title": "x", "brief": "y"})
    try:
        out = asyncio.run(app._run_handbacks(7, {"text": "done"}))
    finally:
        srv.stop()
    assert out.get("text") == "done", out
    assert "handback_refused_loop" in events, events
    assert app.store.tasks(3) == [], app.store.tasks(3)


def test_a_card_waiting_for_his_tap_does_not_stall_the_delivery(tmp_path):
    """send_person shows a card and waits up to ten minutes for his tap. The
    delivery loop is serial, so the hand-back must not sit on that wait: the
    card is already on his screen and the answer says the piece is waiting.
    The piece is shielded, not cancelled - cancelling at the await would
    abort the send the tap had just authorised."""
    h = Harness(tmp_path)
    h.app.HANDBACK_WAIT_S = 0.15
    ran = []

    async def slow(args, ctx, ap):
        ran.append(dict(args))
        await asyncio.sleep(0.5)
        return ('Sent to Priya on WhatsApp: "I will be late" (recorded in '
                'the delivery ledger, #1).')
    tools._IMPLS["send_person"] = slow

    async def go():
        await h.app.handle({"text": MSG, "message_id": 1})
        for _ in range(600):
            await asyncio.sleep(0.02)
            if "handback_requested" in h.names():
                break
        tid = h.app.store.tasks(5)[0]["id"]
        t0 = time.monotonic()
        await h.app._deliver({"task_id": tid, "ok": True,
                              "text": "I asked the front to send it."})
        took = time.monotonic() - t0
        await asyncio.sleep(0.8)
        return took
    try:
        took = asyncio.run(go())
    finally:
        h.close()
    assert took < 0.45, f"the delivery sat on the card for {took:.2f}s"
    said = " ".join(b for _k, b in h.app.tg.sent)
    assert "waiting on your tap" in said, said
    assert ran, "the piece never ran"
    assert "handback_waiting" in h.names(), h.names()[-8:]
    late = [f for e, f in h.events if e == "handback_done" and f.get("late")]
    assert late, h.events[-8:]
