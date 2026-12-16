"""Row 37, second commit: the permission check must be able to say no.

tools.tool_allowed answered True for delegate_task inside a worker, because
the worker's ToolContext leaves enabled_toolsets None and None means "every
group on". So the check passed for a tool with no handler, and the model got
"error: unknown tool delegate_task" - a check that cannot fail, and a
message naming the wrong cause.

A run that was handed a catalog now answers from it, and a name outside it
is refused before it can reach the model as an error string.
"""
import asyncio
import json

from solus import tools


def _ctx(offered):
    class C:
        pass
    c = C()
    c.enabled_toolsets = None
    c.disabled_toolsets = None
    c.offered = offered
    return c


def test_a_tool_outside_the_catalog_is_not_allowed():
    ctx = _ctx({"read_file", "web_search"})
    assert tools.tool_allowed("read_file", ctx) is True
    assert tools.tool_allowed("delegate_task", ctx) is False
    assert tools.tool_allowed("delegate_group", ctx) is False


def test_a_run_with_no_catalog_is_unchanged():
    """The front has no catalog of this kind and must keep delegating."""
    assert tools.tool_allowed("delegate_task", _ctx(None)) is True


def test_the_unknown_tool_message_says_what_is_true():
    ctx = _ctx({"read_file"})
    out = asyncio.run(tools.run_tool("no_such_tool", {}, ctx))
    assert "unknown tool" not in out
    assert "not a tool a worker can use" in out
    # the front keeps the old wording, which is true for it
    out2 = asyncio.run(tools.run_tool("no_such_tool", {}, _ctx(None)))
    assert "unknown tool" in out2


def test_a_worker_is_told_the_tool_is_not_its_own(tmp_path):
    """use_toolsets is a real tool with a real handler and it is not in a
    worker's catalog. Before this the permission check said yes and the
    handler was the only thing between the model and a state change."""
    from tests.test_core import make_app, run
    script = {"worker": [{"tool_calls": [("use_toolsets",
                                          {"enable": ["tasks"]})]},
                         {"content": "did it myself"}],
              "front": []}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("parent", "big job")
    run(app._worker_run(tid, "parent", "big job"))
    srv.stop()
    told = json.dumps(srv.requests[1]["messages"])
    assert "unknown tool" not in told
    # THE SENTENCE CHANGED, THE RULE DID NOT (12-17): the worker is now told
    # what actually happened - the call was handed back to the front turn -
    # which is more specific than "not a tool a worker can use" and names
    # where it went. The assertion pins the rule, not the old wording.
    assert "is a tool only the front turn can use" in told, told[:400]
    assert "handed back to it" in told
    assert "use use_toolsets" not in told, "advice a worker cannot take"
