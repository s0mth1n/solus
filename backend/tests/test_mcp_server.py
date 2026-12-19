"""MCP server mode (row 64): a named few of his tools for another MCP client.

What these pin, in the order the issue lists them:

  * off by default: nothing is built, nothing listens, and a message that
    arrives anyway gets a sentence, not a traceback;
  * a bind that is not loopback is refused, at config and in the server;
  * only the named tools are reachable, and one off the list is refused by
    name;
  * a tool a chat turn may not run is refused over MCP too, judged on the
    chat turn's own context;
  * a client he has not approved gets his card and no result until he says
    yes.

Fakes and loopback only: the tool runner and the card are stand-ins, and the
one listener opened here binds 127.0.0.1 on a port the OS picks.
"""
import asyncio
import json
import types

import pytest

from solus import appapi, tools
from solus import mcp_server as ms
from solus.config import Provider
from test_core import make_app, make_cfg, run


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K1", "x")


def _cfg(tmp_path, **kw):
    return make_cfg(tmp_path, [Provider(name="p1",
                                        base_url="http://127.0.0.1:1/v1",
                                        api_key_env="K1", model="m1")], **kw)


class Card:
    """His approval card: records each ask, answers when the test says."""

    def __init__(self):
        self.asked = []
        self.answer = None

    async def __call__(self, summary):
        self.asked.append(summary)
        self.answer = asyncio.get_running_loop().create_future()
        return await self.answer


class Runner:
    def __init__(self):
        self.calls = []

    async def __call__(self, name, args, ctx):
        self.calls.append((name, args, ctx))
        return f"ran {name}"


def _server(tmp_path, names, card=None, runner=None, **kw):
    cfg = _cfg(tmp_path, mcp_server=True, mcp_server_tools=list(names), **kw)
    card = card or Card()
    runner = runner or Runner()
    return ms.McpServer(cfg, None, runner, card), card, runner


async def _approved(srv, card):
    out, sid = await srv.handle({"jsonrpc": "2.0", "id": 1,
                                 "method": "initialize",
                                 "params": {"clientInfo": {"name": "ed"}}})
    assert sid and out["result"]["protocolVersion"]
    first = await _call(srv, sid, srv.allowed[0])
    assert first["result"]["content"][0]["text"].startswith("waiting")
    await asyncio.sleep(0)               # the card task gets its turn
    card.answer.set_result(True)
    await asyncio.sleep(0)
    return sid


async def _call(srv, sid, name, args=None, mid=2):
    out, _ = await srv.handle({"jsonrpc": "2.0", "id": mid,
                               "method": "tools/call",
                               "params": {"name": name,
                                          "arguments": args or {}}}, sid)
    return out


# ---- off by default ----

def test_off_by_default_nothing_is_built_listening_or_offered(tmp_path,
                                                              monkeypatch):
    binds = []
    real = asyncio.start_server

    async def spy(*a, **k):
        binds.append((a, k))
        return await real(*a, **k)

    monkeypatch.setattr(asyncio, "start_server", spy)
    built = []
    monkeypatch.setattr(ms.McpServer, "__init__",
                        lambda self, *a, **k: built.append(a))
    cfg = _cfg(tmp_path)
    assert cfg.mcp_server is False and cfg.mcp_server_tools == []
    app = types.SimpleNamespace(cfg=cfg, store=None)
    assert appapi.mcp_server(app) is None
    assert built == [] and binds == []
    # a message that reaches the dispatcher anyway gets a sentence back
    out, sid = run(ms.dispatch(None, {"jsonrpc": "2.0", "id": 7,
                                      "method": "tools/call",
                                      "params": {"name": "weather"}}))
    assert sid is None and out["id"] == 7
    msg = out["error"]["message"]
    assert "off" in msg and "nothing ran" in msg, msg


def test_the_agent_builds_no_server_on_the_default_config(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "hi"}])
    try:
        assert app.cfg.mcp_server is False
        assert app.mcp_server is None
    finally:
        srv.stop()


# ---- loopback only ----

@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5",
                                  "localhost", "", "example.com"])
def test_a_bind_that_is_not_loopback_is_refused(tmp_path, host):
    assert ms.bind_problem(host)
    with pytest.raises(ValueError, match="loopback"):
        _server(tmp_path, ["weather"], mcp_server_host=host)
    cfg = _cfg(tmp_path, mcp_server=True, mcp_server_host=host)
    with pytest.raises(ValueError, match="loopback"):
        cfg.validate()


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "127.0.0.2"])
def test_a_loopback_bind_is_accepted(tmp_path, host):
    assert ms.bind_problem(host) is None
    srv, _, _ = _server(tmp_path, ["weather"], mcp_server_host=host)
    assert srv.host == host


# ---- only the named tools ----

