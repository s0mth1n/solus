"""The only turn that may send to another person must be able to see the tool.

send_person is front-only by policy: a worker is refused with "sending to
another person is his call and his tap. Put the words in your report and he
sends them from the chat." But the front's default groups excluded people, and
filter_tools drops a group's tools from the schema entirely - so the front turn
never saw send_person, and no model asks for a group whose tools it has never
seen. "Tell Priya X" had no path in any turn: refused in the worker, invisible
in the front (main 12-16).

The measurement that settled it, taken on what a turn receives rather than on
the catalogue: the five people tools are 2782 bytes on a schema that was 7469,
so 10251 and 37% more on every front call.
"""

import asyncio

from test_core import make_app, run
from stick import tools as tools_mod


def _front_ctx():
    class C:
        is_worker = False
        enabled_toolsets = tools_mod.front_default_toolsets()
        disabled_toolsets = None
        offered = None
        toolset_ceiling = None
        read_only_task = False
        no_screen = False
        scheduled_reduced = False
        front_admin_gate = True
    return C()


def test_a_front_turn_sees_the_send_tools():
    names = {t["function"]["name"]
             for t in tools_mod.filter_tools(tools_mod.FRONT_TOOLS, _front_ctx())}
    assert "send_person" in names
    assert "person" in names


def test_a_front_turn_can_send_without_asking_for_the_group(tmp_path):
    script = {"front": [
        {"tool_calls": [("send_person", {"name": "Priya",
                                         "words": "on my way"})]},
        {"content": "Sent it to Priya."}],
        "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.0
    seen = []
    original = tools_mod._IMPLS["send_person"]

    def stub(args, ctx, app=None):
        seen.append(args)
        return "sent"

    tools_mod._IMPLS["send_person"] = stub
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        srv.stop()
    assert seen, "the send tool never ran: the front turn could not see it"


def test_a_routing_refusal_is_not_a_send_failure(tmp_path):
    """The guard must not say "the message was not sent" about a call the turn
    was never offered. A toolset that is off is routing, not a failed send, and
    a warning on it would teach him to ignore the warning."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ctx = tools_mod.ToolContext(app.cfg, app.store)
    ctx.enabled_toolsets = set(tools_mod.TOOLSETS) - {"people"}
    ctx.is_worker = False
    try:
        out = run(tools_mod.run_tool(
            "send_person", {"name": "Priya", "words": "hi"}, ctx, app))
    finally:
        srv.stop()
    assert "disabled" in out.lower() or "off" in out.lower(), out
    # no send failure recorded: this branch records them as _tool_failures and
    # the guard reads that, so an empty record is the assertion that matters
    assert not getattr(app, "_tool_failures", {}), getattr(app, "_tool_failures", None)
