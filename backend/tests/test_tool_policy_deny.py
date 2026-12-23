"""Row 57: a deny list of tool-name globs, and it can only take away.

The product has groups, per-task pins and per-server MCP enablement, and no
way to say "not this one" - a dangerous tool inside an enabled group, or one
tool of an MCP server, could only be shut off by switching off the group or
the whole server. This is the minimal version of the peer's per-tool table:
deny only. A deny list can only remove capability, so it cannot make the
product do something new on its own; an allow list could, which is why the
allow half is not here.

Deny has to win everywhere the product decides a call: the toolset gate, the
front's door, and a per-task pin. A deny a pin can step around is not a deny.
"""
import asyncio
from types import SimpleNamespace

import pytest

from stick import tools
from stick.tools import front_call_allowed, run_tool, tool_allowed


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K1", "x")


@pytest.fixture(autouse=True)
def _clear_policy():
    tools.set_deny_policy([])
    yield
    tools.set_deny_policy([])


def ctx(**kw):
    base = dict(enabled_toolsets=None, disabled_toolsets=None,
                is_worker=False, cfg=SimpleNamespace(shell_enabled=True))
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_denied_tool_is_refused_with_every_group_on():
    tools.set_deny_policy(["shell"])
    assert not tool_allowed("shell", ctx())
    assert tool_allowed("read_file", ctx())        # nothing else moved


def test_a_glob_denies_a_family_and_leaves_its_neighbour():
    tools.set_deny_policy(["browser_*"])
    assert not tool_allowed("browser_navigate", ctx())
    assert tool_allowed("web_fetch", ctx())


def test_one_mcp_server_can_be_denied_by_name():
    tools.set_deny_policy(["mcp__filesystem__*"])
    assert not tool_allowed("mcp__filesystem__read_file", ctx())
    assert tool_allowed("mcp__other__read_file", ctx())


def test_a_pin_cannot_step_around_a_deny():
    tools.set_deny_policy(["shell"])
    assert not tool_allowed("shell", ctx(enabled_toolsets={"shell"}))


def test_the_front_door_refuses_a_denied_family_name():
    """The door answers mcp__ names from the schema before run_tool sees
    them, so a deny that lives only in tool_allowed would let them through."""
    tools.set_deny_policy(["mcp__filesystem__*"])
    c = ctx()
    assert not front_call_allowed("mcp__filesystem__read_file",
                                  {"mcp__filesystem__read_file"}, c)
    assert front_call_allowed("mcp__other__read_file",
                              {"mcp__other__read_file"}, c)


def test_the_front_door_refuses_a_name_it_answers_itself():
    """delegate_task is answered by the dispatcher before any schema, so the
    door returns True for it unconditionally - a deny has to come first."""
    tools.set_deny_policy(["delegate_task"])
    assert not front_call_allowed("delegate_task", None, ctx())


def test_no_policy_denies_nothing():
    tools.set_deny_policy([])
    assert tool_allowed("shell", ctx())
    assert front_call_allowed("delegate_task", None, ctx())


def test_run_tool_says_which_pattern_refused_it(tmp_path):
    """A refusal has to teach: the pattern, so he can see what the list says
    rather than guess why a tool went quiet. "Nothing ran" is checked
    against the command and not only said: the command leaves a file."""
    tools.set_deny_policy(["shell"])
    marker = tmp_path / "ran"
    out = asyncio.run(run_tool("shell", {"command": f"touch {marker}"}, ctx()))
    assert "tools.policy" in out, out
    assert "'shell'" in out, out
    assert "Nothing ran" in out, out
    assert not marker.exists(), "the denied command ran anyway"


def test_the_config_carries_the_list_and_the_app_applies_it(tmp_path):
    """The list is read from tools.policy.deny and installed at startup, so
    a tool denied in the file is denied before the first turn."""
    from test_core import FakeTG, make_cfg
    from stick.agent import Stick
    from stick.config import Provider
    from stick.llm import LLM
    from stick.store import Store

    cfg = make_cfg(tmp_path, [Provider(name="p1", base_url="http://127.0.0.1:9",
                                       api_key_env="K1", model="m1")],
                   tools_deny=["mcp__filesystem__*"])
    assert cfg.tools_deny == ["mcp__filesystem__*"]
    Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    assert not tool_allowed("mcp__filesystem__read_file", ctx())
    assert tool_allowed("mcp__other__read_file", ctx())


def test_a_mistyped_tools_section_denies_nothing_and_does_not_stop_boot():
    """A config that puts something else under `tools:` was ignored before
    this key existed, and a typo must not be the reason the app will not
    start. One string where a list was meant is read as one entry."""
    from stick.config import _deny_globs
    assert _deny_globs(["not", "a", "mapping"]) == []
    assert _deny_globs({"policy": "deny: shell"}) == []
    assert _deny_globs(None) == []
    assert _deny_globs({"policy": {"deny": "shell"}}) == ["shell"]


def _names(tool_list):
    return {t["function"]["name"] for t in tool_list}


def test_a_denied_tool_is_not_offered_on_the_front_block():
    """A tool that will be refused must not take a slot in the offer: the
    schema and the decision cannot disagree (row 61, in the other direction)."""
    tools.set_deny_policy([])
    before = _names(tools.filter_tools(tools.FRONT_TOOLS, ctx()))
    assert "web_search" in before                 # it is offered normally
    tools.set_deny_policy(["web_search"])
    after = _names(tools.filter_tools(tools.FRONT_TOOLS, ctx()))
    assert after == before - {"web_search"}       # that name and nothing else


def test_a_denied_tool_is_not_in_a_workers_catalog():
    tools.set_deny_policy([])
    before = _names(tools.filter_tools(tools.worker_catalog(ctx(), []), ctx()))
    assert "shell" in before
    tools.set_deny_policy(["shell"])
    after = _names(tools.filter_tools(tools.worker_catalog(ctx(), []), ctx()))
    assert after == before - {"shell"}


def test_the_call_is_refused_even_when_something_constructs_it_anyway():
    """The offer filter must not become the only guard. An internal call
    never passes the front's door, and a recipe step or a replay is exactly
    that shape, so run_tool's own deny is what has to hold."""
    tools.set_deny_policy(["shell"])
    out = asyncio.run(run_tool("shell", {"command": "true"}, ctx(),
                               origin="internal"))
    assert "tools.policy" in out and "Nothing ran" in out, out