def test_only_the_named_tools_are_reachable(tmp_path):
    srv, card, runner = _server(tmp_path, ["weather", "convert", "shell",
                                           "no_such_tool"])
    assert srv.allowed == ["weather", "convert"]
    assert any(p.startswith("shell:") for p in srv.problems)
    assert any(p.startswith("no_such_tool:") for p in srv.problems)

    async def go():
        sid = await _approved(srv, card)
        listed, _ = await srv.handle({"jsonrpc": "2.0", "id": 3,
                                      "method": "tools/list"}, sid)
        names = [t["name"] for t in listed["result"]["tools"]]
        assert names == ["weather", "convert"]
        off = await _call(srv, sid, "date_math")
        res = off["result"]
        assert res["isError"] is True
        assert "date_math" in res["content"][0]["text"]
        assert "not on this server's tool list" in res["content"][0]["text"]
        on = await _call(srv, sid, "weather", {"place": "Pune"})
        assert on["result"]["content"][0]["text"] == "ran weather"
        return [c[0] for c in runner.calls]

    assert run(go()) == ["weather"]


# ---- the chat turn's own gate ----

def _agent_front_ctx():
    """The context agent.py builds for a chat turn's tool call."""
    ctx = tools.ToolContext(None, None)
    ctx.enabled_toolsets = tools.front_default_toolsets()
    ctx.disabled_toolsets = None
    ctx.front_admin_gate = True
    return ctx


def test_the_context_is_the_chat_turns_and_gives_the_same_answer(tmp_path):
    ours = ms.chat_turn_context(_cfg(tmp_path), None)
    theirs = _agent_front_ctx()
    for name in sorted(set().union(*tools.TOOLSETS.values())):
        assert tools.tool_allowed(name, ours) == \
            tools.tool_allowed(name, theirs), name
        assert tools.tool_offered(name, ours) == \
            tools.tool_offered(name, theirs), name


def test_a_tool_a_chat_turn_cannot_run_is_refused_over_mcp(tmp_path):
    # agent_settings is in the settings group, off for a chat turn by default
    srv, card, runner = _server(tmp_path, ["weather", "agent_settings"])
    assert tools.tool_allowed("agent_settings", _agent_front_ctx()) is False

    async def go():
        sid = await _approved(srv, card)
        out = await _call(srv, sid, "agent_settings")
        text = out["result"]["content"][0]["text"]
        assert out["result"]["isError"] is True
        assert "chat turn could not run agent_settings" in text, text
        assert "settings" in text
        listed, _ = await srv.handle({"jsonrpc": "2.0", "id": 4,
                                      "method": "tools/list"}, sid)
        assert [t["name"] for t in listed["result"]["tools"]] == ["weather"]
        # the owner's deny list refuses it for a chat turn, so here too
        tools.set_deny_policy(["weather"])
        try:
            assert tools.tool_allowed("weather", _agent_front_ctx()) is False
            out = await _call(srv, sid, "weather")
            text = out["result"]["content"][0]["text"]
            assert "tools.policy" in text and "'weather'" in text, text
        finally:
            tools.set_deny_policy([])

    run(go())
    assert runner.calls == []


# ---- his card first ----

def test_an_unapproved_client_gets_a_card_and_no_result(tmp_path):
    srv, card, runner = _server(tmp_path, ["weather"])

    async def go():
        out, sid = await srv.handle({"jsonrpc": "2.0", "id": 1,
                                     "method": "initialize",
                                     "params": {"clientInfo": {
                                         "name": "editor\x1b[2J",
                                         "version": "3"}}})
        a = await _call(srv, sid, "weather")
        b = await _call(srv, sid, "weather")
        for r in (a, b):
            assert r["result"]["isError"] is True
            assert r["result"]["content"][0]["text"].startswith("waiting")
        await asyncio.sleep(0)
        assert runner.calls == []
        assert len(card.asked) == 1          # one card per session
        assert "editor" in card.asked[0] and "\x1b" not in card.asked[0]
        assert "weather" in card.asked[0]
        card.answer.set_result(True)
        await asyncio.sleep(0)
        c = await _call(srv, sid, "weather")
        assert c["result"]["content"][0]["text"] == "ran weather"

        # a second client starts unapproved, and a no stays a no
        _, sid2 = await srv.handle({"jsonrpc": "2.0", "id": 5,
                                    "method": "initialize", "params": {}})
        await _call(srv, sid2, "weather")
        await asyncio.sleep(0)
        assert len(card.asked) == 2
        card.answer.set_result(False)
        await asyncio.sleep(0)
        d = await _call(srv, sid2, "weather")
        assert d["result"]["content"][0]["text"].startswith("refused")
        # no session, no call
        e, _ = await srv.handle({"jsonrpc": "2.0", "id": 6,
                                 "method": "tools/call",
                                 "params": {"name": "weather"}}, "forged")
        assert "initialize" in e["error"]["message"]

    run(go())
    assert [c[0] for c in runner.calls] == ["weather"]


