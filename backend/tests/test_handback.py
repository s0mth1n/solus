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

from stick import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)
MSG = "tell Priya I will be late, and confirm it went"
ARGS = {"name": "Priya", "words": "I will be late"}
#: the worker's tool call, its answer, and one more for the repair pass a
#: tool error always spends (without it the third call gets the mock's "?")
STEPS = [{"tool_calls": [("send_person", ARGS)]},
         {"content": "I asked the front to send it."},
         {"content": "I asked the front to send it."}]


class Harness:
    """A real front turn, a real worker, and the app's own delivery.

    No delivery loop runs here, so _handoff_result delivers the finished
    task directly - which is the path a harness without loops takes. The
    test never calls _deliver itself: a second delivery alongside the app's
    own delivered the result twice and hid the boundary sentence (12-17).
    """

    def __init__(self, tmp_path, fake=None):
        # callables, not lists: a tool error spends an extra worker pass and
        # the app can re-run a task, and a list script hands the mock's "?"
        # back as the final text the moment the order shifts (12-17)
        def front_step(body):
            msgs = body.get("messages") or []
            if any(m.get("role") == "tool" for m in msgs):
                return {"content": "On it."}
            return {"tool_calls": [("delegate_task",
                                    {"title": "tell Priya", "brief": MSG})]}

        def worker_step(body):
            msgs = body.get("messages") or []
            if any(m.get("role") == "tool" for m in msgs):
                return {"content": "I asked the front to send it."}
            return {"tool_calls": [("send_person", ARGS)]}

        self.app, self.srv = make_app(tmp_path, {
            "front": [front_step], "worker": [worker_step],
            "quick": [lambda body: {"content": ""}],
            "memory": [lambda body: {"content": ""}]})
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

    def when(self, name, step=None):
        for e, f in self.events:
            if e == name and (step is None or f.get("step") == step):
                return f.get("ts") or 0
        return None

    async def until_worker_told(self, needle, timeout=5.0):
        """Wait until the worker's own log carries `needle`.

        The log is the mock server's request log, and it is written by the
        worker's NEXT request - issued by a background task the front turn
        does not await. Sampling it once at the end of the turn read it
        before the hand-back result existed and saw only the delegation's
        {"state": "started"} (issue #320: green here, red on the CI runner,
        same head).

        Bounded on purpose. A worker that never gets the hand-back must fail
        the assertion on the absence; a wait that passed when the thing
        never arrived would be the same lie as a test that passes without
        the fix."""
        end = time.monotonic() + float(timeout)
        while time.monotonic() < end:
            if any(needle in r.lower()
                   for r in self.worker_tool_results()):
                return True
            await asyncio.sleep(0.02)
        return False

    def worker_tool_results(self):
        """Every tool result the worker was handed, as the model saw it."""
        out = []
        for r in self.srv.requests:
            for m in (r.get("messages") or []):
                if (m or {}).get("role") == "tool":
                    out.append(str(m.get("content") or ""))
        return out

    async def turn(self, wait=40.0, until=None):
        """The front turn, the worker's call, and the app's own delivery.

        Everything runs inside the caller's loop: the worker and the
        hand-back piece live on it, so a test that closed the loop after the
        delivery would tap a card that no longer exists and read a piece
        that had already been cancelled (measured 12-17)."""
        await self.app.handle({"text": MSG, "message_id": 1})
        end = time.monotonic() + wait
        while time.monotonic() < end:
            await asyncio.sleep(0.02)
            if "handback_requested" in self.names() \
                    and (until is None or until()):
                return True
        return "handback_requested" in self.names()

    def close(self):
        tools._IMPLS.pop("send_person", None)
        self.srv.stop()


