"""The front turn runs no tool that can outlast its own cap.

Rule 1 of docs/plans/workers.md, in the owner's words: "The front turn answers
and delegates, and never does a slow thing itself." The plan allows two
shapes for a slow tool - "moves to the worker, or runs on the front with a
hard cap and a hand-off".

`execute_code` cannot be run inside the front's cap honestly. Its own bound is
600s (tools.py, cited by `_SELF_BOUNDED` in agent.py) and the front's per-call
cap is `max(5, min(120, front_timeout/2))`. Wrapped in that cap it either cuts
a legitimate run - and, because the work carries on in a thread, hands the
model "its result is unknown" - or the front sits on it and stops being a
turn. So it is not run here: the model is told to start it as a job and
answer in one line.

These tests drive the real dispatcher (`_front_tool`), so removing the guard
puts the tool back on the front lane and they go red.
"""
import json

from solus import tools
from test_core import make_app, run


def _call(name, **args):
    return {"function": {"name": name, "arguments": json.dumps(args)}}


def test_a_slow_front_call_is_handed_off_and_never_run(tmp_path):
    """The live shape: the model asks the front to run code. The handler must
    not be reached, and what comes back must name the way to get the work
    done - a job - rather than a failure."""
    app, srv = make_app(tmp_path, [])
    ran = []

    async def spy(args, ctx, app_):
        ran.append(args)
        return "code ran on the front"

    real = tools._IMPLS["execute_code"]
    tools._IMPLS["execute_code"] = spy
    try:
        out = run(app._front_tool(
            _call("execute_code", language="python", code="print(1)")))
    finally:
        tools._IMPLS["execute_code"] = real
        srv.stop()
    assert ran == [], f"the front ran the code itself: {ran}"
    assert "not run here" in out, out
    assert "delegate_task" in out, out


def test_a_fast_front_call_still_runs(tmp_path):
    """The control: the guard is about slow work, not about the front lane
    refusing tools. A tool that answers inside the cap runs as it always
    did."""
    app, srv = make_app(tmp_path, [])
    try:
        out = run(app._front_tool(_call("weather", place="Pune")))
    finally:
        srv.stop()
    assert "not run here" not in out, out
    assert out.strip(), out


def test_every_slow_front_tool_is_worker_work():
    """The list is a decision, not a bag of names: each one has to be work a
    worker can do, and none may be a tool that parks on a card (those are
    exempt from the cap for a different reason, and #291 owns that list)."""
    from solus import agent as A
    assert tools.FRONT_SLOW, "an empty set would make the guard dead code"
    for name in tools.FRONT_SLOW:
        assert name in {t["function"]["name"] for t in tools.WORKER_TOOLS}, name
        assert name not in A._FRONT_PARKS, name
        assert name in tools._IMPLS, name


def test_the_handoff_names_the_job_route_and_no_machinery():
    """He reads what the front says next; the sentence to the model has to
    point at the plain route and must not invent a command, a mode or a
    keyword (VISION.md)."""
    line = tools.slow_handoff_line("execute_code")
    assert "delegate_task" in line
    assert "not run here" in line
    for word in ("/", "mode", "keyword"):
        assert word not in line.replace("delegate_task", ""), (word, line)
