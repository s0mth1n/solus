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
import ast
import asyncio
import os
from types import SimpleNamespace

import pytest

from solus import tools
from solus.tools import run_tool
from test_core import make_app, run

#: The names the rules must still hide on the front turn: the admin gate,
#: the worker-only list, and the fan-out tool kept off the block for its
#: bytes. The full hidden set is derived, not frozen: main moves names on and
#: off this block (history_search came back on 12-17, row 1), and a list of
#: fifteen names measured once keeps asserting a rule that has changed.
#: delegate_group is no longer one of them (12-18): it left FRONT_ADMIN and is
#: on the front schema now, because it is the fan-out form of delegate_task and
#: bytes are not authority. memory_file replaces it as the admin anchor.
ANCHORS = ["commitment", "skills_admin", "need_access", "memory_file"]


def hidden_by_the_rules(c) -> set:
    """What this turn's rules take off the list although the tool's own group
    is on: the admin gate, a read-only ask, no screen, the shell switch, the
    worker-only list. A name whose group is off is a different refusal (the
    toolset sentence), so it is not in here."""
    offered = {t["function"]["name"]
               for t in tools.filter_tools(tools.FRONT_TOOLS, c)}
    return {n for n in (t["function"]["name"] for t in tools.FRONT_TOOLS)
            if n not in offered and tools.tool_allowed(n, c)}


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
    """Every name the rules hide is refused by the door run_tool owns."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    hidden = hidden_by_the_rules(c)
    assert set(ANCHORS) <= hidden, sorted(hidden)
    for name in [n for n in sorted(hidden) if n in tools._IMPLS]:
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
    hidden = hidden_by_the_rules(ctx)
    assert set(ANCHORS) <= hidden, sorted(hidden)
    for name in offered:
        assert tools.tool_offered(name, ctx) is True, name
    for name in hidden:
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
    """The front's own dispatcher answers before run_tool, and the same
    decision runs there on the origin: a model's call for a name the turn
    was not given is refused, and our own call is not."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    app._front_ctx = c
    app._schema_names = {"use_toolsets"}      # commitment was not given
    call = {"function": {"name": "commitment", "arguments": "{}"}}

    model = run(app._front_tool_inner(call, "model"))
    assert "not one of the tools this turn was given" in str(model), model
    ours = run(app._front_tool_inner(call, "internal"))
    assert "not one of the tools this turn was given" not in str(ours), ours
    srv.stop()


def test_a_name_the_dispatcher_answers_is_not_refused(tmp_path):
    """THE DOOR REFUSED A CALL THE PRODUCT ANSWERS (row 61, 12-17).

    delegate_task and delegate_group are answered by the front's dispatcher,
    and no front schema carries them: the admin gate keeps delegate_group out,
    and a page turn or a front-only turn takes delegate_task off the list. A
    door reading the schema alone refused them, the worker never started, and
    the turn never finished
    (test_phone_regress.py::test_worker_silent_after_last_tool_is_forced_to_finish).
    """
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    for name in ("delegate_task", "delegate_group"):
        assert tools.front_call_allowed(name, {"use_toolsets"}, c) is True, name
    srv.stop()


def test_an_admin_name_that_is_also_dispatchable_is_still_refused(tmp_path,
                                                                 monkeypatch):
    """The gate is read BEFORE the dispatcher exemption (12-18).

    No shipped name is both any more - delegate_group left FRONT_ADMIN on
    12-18 for the reason in tools.py - so this pins the ordering with a name
    made admin for the length of the test. Without it, a future admin tool
    the dispatcher also answers would walk straight through the door, which
    is the fault the ordering exists for.
    """
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}]})
    try:
        c = front_ctx(app)
        monkeypatch.setattr(tools, "FRONT_ADMIN",
                            tools.FRONT_ADMIN | {"delegate_task"})
        assert tools.front_call_allowed("delegate_task", set(), c) is False
        c.enabled_toolsets = set(tools.front_default_toolsets()) | {"admin"}
        assert tools.front_call_allowed("delegate_task", set(), c) is True
    finally:
        srv.stop()


