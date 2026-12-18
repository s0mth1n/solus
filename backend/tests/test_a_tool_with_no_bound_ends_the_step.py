"""A tool with no bound of its own ends the step; a tool with one is left alone.

Live 12-18: task 43 sat at running with the worker silent from step 12, because
the model call was bounded (worker_stall, 240s) and the tool call was not. A
row that never finishes is still nothing at the end for him.

The first version of this fix wrapped EVERY tool call in one number, and that
was a new lie replacing the old one: the shell tool already permits a ten
minute command (tools.py:3466, min(args timeout or cfg.shell_timeout, 600)),
so a nine-minute build would have been abandoned at five with "did not answer
within 300 seconds" while the command kept running underneath.

So the bound applies only where there is none: a tool that carries its own
timeout keeps it, and a tool that carries none gets the run's bound and a
sentence that says which of the two it hit.
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import agent as A  # noqa: E402
from solus import tools  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4})


def _call(name, **args):
    return {"function": {"name": name,
                         "arguments": json.dumps(args or {"query": "x"})}}


def test_the_tools_that_bound_themselves_are_named():
    """The list is the whole point: shell permits a 600s command, so wrapping
    it in a smaller number kills legitimate work."""
    assert {"shell", "execute_code", "web_fetch",
            "image_generate"} <= A._SELF_BOUNDED


def test_a_self_bounded_tool_is_not_cut_by_the_run_bound(tmp_path, monkeypatch):
    """The defect integration found: a slow legitimate shell command must not
    be abandoned by a bound that was never meant for it."""
    app, srv = _app(tmp_path)
    app.tool_stall = 0.05           # tiny on purpose

    async def _slow(*a, **k):
        await asyncio.sleep(0.3)
        return "built in 9 minutes"

    monkeypatch.setattr(tools, "run_tool", _slow)
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = run(app._worker_tool_inner(_call("shell", command="make"), ctx, 1))
    finally:
        srv.stop()
    assert out == "built in 9 minutes", out


def test_an_unbounded_tool_that_never_answers_ends_the_step(tmp_path, monkeypatch):
    """start_command probing a sandbox that never comes back is the shape."""
    app, srv = _app(tmp_path)
    app.tool_stall = 0.05

    async def _never(*a, **k):
        await asyncio.sleep(3600)

    monkeypatch.setattr(tools, "run_tool", _never)
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = run(app._worker_tool_inner(
            _call("start_command", command="sleep 300"), ctx, 1))
    finally:
        srv.stop()
    assert out.startswith("error:"), out
    assert "start_command" in out, out
    assert "no timeout of its own" in out, out
    assert "0.05" in out, out
    assert "not a verdict" in out, out


def test_the_bound_is_applied_only_where_there_is_none():
    src = Path(A.__file__).read_text(encoding="utf-8")
    assert "_bound = None if name in _SELF_BOUNDED else self.tool_stall" in src
    assert "asyncio.wait_for(_call, timeout=_bound)" in src
