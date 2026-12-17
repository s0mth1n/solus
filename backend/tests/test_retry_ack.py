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
    tid = app.store.task_create("note app price", "price it", origin_msg=1)
    app.store.task_finish(tid, "done", "it is 40 a month", [])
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


def test_an_ordinary_start_gets_one_line_and_no_retry_line(tmp_path):
    """The retry line belongs to a retry only: a fresh task still gets the
    single start line it had.

    TWENTY RUNS, AND THE LINE IS COUNTED AT THE STEP (12-17). The single run
    this used to do could not hold a line that only sometimes appears twice,
    and it read the log after the worker's first step instead of at it, so a
    task that answered quickly was counted as a second start line: two
    messages where one belongs is the shape this row exists to catch, and a
    legitimate answer arriving in the window made the test call it one. What
    it pins is the ordering it names - before the worker's first step, one
    line, the start line, never the retry's - and that is settled at the
    step, not after it."""
    for n in range(20):
        home = tmp_path / f"run{n}"
        home.mkdir()
        app, srv = make_app(home, {"worker": [TOOL, DONE]})
        log, snap = ordered_at_first_step(app)
        try:
            async def go():
                await app.delegate("note app price", "price it", origin=1)
                for _ in range(2000):
                    if snap["before"] is not None:
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError(f"run {n}: the worker never moved")
            run(asyncio.wait_for(go(), timeout=60))
        finally:
            srv.stop()
        before = snap["before"] or []
        assert len(before) == 1, (n, before, log)
        assert before[0] == _ack_line("price it", "note app price"), (n, before)
        assert not before[0].startswith("Picking"), (n, before)
