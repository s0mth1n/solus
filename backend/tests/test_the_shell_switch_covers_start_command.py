"""With the shell switched off, the front is not offered a job launcher.

live 12-18: a box whose model answered "Run this in the background: sleep 300"
with no tool call at all. Reading the offer predicate for that turn found
start_command outside the shell_off pair: cfg.shell_enabled=False removed
"shell" and "execute_code" from the schema and left the tool that starts a
command in it. A job is a command with a delay, so the switch did not mean
what it says.

The switch exists so nothing on the box runs commands. These tests hold the
schema to that, and hold the door to the schema.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solus import tools  # noqa: E402


def _ctx(shell_enabled: bool):
    from types import SimpleNamespace
    return SimpleNamespace(cfg=SimpleNamespace(shell_enabled=shell_enabled),
                           is_worker=False, enabled_toolsets=None,
                           disabled_toolsets=None, offered=None,
                           front_admin_gate=False, read_only_task=False,
                           no_screen=False)


def test_with_the_shell_off_the_schema_offers_no_way_to_run_a_command():
    ctx = _ctx(False)
    offered = {t["function"]["name"]
               for t in tools.filter_tools(tools.FRONT_TOOLS, ctx)}
    for name in ("shell", "execute_code", "start_command"):
        assert name not in offered, (name, sorted(offered))


def test_and_the_door_refuses_what_the_schema_hides():
    ctx = _ctx(False)
    for name in ("shell", "execute_code", "start_command"):
        assert tools.tool_offered(name, ctx) is False, name


def test_the_door_refuses_the_launcher_with_the_shell_off_and_allows_it_on():
    """The offer never carried it either way: FRONT_TOOLS has no shell tool in
    it at all (52 names, none of them shell, execute_code or start_command),
    and the shell group arrives when a turn enables it. So the switch's effect
    here is on the DOOR - the predicate a named call is judged by - and that is
    what this pins."""
    off, on = _ctx(False), _ctx(True)
    assert tools.tool_offered("start_command", off) is False
    assert tools.tool_offered("start_command", on) is True
    names = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    assert not ({"shell", "execute_code", "start_command"} & names), sorted(names)
