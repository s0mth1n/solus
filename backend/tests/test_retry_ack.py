"""A retried task says it is running again before its first step.

A task that failed is restarted from the app's own control path. Until now it
restarted in silence: the first thing he heard about the retry was the
result, or a tool step, and the line that says work has started was only ever
sent on the first start. These tests run the real control path against a real
worker and pin the order: the retry line is a text send, the worker's first
step is a real tool call, and the line comes first.
"""

import asyncio

from solus.agent import _ack_line, _retry_line
from test_core import make_app, run

TOOL = {"tool_calls": [("shell", {"command": "echo a"})]}
DONE = {"content": "It costs 40 a month."}


def ordered(app):
    """One log of the two things that must not swap."""
    log = []
    send = app.tg.send

    async def said(text, reply_to=None, buttons=None):
        log.append(("text", text))
        return await send(text, reply_to=reply_to, buttons=buttons)

    app.tg.send = said
    tool = app._trace_tool

    def traced(fn, out, ok, task_id, ms=None, call_id=None):
        log.append(("tool", task_id, fn.get("name")))
        return tool(fn, out, ok, task_id, ms=ms, call_id=call_id)

    app._trace_tool = traced
    return log


def failed_task(app, title="note app price", origin=1):
    """A task that started once, was acked then, and failed."""
    tid = app.store.task_create(title, "price it", origin_msg=origin)
    app.store.task_mark_acked(tid)          # its first start told him
    app.store.task_finish(tid, "failed", "ran out of time", [])
    return tid


def test_a_retry_says_it_is_running_again_before_its_first_step(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [TOOL, DONE]})
    log = ordered(app)
    tid = failed_task(app)
    try:
        async def go():
            await app._subagent_control(f"subagent_retry:{tid}")
            for _ in range(400):
                if any(e[0] == "tool" for e in log):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("the retried worker never moved")
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    texts = [i for i, e in enumerate(log) if e[0] == "text"]
    tools = [i for i, e in enumerate(log) if e[0] == "tool"]
    assert texts and tools, log
    assert texts[0] < tools[0], log[:6]
    assert log[texts[0]][1].startswith("Picking"), log[texts[0]]
    # the first start's line is not sent again
    assert log[texts[0]][1] != _ack_line("note app price", "note app price"), log


def test_the_retry_line_says_picked_up_not_started():
    """The sentence is the retry's own, not the start's with a new time."""
    assert _retry_line("compare note apps", "") == (
        "Picking that back up (comparing it again). I'll send you the result "
        "when it's done.")
    assert _retry_line("research the price of tea", "") == (
        "Picking that back up (researching it again). I'll send you the "
        "result when it's done.")
    assert _retry_line("t", "note app price") == (
        "Picking note app price back up. I'll send you the result when it's "
        "done.")
    assert "again" not in _ack_line("compare note apps", "")


def test_a_retry_that_is_refused_says_nothing_and_starts_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [TOOL, DONE]})
    log = ordered(app)
    # a task still running is the refused case now: a finished one is
    # retryable (row 35, 12-17)
    tid = app.store.task_create("note app price", "price it", origin_msg=1)
    try:
        async def go():
            out = await app._subagent_control(f"subagent_retry:{tid}")
            await asyncio.sleep(0.3)
            return out
        out = run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    assert out.get("ok") is False, out
    assert log == [], log


def ordered_at_first_step(app):
    """The log, and what had been said when the first tool step happened.

    The snapshot is taken inside the traced step, at the instant it runs.
    A test that reads the log after the step has been seen is reading a
    moving target: a task that finishes in a few milliseconds delivers its
    answer in the gap between the step and the read, and the log then holds
    the start line AND the answer - a delivered task, not a second start
    line. Measured on 88569275: 4 runs in 90 read two texts that way, and
    in every one of them the answer's send was stamped after the loop had
    already stopped watching (88ms and 135ms against a stop at 52ms).
    """
    log = []
    snap = {"before": None}
    send = app.tg.send

    async def said(text, reply_to=None, buttons=None):
        log.append(("text", text))
        return await send(text, reply_to=reply_to, buttons=buttons)

    app.tg.send = said
    tool = app._trace_tool

    def traced(fn, out, ok, task_id, ms=None, call_id=None):
        log.append(("tool", task_id, fn.get("name")))
        if snap["before"] is None:
            snap["before"] = [e[1] for e in log if e[0] == "text"]
        return tool(fn, out, ok, task_id, ms=ms, call_id=call_id)

    app._trace_tool = traced
    return log, snap