def test_a_family_name_the_turn_did_not_offer_is_refused(tmp_path):
    """THE HOLE IN THE OTHER DIRECTION (row 61, 12-17).

    The door used to sit below the phone_, mcp__ and browser_ dispatches, and
    those branches return before it is reached. So a model's call for a name
    the turn never offered ran anyway on the three paths that act on the
    world. The door is above them now and each family is refused, with the
    family's own machinery never reached.
    """
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    app._front_ctx = c
    app._schema_names = {"use_toolsets"}      # a turn that offered no family
    reached = []

    async def recorder(name, args=None, *a, **k):
        reached.append(name)
        return "ok"

    app.phone = SimpleNamespace(call=recorder)
    app.mcp = SimpleNamespace(call=recorder)
    app.browser_run = recorder
    app._browser_call = recorder
    for name in ("phone_tree", "phone_tap", "browser_open",
                 "mcp__files__echo"):
        call = {"function": {"name": name, "arguments": "{}"}}
        out = str(run(app._front_tool_inner(call, "model")))
        assert "not one of the tools this turn was given" in out, (name, out)
    assert reached == [], reached
    srv.stop()


def test_a_no_screen_turn_cannot_reach_the_phone(tmp_path):
    """SCREEN_OFF is enforced by the rules, and the front's phone_ branch
    calls the phone directly, so a screen tool hidden from a no-screen task
    could still be called through this path. It is refused now: the family is
    judged by what the turn was given, and a no-screen phone turn was not
    given these."""
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    c = front_ctx(app)
    c.no_screen = True
    app._front_ctx = c
    # a phone turn with no screen: the other phone tools, not these four
    app._schema_names = {"phone_ping", "phone_tap", "phone_screenshot"}
    reached = []

    async def recorder(name, args=None, *a, **k):
        reached.append(name)
        return "ok"

    app.phone = SimpleNamespace(call=recorder)
    for name in sorted(tools.SCREEN_OFF):
        call = {"function": {"name": name, "arguments": "{}"}}
        out = str(run(app._front_tool_inner(call, "model")))
        assert "not one of the tools this turn was given" in out, (name, out)
    assert reached == [], reached
    srv.stop()


def test_a_front_fetch_still_runs(tmp_path, monkeypatch):
    """THE PROBE GATE 3 RUNS FIRST (row 61, 12-17).

    web_fetch is not in FRONT_TOOLS - it is a worker tool in the catalogue -
    and prompts.py tells the front model to fetch the page behind any price or
    model name. A door keyed on the schema alone answered a front web_fetch
    with "not one of the tools this turn was given" where main reads the page.
    Driven end to end on a scripted front turn, with the fetch stubbed so the
    check needs no network:

        cd backend && python -m pytest \
            tests/test_the_door_matches_the_offer.py::test_a_front_fetch_still_runs -q
    """
    seen = []

    def fake_fetch(args, ctx, app):
        seen.append(args.get("url"))
        return "PAGE TEXT"

    monkeypatch.setitem(tools._IMPLS, "web_fetch", fake_fetch)
    script = {"front": [{"tool_calls": [("web_fetch",
                                         {"url": "https://example.com"})]},
                        {"content": "read it"}], "worker": []}
    app, srv = make_app(str(tmp_path), script)
    rows = []
    real = app.trace
    app.trace = lambda e, **f: (rows.append((e, f)), real(e, **f))[1]

    async def go():
        await app.handle({"text": "what does example.com say",
                          "message_id": 1})
    run(asyncio.wait_for(go(), 60))
    calls = [f for e, f in rows if e == "tool_call"]
    assert seen == ["https://example.com"], calls
    assert calls, "the turn made no tool call at all"
    assert "not one of the tools this turn was given" not in str(
        calls[0].get("result", "")), calls
    srv.stop()


def _dispatcher():
    """The front's dispatcher, from the source: the function whose branches
    decide what a model's call for a name does."""
    path = os.path.join(os.path.dirname(__file__), os.pardir, "solus",
                        "agent.py")
    with open(path, encoding="utf-8") as f:
        src = f.read()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.AsyncFunctionDef) \
                and node.name == "_front_tool_inner":
            return node
    raise AssertionError("_front_tool_inner is gone: the front's dispatcher "
                         "moved, and this check has to move with it")


