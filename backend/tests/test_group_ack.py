"""A group delegation says the work started before the first sibling moves.

The single delegate_task path has said one line, in our own words, before the
worker's first step since 12-16. A group delegation did not: it reacted and
started the siblings, so the first thing he saw was a tool step or a result.
This pins the order on both paths in one real run: the ack is a text send,
the first step is a real tool call, and the ack has to come first.
"""

import asyncio
import json

from solus.agent import _ack_line
from test_core import make_app, run

GROUP = {"goal": "compare two note apps and recommend one",
         "tasks": [{"title": "note app A", "brief": "price and limits"},
                   {"title": "note app B", "brief": "price and limits"}]}


def ordered(app):
    """One log of the two things that must not swap: what he was told, and
    the worker's tool calls."""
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


def drive(app, text, done_when):
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": text, "message_id": 1})
            for _ in range(600):
                if done_when():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("the work never finished")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))


def test_a_group_says_one_line_before_the_first_sibling_moves(tmp_path):
    script = {
        "front": [{"tool_calls": [("delegate_group", GROUP)]},
                  {"content": "Two parts running. I'll put them together."}],
        "worker": [{"tool_calls": [("shell", {"command": "echo a"})]},
                   {"tool_calls": [("shell", {"command": "echo b"})]},
                   {"content": "A is cheaper."},
                   {"content": "B is faster."}],
    }
    app, srv = make_app(tmp_path, script)
    log = ordered(app)
    try:
        drive(app, "compare note apps, then pick one",
              lambda: sum(1 for k, *_ in log if k == "text") >= 3)
    finally:
        srv.stop()
    texts = [b for k, b, *_ in [(e[0], e[1]) for e in log] if k == "text"]
    tools = [i for i, e in enumerate(log) if e[0] == "tool"]
    first_text = next(i for i, e in enumerate(log) if e[0] == "text")
    assert tools, "no worker ever made a tool call"
    assert first_text < tools[0], log[:6]
    # one line for the group, not one per sibling
    assert len([t for t in texts if t.lower().startswith("comparing")]) == 1, texts
    # and it is our words, not his goal handed back to him
    assert "compare two note apps" not in texts[0].lower(), texts[0]


def test_every_sibling_is_recorded_as_told(tmp_path):
    """The one line covers the group: no sibling sends a second ack, and the
    row says so, so a restart does not repeat it either."""
    script = {
        "front": [{"tool_calls": [("delegate_group", GROUP)]},
                  {"content": "Both parts are running."}],
        "worker": [{"content": "A is cheaper."}, {"content": "B is faster."}],
    }
    app, srv = make_app(tmp_path, script)
    log = ordered(app)
    try:
        drive(app, "compare note apps, then pick one",
              lambda: sum(1 for k, *_ in log if k == "text") >= 3)
        ids = json.loads(app.store.kv_get("group:g1"))
    finally:
        srv.stop()
    assert len(ids) == 2
    assert all(app.store.task_acked(t) for t in ids), ids
    texts = [e[1] for e in log if e[0] == "text"]
    assert len([t for t in texts if "comparing" in t.lower()]) == 1, texts


def test_a_single_delegation_still_acks_before_its_first_step(tmp_path):
    """The path that already held, pinned in the same shape so a change to
    either one shows up here.

    THE LINE NOW WAITS (main 12-17), so the case this pins is the one where
    the wait is over first: the hold is zero here, the line goes out at once,
    and it is still ahead of the worker's first step. The other side - a task
    that answers inside the wait says one thing, the answer - is pinned in
    test_retry_ack.py::test_a_fast_task_says_one_thing_and_it_is_the_answer.
    """
    script = {
        "front": [{"tool_calls": [("delegate_task",
                                  {"title": "note app A",
                                   "brief": "price and limits"})]},
                  {"content": "Looking at that now."}],
        "worker": [{"tool_calls": [("shell", {"command": "echo a"})]},
                   {"content": "A is cheaper."}],
    }
    app, srv = make_app(tmp_path, script)
    app.cfg.ack_delay_s = 0.0
    log = ordered(app)
    try:
        drive(app, "price up note app a",
              lambda: app.store.task_acked(1)
              and any(e[0] == "tool" and e[1] != "front" for e in log))
    finally:
        srv.stop()
    # the line by the product's own record of it, never "the first text"
    ack = str(app.store.kv_get("ack_line:1") or "")
    assert ack, "no start line was recorded for the task"
    # THE LINE ITSELF, NOT THE FIRST THING SAID (gate, 12-17). This took
    # tools[0] from a log that also holds the front turn's own calls and then
    # compared it against whatever text came first - which is the front turn's
    # reply, so the assertion held whatever the ack did and would have stayed
    # green if the line had been removed from this path altogether. Both sides
    # are named now: the ack line, by its own words, and the worker's first
    # step, by its task id.
    texts = [i for i, e in enumerate(log) if e[0] == "text"]
    tools = [i for i, e in enumerate(log)
             if e[0] == "tool" and e[1] != "front"]
    acked = [i for i in texts if log[i][1] == ack]
    assert acked, log[:8]
    assert tools, log[:8]
    assert acked[0] < tools[0], log[:8]