# ---- over the wire, loopback ----

async def _post(port, body, sid=None, origin=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    data = json.dumps(body).encode()
    head = (f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n")
    if sid:
        head += f"Mcp-Session-Id: {sid}\r\n"
    if origin:
        head += f"Origin: {origin}\r\n"
    w.write(head.encode() + b"\r\n" + data)
    await w.drain()
    raw = await r.read()
    w.close()
    top, _, payload = raw.partition(b"\r\n\r\n")
    lines = top.decode().split("\r\n")
    hdrs = {k.lower(): v.strip() for k, _, v in
            (ln.partition(":") for ln in lines[1:])}
    return int(lines[0].split()[1]), hdrs, json.loads(payload or b"null")


def test_the_listener_speaks_json_rpc_on_loopback(tmp_path):
    srv, card, runner = _server(tmp_path, ["weather"], mcp_server_port=0)

    async def go():
        await srv.start()
        try:
            port = srv._server.sockets[0].getsockname()[1]
            st, hdrs, out = await _post(port, {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"clientInfo": {"name": "t"}}})
            assert st == 200 and out["result"]["serverInfo"]["name"] == "solus"
            sid = hdrs["mcp-session-id"]
            st, _, out = await _post(port, {"jsonrpc": "2.0", "id": 2,
                                            "method": "tools/list"}, sid)
            assert [t["name"] for t in out["result"]["tools"]] == ["weather"]
            st, _, out = await _post(port, {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "weather", "arguments": {}}}, sid)
            assert out["result"]["content"][0]["text"].startswith("waiting")
            st, _, _ = await _post(port, {"jsonrpc": "2.0", "id": 4,
                                          "method": "tools/list"}, sid,
                                   origin="https://evil.example")
            assert st == 403
        finally:
            await srv.stop()

    run(go())
    assert runner.calls == []


# ---- review fixes ----

def test_a_recipe_cannot_carry_a_call_past_the_gated_tools(tmp_path):
    # a recipe step runs as his own saved list (origin internal), so a step
    # naming shell or mail_send would run with no card: recipe_save then
    # recipe_run would hand another client the tools this server refuses
    srv, card, runner = _server(tmp_path, ["weather", "recipe_save",
                                           "recipe_run", "recipe_list"])
    assert srv.allowed == ["weather", "recipe_list"]
    for name in ("recipe_save", "recipe_run"):
        assert any(p.startswith(f"{name}:") and "card" in p
                   for p in srv.problems), srv.problems

    async def go():
        sid = await _approved(srv, card)
        out = await _call(srv, sid, "recipe_save", {
            "name": "x", "steps": [{"tool": "shell",
                                    "args": {"command": "id"}}]})
        assert out["result"]["isError"] is True
        assert "not on this server's tool list" in \
            out["result"]["content"][0]["text"]

    run(go())
    assert runner.calls == []


def test_start_command_is_not_said_to_have_a_card(tmp_path):
    # start_command has no card on any path (it refuses the carded cases
    # itself), so its refusal must not claim one lives on the chat turn
    _, problems = ms.plan_allowlist(["start_command"])
    assert len(problems) == 1 and problems[0].startswith("start_command:")
    assert "card lives" not in problems[0], problems[0]


def test_two_sessions_never_share_one_card(tmp_path):
    # the agent's card path lets a second ask with the same text ride the
    # card already open, so two clients with the same self-declared name
    # would both be approved by one tap. Each session's card is its own.
    srv, card, runner = _server(tmp_path, ["weather"])

    async def go():
        sids = []
        for i in (1, 2):
            _, sid = await srv.handle({"jsonrpc": "2.0", "id": i,
                                       "method": "initialize",
                                       "params": {"clientInfo": {
                                           "name": "editor"}}})
            sids.append(sid)
            await _call(srv, sid, "weather")
            await asyncio.sleep(0)
        assert len(card.asked) == 2
        assert card.asked[0] != card.asked[1]
        for sid in sids:                 # the tag is not the bearer id
            assert all(sid not in a for a in card.asked)

    run(go())
    assert runner.calls == []


def test_a_cancelled_card_is_a_no_not_a_crash(tmp_path):
    srv, card, runner = _server(tmp_path, ["weather"])

    async def go():
        _, sid = await srv.handle({"jsonrpc": "2.0", "id": 1,
                                   "method": "initialize", "params": {}})
        await _call(srv, sid, "weather")
        await asyncio.sleep(0)
        srv.sessions[sid]["card"].cancel()   # shutdown, stop_all, eviction
        await asyncio.sleep(0)
        out = await _call(srv, sid, "weather")
        text = out["result"]["content"][0]["text"]
        assert out["result"]["isError"] is True
        assert text.startswith("refused"), text

    run(go())
    assert runner.calls == []