def _names_the_dispatcher_answers(fn) -> set:
    """Every exact name the dispatcher answers itself: a branch on `name`
    that returns instead of falling through to run_tool. Compared by line
    number with the run_tool call, so a branch added above it counts and a
    branch below it (a post-processing hook) does not."""
    fall = [n.lineno for n in ast.walk(fn)
            if isinstance(n, ast.Call)
            and getattr(n.func, "attr", None) == "run_tool"]
    assert fall, "the dispatcher no longer falls through to run_tool"
    fall = min(fall)
    answered = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.If) or node.lineno >= fall:
            continue
        if not any(isinstance(s, ast.Return) for s in node.body):
            continue          # sets a flag, then falls through to run_tool
        test = node.test
        if not (isinstance(test, ast.Compare)
                and isinstance(test.left, ast.Name)
                and test.left.id == "name"):
            continue          # a prefix family: named by the module, not here
        for op, comp in zip(test.ops, test.comparators):
            if not isinstance(op, (ast.Eq, ast.In)):
                continue
            vals = comp.elts if isinstance(comp, (ast.Tuple, ast.List,
                                                 ast.Set)) else [comp]
            answered |= {v.value for v in vals
                         if isinstance(v, ast.Constant)
                         and isinstance(v.value, str)}
    return answered


def test_every_name_the_dispatcher_answers_is_declared():
    """THE LIST IN THE CODE IS THE COMPLETE ONE (row 61, 12-17).

    The door's catalogue needs the names the dispatcher answers and no schema
    carries. That list is a constant, so it can drift from the code it
    describes; this reads the dispatcher's own branches and fails on a name
    answered there and missing from it. The other direction too: a declared
    name the dispatcher does not answer is a claim about code that is not
    there."""
    answered = _names_the_dispatcher_answers(_dispatcher())
    offered = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    missing = answered - offered - set(tools.FRONT_DISPATCH_NAMES)
    assert not missing, (
        "the dispatcher answers these and no schema carries them, so the "
        f"door needs them in FRONT_DISPATCH_NAMES: {sorted(missing)}")
    assert set(tools.FRONT_DISPATCH_NAMES) <= answered, (
        "FRONT_DISPATCH_NAMES declares a name the dispatcher does not answer: "
        f"{sorted(set(tools.FRONT_DISPATCH_NAMES) - answered)}")



def test_every_declared_schema_has_something_behind_it():
    """A DECLARED SCHEMA WITH NO BRANCH MUST NOT LAND GREEN (12-18).

    The door test above checks the tools a config OFFERS, and the account
    tools are offered only when that account is configured: the mailbox tools
    need an imap_host, the Google ones a credential. So integration deleted the
    three mailbox _IMPLS registrations and ran this file, the schema contract
    and the prompt registry: all three stayed green, with three schemas the
    model could be offered and nothing behind them.

    CHOSEN FIX: read the DECLARED schemas, not the offered ones. The
    alternative was a fixture config carrying a mailbox and a calendar account
    so those gates are modelled - but a fixture only closes the gates it
    happens to model, and the next account family would drift out of it the
    same way. This enumerates the schema lists themselves, so a new family is
    covered the day it is declared, with no edit here.

    LIMIT, stated plainly: FRONT_TOOLS and WORKER_TOOLS are left out of this
    check. Those are dispatched by name branches in the dispatcher rather than
    through _IMPLS, and eight of their names carry no _IMPLS entry by design
    (delegate_task, delegate_group, task_status, list_tasks, note_task,
    stop_task, plan_update, verify); the test above reads those branches. What
    is left uncovered here is a front or worker schema with no branch at all -
    the door test catches that only on a turn that offers it.
    """
    import solus.tools as T

    by_name = {n: getattr(T, n) for n in dir(T)
               if n.endswith("_TOOLS") and isinstance(getattr(T, n), list)
               and getattr(T, n) and isinstance(getattr(T, n)[0], dict)
               and "function" in getattr(T, n)[0]
               and n not in ("FRONT_TOOLS", "WORKER_TOOLS")}
    assert "MAILBOX_TOOLS" in by_name and "GOOGLE_TOOLS" in by_name, (
        "the schema lists moved: this check has to move with them")

    declared = {t["function"]["name"] for schemas in by_name.values()
                for t in schemas}
    missing = sorted(n for n in declared if n not in T._IMPLS)
    assert not missing, (
        "declared with nothing behind it: " + ", ".join(missing)
        + " - the model can be offered these and nothing would run")