def test_a_fast_task_says_one_thing_and_it_is_the_answer(tmp_path):
    """A task that answers before the start line's wait is over costs ONE
    message: the answer (main 12-17).

    Twenty runs, because the two things here - the answer and the armed
    start line - are both live and only one may speak. A run that says the
    start line and then the answer 90ms later is two messages for one ask,
    every time, which is the shape this row exists to remove; the ordering
    was never wrong, being early was."""
    for n in range(20):
        home = tmp_path / f"fast{n}"
        home.mkdir()
        app, srv = make_app(home, {"worker": [TOOL, DONE]})
        app.cfg.ack_delay_s = 4.0          # the product's own wait
        try:
            async def go():
                tid = await app.delegate("note app price", "price it",
                                         origin=1)
                for _ in range(400):
                    row = app.store.task_get(tid)
                    if row is not None and row["delivered"]:
                        # a moment longer than the line's own wait would
                        # need, so a line that was NOT dropped has time to
                        # arrive and be counted
                        await asyncio.sleep(0.2)
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError(f"run {n}: the answer never landed")
            run(asyncio.wait_for(go(), timeout=40))
        finally:
            srv.stop()
        texts = [t for k, t in app.tg.sent if k == "text"]
        assert len(texts) == 1, (n, texts)
        assert "40 a month" in texts[0], (n, texts)
        assert not texts[0].startswith("Working on"), (n, texts)


def test_a_wait_that_expires_sends_the_start_line_first(tmp_path):
    """The other side of the wait, and the mutation that must red: with the
    hold at zero the line goes out at once, before the worker's first step,
    and it is the start line - never the retry's. Two messages here is
    correct, and it is what the fast-task test would report if the line
    were not dropped when the answer arrives."""
    app, srv = make_app(tmp_path, {"worker": [TOOL, DONE]})
    app.cfg.ack_delay_s = 0.0
    log, snap = ordered_at_first_step(app)
    try:
        async def go():
            await app.delegate("note app price", "price it", origin=1)
            for _ in range(2000):
                if snap["before"] is not None:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError("the worker never moved")
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    before = snap["before"] or []
    assert before == [_ack_line("price it", "note app price")], before
    assert not before[0].startswith("Picking"), before

def test_the_shipped_wait_is_the_product_default():
    """The number that ships is asserted, not just used.

    The suite runs the start line with a short hold (make_cfg sets it), which
    is right for tests about what the line says - but it means every other
    test would pass with any value at all. This reads the product's own
    default, so changing it has to be a deliberate edit to this line too."""
    from solus.config import Config
    cfg = Config(telegram_token_env="X", allowed_users=[1], providers=[])
    assert cfg.ack_delay_s == 4.0, cfg.ack_delay_s


def test_a_fast_task_says_one_thing_on_the_queue_route_too(tmp_path):
    """Both delivery routes drop the line, not just the direct one.

    With no delivery loop running a result is delivered by _handoff_result
    itself; with the loop running it is queued and the loop delivers it. The
    fast-task test above drives the first route (nothing starts the loop), so
    this one starts the loop and pins the second: the armed start line is
    dropped there too, and he still gets one message."""
    app, srv = make_app(tmp_path, {"worker": [TOOL, DONE]})
    app.cfg.ack_delay_s = 4.0
    try:
        async def go():
            delivery = asyncio.create_task(app._delivery_loop())
            try:
                tid = await app.delegate("note app price", "price it",
                                         origin=1)
                for _ in range(400):
                    row = app.store.task_get(tid)
                    if row is not None and row["delivered"]:
                        await asyncio.sleep(0.2)
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("the answer never landed")
            finally:
                delivery.cancel()
        run(asyncio.wait_for(go(), timeout=40))
    finally:
        srv.stop()
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert len(texts) == 1, texts
    assert "40 a month" in texts[0], texts

def test_the_drop_marks_the_line_before_it_cancels_the_wait(tmp_path):
    """The order inside _drop_ack, held without a race.

    A cancelled asyncio task only sees its cancellation at its next await, so
    today the skip flag happens to be set in time whichever order the two
    lines are in - which is exactly why nothing noticed when they were
    reversed. A property that matters and that no test can see is the thing
    this whole row was about, so the order is asserted directly: the armed
    wait, at the moment it is cancelled, must already be able to see that its
    line is dropped. A timer that records what _ack_dropped says about itself
    when cancel() is called makes the reversed order red."""
    app, srv = make_app(tmp_path, {"worker": [TOOL, DONE]})
    seen = {}

    class _Timer:
        """The one thing _drop_ack asks a timer: is it done, then cancel it."""

        def done(self):
            return False

        def cancel(self):
            seen["dropped_at_cancel"] = app._ack_dropped(7)

    try:
        app._ack_timers[7] = _Timer()
        app._drop_ack(7)
    finally:
        srv.stop()
    assert seen.get("dropped_at_cancel") is True, (
        "the wait was cancelled before the line was marked dropped: a "
        "cancellation that lands before its next await could then still send")
    assert app._ack_dropped(7)
    assert 7 not in app._ack_timers
