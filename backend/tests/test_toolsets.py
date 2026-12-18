"""Toolsets: named tool groups, pinned per task at delegate time and
switchable mid-run, enforced both in the catalog and in run_tool."""

import asyncio
from types import SimpleNamespace

from solus import tools
from solus.store import Store
from solus.tools import (ToolContext, run_tool, filter_tools, tool_allowed,
                         validate_toolsets)


def run(c):
    return asyncio.run(c)


def mkctx(tmp_path, enabled=None, disabled=None, ceiling=None):
    c = ToolContext(SimpleNamespace(data_dir=str(tmp_path)),
                    Store(str(tmp_path)))
    c.enabled_toolsets = enabled
    c.disabled_toolsets = disabled
    c.toolset_ceiling = ceiling
    return c


def test_validate_toolsets():
    assert validate_toolsets(["web", "files"]) is None
    assert validate_toolsets(None) is None and validate_toolsets([]) is None
    err = validate_toolsets(["web", "nope"])
    assert "nope" in err and "files" in err     # names the valid groups


def test_filter_tools_narrows_the_catalog():
    c = mkctx_enabled = ToolContext(
        SimpleNamespace(data_dir="."), None)
    c.enabled_toolsets = {"files"}
    names = {t["function"]["name"]
             for t in filter_tools(tools.WORKER_TOOLS, c)}
    assert "write_file" in names
    assert "shell" not in names and "web_search" not in names
    # under a pin, dynamic browser/phone/mcp extras are grouped too and
    # stay out unless their group is enabled
    extra = [{"function": {"name": "browser_open"}}]
    assert filter_tools(extra, c) == []
    c.enabled_toolsets = {"files", "browser"}
    assert filter_tools(extra, c) == extra
    # ungrouped tools are out under a pin except the always-allowed set
    c.enabled_toolsets = {"files"}
    assert not tool_allowed("some_random_tool", c)
    assert tool_allowed("use_toolsets", c)
    assert tool_allowed("file_done", c)
    # with nothing enabled or pinned, everything passes as before
    c.enabled_toolsets = None
    assert tool_allowed("browser_open", c)
    assert tool_allowed("some_random_tool", c)


def test_disabled_group_blocks_its_tools():
    c = ToolContext(SimpleNamespace(data_dir="."), None)
    c.disabled_toolsets = {"shell"}
    assert not tool_allowed("shell", c)
    assert tool_allowed("write_file", c)
    assert tool_allowed("browser_open", c)


def test_run_tool_enforces_the_switch(tmp_path):
    c = mkctx(tmp_path, enabled={"files"})
    out = run(run_tool("shell", {"command": "echo hi"}, c))
    assert out.startswith("error") and "disabled" in out
    assert "'shell'" in out                     # names the group to enable
    out = run(run_tool("write_file", {"path": "a.txt", "content": "x"}, c))
    assert not out.startswith("error")


def test_use_toolsets_switches_and_reports_state(tmp_path):
    c = mkctx(tmp_path)
    out = run(run_tool("use_toolsets", {}, c))
    assert "all" in out
    out = run(run_tool("use_toolsets", {"enable": ["web"]}, c))
    assert "web" in out
    assert tool_allowed("web_search", c) and not tool_allowed("shell", c)
    out = run(run_tool("use_toolsets", {"disable": ["web"]}, c))
    assert "off: web" in out and not tool_allowed("web_search", c)
    out = run(run_tool("use_toolsets", {"enable": ["bogus"]}, c))
    assert out.startswith("error")


def test_delegate_pin_is_a_ceiling(tmp_path):
    c = mkctx(tmp_path, enabled={"web"}, ceiling={"web"})
    out = run(run_tool("use_toolsets", {"enable": ["web", "shell"]}, c))
    assert "ignored" in out
    assert tool_allowed("web_search", c) and not tool_allowed("shell", c)
    # narrowing inside the pin is fine
    c2 = mkctx(tmp_path, enabled={"web", "files"},
               ceiling={"web", "files"})
    out = run(run_tool("use_toolsets", {"enable": ["files"]}, c2))
    assert "ignored" not in out
    assert tool_allowed("write_file", c2) and not tool_allowed("web_fetch", c2)