def test_a_front_only_call_is_handed_back_and_the_front_does_it(tmp_path):
    """The whole shape: the worker asks for send_person, the call is kept
    against the task, and the delivery performs it with the front's tools."""
    h = Harness(tmp_path)

    async def go():
        return await h.turn(until=lambda: "deliver_step" in h.names())
    try:
        assert asyncio.run(go()), h.names()[-6:]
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

    async def go():
        if not await h.turn():
            return False
        # THE LOG IS STILL BEING FILLED (issue #320): the worker's next
        # request writes it, and that request is issued off the front turn.
        # Wait for the result to exist before reading it, with a bound.
        return await h.until_worker_told("handed back")
    try:
        assert asyncio.run(go()), h.worker_tool_results()[-3:]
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
    delivery must not sit on that wait: the card is already on his screen and
    the answer says so. The piece is shielded, not cancelled - cancelling at
    the await would abort the send the tap had just authorised - and the tap
    still sends."""
    h = Harness(tmp_path)
    h.app.HANDBACK_WAIT_S = 0.15
    tapped = []

    async def carded(args, ctx, ap):
        ok = await ap._ask_approval(
            ap._new_request_id(), str(args.get("words") or ""), "",
            kind="send", label=f"message to {args.get('name')}",
            wants=f"Send this to {args.get('name')}?",
            needs=("target",), target=str(args.get("name") or ""),
            park_front=True)
        tapped.append(ok)
        return ('Sent to Priya on Telegram: "I will be late".'
                if ok else "Not sent: he said no.")
    tools._IMPLS["send_person"] = carded

    async def go():
        ok = await h.turn(until=lambda: h.when("deliver_step", "sent")
                          is not None)
        boundary = " ".join(str(b) for _k, b in h.app.tg.sent)
        took = (h.when("deliver_step", "sent") or 0) \
            - (h.when("handback_requested") or 0)
        pend = next(iter(h.app.pending_approvals.values()))
        pend["granted"] = True
        pend["event"].set()
        await asyncio.sleep(0.8)
        return ok, boundary, took
    try:
        ok, boundary, took = asyncio.run(go())
    finally:
        h.close()
    assert ok, h.names()[-8:]
    assert "waiting on your tap" in boundary, boundary[-400:]
    assert took < 1.0, f"the delivery sat on the card for {took:.2f}s"
    assert tapped == [True], tapped
    after = " ".join(b for _k, b in h.app.tg.sent)
    assert "Sent to Priya" in after, after[-400:]
    late = [f for e, f in h.events if e == "handback_done" and f.get("late")]
    assert late, h.events[-8:]


def _piece_app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    said = []

    async def say(t, reply_to=None, **kw):
        said.append(str(t))
        return True
    app._say = say
    events = []
    orig = app.trace
    app.trace = lambda event, **f: (events.append((event, f)),
                                    orig(event, **f))
    app.events = events
    return app, srv, said


def test_a_slow_piece_with_no_card_says_so_and_then_reports(tmp_path):
    """Only a piece actually blocked on a card may say "tap". A slow search
    has no card, so the answer says it is still running - and when the piece
    lands, its result reaches him, because the delivery already moved on."""
    app, srv, said = _piece_app(tmp_path)
    app.HANDBACK_WAIT_S = 0.1
    ran = []

    async def slow(args, ctx, ap):
        ran.append(dict(args))
        await asyncio.sleep(0.4)
        return "History: 3 matches for the car note."
    tools._IMPLS["send_person"] = slow
    app.handback(42, "send_person", ARGS)

    async def go():
        out = await app._run_handbacks(42, {"text": "base", "task_id": 42})
        await asyncio.sleep(0.8)
        return out
    try:
        out = asyncio.run(go())
    finally:
        tools._IMPLS.pop("send_person", None)
        srv.stop()
    assert "still running" in out.get("text", ""), out
    assert "waiting on your tap" not in out.get("text", ""), out
    # A PROMISE MAY NOT OUTLIVE THE PROCESS THAT MADE IT (12-19): the late
    # result lands through a callback in this process, so the sentence says
    # what happens if a restart gets there first.
    assert "if I restart before it finishes" in out.get("text", ""), out
    assert any("History: 3 matches" in t for t in said), said
    assert ran, "the piece never ran"


def test_a_late_failure_reaches_him(tmp_path):
    """A piece that fails after the boundary is the silent loss the
    hand-back exists to prevent: it must be said, not only traced."""
    app, srv, said = _piece_app(tmp_path)
    app.HANDBACK_WAIT_S = 0.1

    async def fails(args, ctx, ap):
        await asyncio.sleep(0.3)
        return "error: the record store is locked"
    tools._IMPLS["send_person"] = fails
    app.handback(43, "send_person", ARGS)

    async def go():
        out = await app._run_handbacks(43, {"text": "base", "task_id": 43})
        await asyncio.sleep(0.8)
        return out
    try:
        out = asyncio.run(go())
    finally:
        tools._IMPLS.pop("send_person", None)
        srv.stop()
    assert "still running" in out.get("text", ""), out
    line = " ".join(said)
    assert "did not go through" in line, said
    assert "store is locked" in line, said
    late = [f for e, f in app.events if e == "handback_failed" and f.get("late")]
    assert late, app.events[-8:]


def test_a_piece_that_exits_nonzero_is_not_handed_over_as_a_result(tmp_path):
    """A failed command whose text does not start with "error" is a failure.

    The hand-back decided success by the first six characters of the tool's
    own prose, so `exit 3` came back as "exit 3 (no network)" appended to the
    delivery - a failure described as a result, which is how he comes to
    believe a thing ran when it did not (main 12-17).
    """
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    app.__dict__["_handbacks"] = {"7": [
        {"name": "shell", "args": {"command": "exit 3"}}]}
    res = asyncio.run(app._run_handbacks(7, {"task_id": 7, "text": "Done."}))
    text = str(res.get("text") or "")
    assert "did not go through" in text, text
    assert "exit 3" in text, text
    srv.stop()


def test_a_piece_that_exits_zero_is_still_a_result(tmp_path):
    """The other half: a command that worked is not called a failure."""
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    app.__dict__["_handbacks"] = {"8": [
        {"name": "shell", "args": {"command": "echo fine"}}]}
    res = asyncio.run(app._run_handbacks(8, {"task_id": 8, "text": "Done."}))
    text = str(res.get("text") or "")
    assert "did not go through" not in text, text
    assert "fine" in text, text
    srv.stop()


def test_a_handback_cannot_reach_the_admin_block(tmp_path):
    """A worker asking for an admin tool does not get it run by the front.

    _run_handbacks built its own context with no gate and every group on, and
    run_tool's door is not consulted for origin="internal" - so memory_file,
    commitment, skills_admin and list_schedules all ran there, none of which
    the front turn that spawned the work could call without use_toolsets. The
    hand-back now inherits the turn's groups and gate, and the gate is read
    in the loop itself.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ran = []
    tools._IMPLS["list_schedules"] = lambda args, ctx, ap=None: (
        ran.append(1), "no schedules")[1]
    app.handback(7, "list_schedules", {})
    try:
        out = asyncio.run(app._run_handbacks(7, {"text": "done"}))
    finally:
        tools._IMPLS.pop("list_schedules", None)
        srv.stop()
    assert not ran, "the admin tool ran through a hand-back"
    text = str(out.get("text") or "")
    assert "did not go through" in text, text
    assert "admin tool" in text and "use_toolsets" in text, text


