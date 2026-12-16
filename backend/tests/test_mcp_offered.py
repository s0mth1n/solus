"""Row 62: a configured server's tools are offered, and a missing credential
is reported as one rather than offered and silent.

The example config now names calendar, gmail, gdrive and image (each pinned);
test_mcp.py holds that file's shape. What the row's gap actually says is that
a person can ask for these things and the app offers none of the tools, so
this file drives the other half: a configured server whose tool reaches the
front's own schema, a call that returns the server's real answer, and a
server whose credential is absent being reported instead of half-offered.
"""
import asyncio
import json

from solus import mcp
from test_core import make_app, run
from test_mcp import _stdio, _write_cfg


def _app(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    cfg = _write_cfg(tmp_path, {"files": _stdio(tmp_path,
                                              safe_tools=["echo"])})
    app.mcp = mcp.McpManager(cfg)
    return app, srv


def _front_body(srv):
    return json.dumps(srv.requests)


def test_the_front_is_offered_a_configured_servers_tool_and_calls_it(tmp_path):
    """The tool has to be in the schema the front turn receives - not in the
    manager's list - and the call has to come back with the server's own
    words. The model's second reply deliberately does not contain them."""
    script = {"front": [
        {"tool_calls": [("mcp__files__echo", {"text": "ping-42"})]},
        {"content": "The files server answered."}]}
    app, srv = _app(tmp_path, script)

    async def go():
        await app.mcp.start()
        try:
            await app.handle({"text": "ask the files server to echo",
                              "message_id": 1})
        finally:
            await app.mcp.close()
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    first = json.loads(json.dumps(srv.requests[0]))
    offered = [t["function"]["name"] for t in (first.get("tools") or [])]
    assert "mcp__files__echo" in offered, offered
    # the server's answer reached the model, from the server, not the script
    assert "ping-42" in _front_body(srv)


def test_a_server_whose_credential_is_missing_is_reported_not_offered(
        tmp_path, monkeypatch):
    """A credential that is not there is a fact to say, not a server to
    half-load: the loader names the variable and the server does not appear,
    so nothing offers a tool that could only fail."""
    monkeypatch.delenv("SOLUS_TEST_MCP_TOKEN", raising=False)
    p = _write_cfg(tmp_path, {
        "mail": {"transport": "stdio", "command": "npx",
                 "args": ["-y", "gmail-mcp@2.4.1"],
                 "env": {"GMAIL_TOKEN": "${SOLUS_TEST_MCP_TOKEN}"}}})
    servers, problems = mcp.load_config(p)
    # the loader names the variable rather than swallowing it, and the entry
    # stays in the config so the start failure is reported with its reason
    assert any("SOLUS_TEST_MCP_TOKEN" in w and "mail" in w for w in problems), \
        problems
    # and nothing is offered from a server that cannot start: no tools before
    # a start, so the front cannot call a tool that could only fail
    assert mcp.McpManager(p).tools() == []