def test_delegate_pin_persists_in_the_store(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    assert a._toolsets_get(5) is None
    a._toolsets_set(5, ["web", "files"])
    assert a._toolsets_get(5) == ["files", "web"]      # sorted, round-trips
    a2 = object.__new__(Solus)                          # survives "restart"
    a2.store = Store(str(tmp_path))
    assert a2._toolsets_get(5) == ["files", "web"]
    a2._toolsets_set(5, None)
    assert a2._toolsets_get(5) is None


def test_empty_enable_means_nothing_never_everything(tmp_path):
    c = mkctx(tmp_path, enabled={"web"}, ceiling={"web"})
    out = run(run_tool("use_toolsets", {"enable": []}, c))
    assert "none" in out
    assert c.enabled_toolsets == set()          # stays a set, not None
    assert not tool_allowed("web_search", c)
    out = run(run_tool("use_toolsets", {"enable": ["shell"]}, c))
    assert out.startswith("error") and "ignored" in out   # all outside the pin
    assert c.enabled_toolsets == set()
    assert not tool_allowed("shell", c) and not tool_allowed("web_search", c)
    out = run(run_tool("use_toolsets", {"enable": ["web", "shell"]}, c))
    assert "ignored" in out
    assert c.enabled_toolsets == {"web"}
    assert tool_allowed("web_fetch", c) and not tool_allowed("shell", c)
    # no pin at all: an explicit empty enable still means no groups
    c2 = mkctx(tmp_path)
    run(run_tool("use_toolsets", {"enable": []}, c2))
    assert c2.enabled_toolsets == set()
    assert not tool_allowed("web_search", c2)
    assert tool_allowed("use_toolsets", c2)     # the way back out


def test_empty_pin_round_trips_as_empty(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a._toolsets_set(5, [])
    assert a._toolsets_get(5) == []             # an empty pin, not no pin


def test_mid_run_changes_persist_and_clear(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    c = mkctx(tmp_path)
    c.task_id = 5
    run(run_tool("use_toolsets", {"enable": ["web"]}, c, app=a))
    en, dis = a._toolsets_rt_get(5)
    assert en == {"web"} and dis is None
    run(run_tool("use_toolsets", {"disable": ["web"]}, c, app=a))
    en, dis = a._toolsets_rt_get(5)
    assert dis == {"web"}
    a2 = object.__new__(Solus)                  # survives "restart"
    a2.store = Store(str(tmp_path))
    assert a2._toolsets_rt_get(5) == ({"web"}, {"web"})
    a2._toolsets_rt_clear(5)
    assert a2._toolsets_rt_get(5) == (None, None)


def test_deduped_delegate_keeps_the_existing_task_pin(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a._cancelled_msgs = set()
    a._origin_task = {}
    a.workers = {}
    a._progress = {}
    a.trace = lambda *args, **kw: None

    async def fake_worker(tid, title, brief):
        return None
    a._worker = fake_worker

    async def noop(*args):
        return None
    a._progress_nudge = noop

    async def go():
        first = await a.delegate("check the mail", "brief",
                                 toolsets=["web"])
        second = await a.delegate("check the mail", "brief",
                                  toolsets=["shell"])
        return first, second
    first, second = run(go())
    assert second == first                      # deduped to the same task
    assert a._toolsets_get(first) == ["web"]    # first pin survives
    for w in a.workers.values():
        w.cancel()


def test_worker_gate_blocks_pinned_tools_before_approval(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a.cfg = SimpleNamespace(data_dir=str(tmp_path), approval_mode="on")
    a.browser_run = lambda *args, **kw: None
    asked = []

    async def ask(tid, cmd, key):
        asked.append(cmd)
        return True
    a._ask_approval = ask
    c = mkctx(tmp_path, enabled={"web"})
    call = {"function": {"name": "browser_open", "arguments": "{}"}}
    out = run(a._worker_tool_inner(call, c, 1))
    assert "toolset" in out and "browser" in out
    assert asked == []                          # no approval card first


def test_reduced_scheduled_task_with_a_web_pin_sees_only_web_tools(tmp_path):
    c = mkctx(tmp_path, enabled={"web"}, ceiling={"web"})
    c.scheduled_reduced = True
    extras = [{"function": {"name": "browser_open"}},
              {"function": {"name": "phone_tap"}},
              {"function": {"name": "mcp__srv__read"}}]
    names = {t["function"]["name"] for t in filter_tools(
        tools.worker_catalog(c, extras), c)}
    # request_secret is in the always-allowed set with use_toolsets and the
    # rest (12-16): a pin is a restriction on what a lane can DO, and asking
    # the owner for a secret he would otherwise paste into the chat is not
    # something a pin should take away - the alternative route is the one
    # the tool exists to prevent.
    assert names - {"use_toolsets", "file_done", "device_status",
                    "request_secret"} == {
        "web_search", "web_fetch", "web_research"}


def test_worker_loop_builds_its_catalog_with_both_filters():
    import inspect
    from solus import agent
    src = inspect.getsource(agent.Solus._worker_run)
    assert "tools.filter_tools(" in src and "tools.worker_catalog(" in src


def test_failed_task_keeps_its_limits_for_retry_done_drops_them(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a.trace = lambda *args, **kw: None
    failed = a.store.task_create("failed one", "b")
    done = a.store.task_create("done one", "b")
    a.store.task_finish(failed, "failed", "x", [])
    a.store.task_finish(done, "done", "y", [])
    for tid in (failed, done, 999):
        a._toolsets_set(tid, ["web"])
        a._toolsets_rt_set(tid, {"web"}, set())
        a._reduced_set(tid, True)
    keep = a._retryable_ids()
    assert str(failed) in keep and str(done) not in keep
    a._prune_reduced()
    assert a._reduced_get(failed)
    assert not a._reduced_get(done) and not a._reduced_get(999)


def test_front_default_schema_hides_the_settings_group():
    # survey #5: the front ships with every group except settings on;
    # the three admin tools stay out of the schema (~355 tokens saved
    # per front call) until a turn enables the group.
    # THE FLAG IS SET HERE BECAUSE A REAL FRONT TURN SETS IT (12-18):
    # agent.py's front loop turns the admin gate on for every turn, and a
    # context that leaves it out is not a front turn - it is the case
    # tests/test_no_config_is_not_a_wider_turn.py pins, where the gate is
    # closed. device_status is in FRONT_ADMIN, so it is absent from a front
    # schema and present on a context that never said what the turn may do.
    fc = SimpleNamespace(enabled_toolsets=tools.front_default_toolsets(),
                         disabled_toolsets=None, front_admin_gate=True)
    names = {t["function"]["name"]
             for t in filter_tools(tools.FRONT_TOOLS, fc)}
    assert "agent_settings" not in names
    assert "messaging_admin" not in names
    assert "service_set" not in names
    # the rest of the front set is untouched, and the way back is there
    assert "use_toolsets" in names
    # device_status is ungrouped AND in FRONT_ADMIN, so the admin gate hides
    # it. This line used to read "ungrouped but always allowed" and passed
    # only because the context above left the gate unset (12-18): a context
    # with no flag is not a front turn, and since 12-18 it is the CLOSED
    # case, not the open one. use_toolsets is the ungrouped-but-allowed case
    # and is asserted just above.
    assert "device_status" not in names
    assert "remember" in names and "web_search" in names
    assert "delegate_task" in names and "set_reminder" in names
    # enabling settings brings the settings tools into the schema
    fc.enabled_toolsets = tools.front_default_toolsets() | {"settings"}
    names = {t["function"]["name"]
             for t in filter_tools(tools.FRONT_TOOLS, fc)}
    assert {"agent_settings", "messaging_admin", "service_set"} <= names
    # and enabling admin is the one switch that reopens the admin block
    fc.enabled_toolsets = tools.front_default_toolsets() | {"admin"}
    names = {t["function"]["name"]
             for t in filter_tools(tools.FRONT_TOOLS, fc)}
    assert "device_status" in names and "memory_file" in names


def test_front_settings_blocked_until_enabled(tmp_path):
    # run_tool enforcement matches the schema: a settings call with the
    # group off is refused with the use_toolsets hint
    c = mkctx(tmp_path)
    c.enabled_toolsets = tools.front_default_toolsets()
    out = run(run_tool("agent_settings", {"action": "get"}, c))
    assert "disabled" in out and "use_toolsets" in out
    out = run(run_tool("use_toolsets",
                       {"enable": sorted(tools.front_default_toolsets()
                                         | {"settings"})}, c))
    assert "error" not in out
    assert tool_allowed("agent_settings", c)
