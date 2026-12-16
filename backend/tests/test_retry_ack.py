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


def test_an_ordinary_start_gets_one_line_and_no_retry_line(tmp_path):
    """The retry line belongs to a retry only: a fresh task still gets the
    single start line it had."""
    app, srv = make_app(tmp_path, {"worker": [TOOL, DONE]})
    log = ordered(app)
    try:
        async def go():
            await app.delegate("note app price", "price it", origin=1)
            for _ in range(400):
                if any(e[0] == "tool" for e in log):
                    return
                await asyncio.sleep(0.05)
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    texts = [e[1] for e in log if e[0] == "text"]
    assert len(texts) == 1, texts
    assert not texts[0].startswith("Picking"), texts