def test_a_handback_inherits_the_groups_the_front_keeps_off(tmp_path):
    """The settings group is off on every front turn by default. A hand-back
    is the model's request wearing our own call's clothes, so it does not get
    a group the front itself cannot use."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ran = []
    tools._IMPLS["agent_settings"] = lambda args, ctx, ap=None: (
        ran.append(1), "settings")[1]
    app.handback(7, "agent_settings", {"action": "get"})
    try:
        out = asyncio.run(app._run_handbacks(7, {"text": "done"}))
    finally:
        tools._IMPLS.pop("agent_settings", None)
        srv.stop()
    assert not ran, "a settings tool ran through a hand-back"
    assert "did not go through" in str(out.get("text") or "")


def test_a_worker_tool_the_front_does_not_have_still_hands_back(tmp_path):
    """The other direction, so the refusal cannot be satisfied by refusing
    everything: need_access is worker-only and is the documented hand-back
    that must keep working (a blocked worker declares the access it lacks)."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("phone task", "text Priya")
    events = []
    orig = app.trace
    app.trace = lambda event, **f: (events.append((event, f)),
                                    orig(event, **f))[1]
    app.handback(tid, "need_access", {"kind": "phone",
                                      "label": "his phone",
                                      "why": "to text Priya"})
    try:
        asyncio.run(app._run_handbacks(tid, {"text": "done"}))
    finally:
        srv.stop()
    done = [f for e, f in events
            if e == "handback_done" and f.get("tool") == "need_access"]
    assert done, [e for e, _f in events]
    assert not [e for e, _f in events if e == "handback_admin_refused"]


def test_a_slow_piece_is_not_announced_as_a_tap_he_never_gave(tmp_path):
    """The boot line names the cause the record carries (12-19).

    A piece that was waiting on a card and one that was merely slow are two
    different answers. The line said "waiting for your tap" for both, so a
    slow search was reported at boot as a card he had not answered.
    """
    from stick.agent import _orphan_line
    assert "your tap" not in _orphan_line([(4, "history_search", False)])
    assert "no result from it" in _orphan_line([(4, "history_search", False)])
    # the card case keeps the answer it cannot give: the tap may have landed
    assert "can't tell whether it went through" in _orphan_line(
        [(4, "send_person", True)])
    mixed = _orphan_line([(4, "send_person", True),
                          (5, "history_search", False)])
    assert "1 were waiting for your tap" in mixed and "1 were still running" \
        in mixed, mixed
