"""Row 61: the door agrees with the offer - hidden means hidden.

The schema a turn is given was cut by a second set of rules that the door
never read: the admin gate, a read-only ask, a task with no screen, the shell
switch, the worker-only list. So fifteen tools were kept out of the front's
list and still ran if the model named one, which made the row's own sentence
("admin tools hidden by default") true of a byte budget and false of the
product. The fix is one predicate both sides read, and a door that refuses
what the turn was not given.

Both directions are asserted: every hidden name is refused, and a tool that
was offered still runs, so the gate cannot be satisfied by refusing
everything.
"""
from types import SimpleNamespace

import pytest

from solus import tools
from solus.tools import run_tool
from test_core import make_app, run

#: The fifteen measured on main 12-17: hidden from the front's schema,
#: still runnable through run_tool.
HIDDEN = ["commitment", "constraint", "delegate_group", "device_status",
          "history_search", "list_schedules", "memory_age", "memory_export",
          "memory_file", "memory_refresh", "memory_timeline", "memory_update",
          "need_access", "recall_why", "skills_admin"]


def front_ctx(app):
    """A front turn as agent.py builds it: the default groups, the admin
    gate on, no catalog pin."""
    c = SimpleNamespace(
        data_path=lambda p, _d=app.cfg.data_dir: __import__("os").path.join(_d, p),
        files=[], task_id=1, store=app.store, cfg=app.cfg,
        trace=lambda *a, **k: None, bump=lambda *a, **k: None,
        is_worker=False, enabled_toolsets=tools.front_default_toolsets(),
        disabled_toolsets=None, offered=None, front_admin_gate=True,
        read_only_task=False, no_screen=False)
    return c


def test_the_hidden_tools_run_tool_owns_are_refused(tmp_path):
    """delegate_group is the fifteenth and it is not run_tool's: the front's
    own dispatcher answers it before run_tool is reached, so it needs the
    same predicate on that door - named here rather than left silent."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    for name in [n for n in HIDDEN if n in tools._IMPLS]:
        out = run(run_tool(name, {}, c, app))
        assert out.startswith("error: %s is not one of the tools this turn "
                              "was given" % name), (name, out)
        assert "nothing ran" in out, (name, out)
    srv.stop()


def test_a_tool_that_was_offered_still_runs(tmp_path):
    """The inverse: the gate cannot be satisfied by refusing everything."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    offered = [t["function"]["name"]
               for t in tools.filter_tools(tools.FRONT_TOOLS, c)]
    assert offered
    # a tool with a required argument cannot run on an empty call, so its own
    # gate answering proves the door opened for it
    with_args = [n for n in offered if tools._REQUIRED.get(n)]
    assert with_args
    for name in with_args:
        out = run(run_tool(name, {}, c, app))
        assert "not one of the tools this turn was given" not in out, (name, out)
    srv.stop()


def test_the_sentence_names_the_way_forward_and_it_works(tmp_path):
    """An admin tool is one use_toolsets call away, and the sentence says so.
    If that promise were false the refusal would be a dead end."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    out = run(run_tool("commitment", {}, c, app))
    assert "use_toolsets (enable admin)" in out, out
    # enable REPLACES the set, so the groups it already had go back with it
    run(run_tool("use_toolsets",
                 {"enable": sorted(tools.front_default_toolsets() | {"admin"})},
                 c, app))
    offered = {t["function"]["name"]
               for t in tools.filter_tools(tools.FRONT_TOOLS, c)}
    assert "commitment" in offered, sorted(offered)
    assert tools.tool_offered("commitment", c) is True
    srv.stop()


def test_a_read_only_ask_cannot_run_a_file_tool_it_was_not_given(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    c.read_only_task = True
    assert tools.tool_offered("file_done", c) is False
    out = run(run_tool("file_done", {"path": "out/a.md"}, c, app))
    assert out.startswith("error:"), out
    srv.stop()


def test_the_offer_and_the_door_are_one_predicate():
    """Nothing can be offered that the door refuses, and nothing hidden can
    run: the two sides read the same function."""
    ctx = SimpleNamespace(cfg=SimpleNamespace(shell_enabled=True),
                          is_worker=False, enabled_toolsets=None,
                          disabled_toolsets=None, offered=None,
                          front_admin_gate=True, read_only_task=False,
                          no_screen=False)
    offered = {t["function"]["name"]
               for t in tools.filter_tools(tools.FRONT_TOOLS, ctx)}
    for name in offered:
        assert tools.tool_offered(name, ctx) is True, name
    for name in HIDDEN:
        assert name not in offered
        assert tools.tool_offered(name, ctx) is False, name


def test_an_internal_call_is_allowed_where_a_model_call_is_refused(tmp_path):
    """The origin is explicit, so the app's own calls are not judged by what
    the model was given: the reminder path, a replay and a recipe step are
    ours, and refusing them would break work he asked for."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    model = run(run_tool("commitment", {}, c, app))
    assert "not one of the tools this turn was given" in model, model
    ours = run(run_tool("commitment", {}, c, app, origin="internal"))
    assert "not one of the tools this turn was given" not in ours, ours
    srv.stop()


def test_the_front_door_judges_the_model_and_not_our_own_code(tmp_path):
    """delegate_group is answered by the front's own dispatcher, before
    run_tool: the same predicate runs there, on the origin, so a model's call
    for a name the turn never offered is refused and our own call is not."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    app._front_ctx = c
    app._schema_names = {"use_toolsets"}      # delegate_group was not given
    call = {"function": {"name": "delegate_group", "arguments": "{}"}}

    model = run(app._front_tool_inner(call, "model"))
    assert "not one of the tools this turn was given" in str(model), model
    ours = run(app._front_tool_inner(call, "internal"))
    assert "not one of the tools this turn was given" not in str(ours), ours
    srv.stop()
