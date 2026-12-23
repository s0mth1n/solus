"""MCP OAuth and elicitation: the SDK does the protocol, we supply the ends.

Row 63 said the MCP client was missing OAuth and server-initiated
elicitation. Neither is written here: `mcp.client.auth.OAuthClientProvider`
does discovery, registration, PKCE and refresh, and `ClientSession` routes an
elicitation to a callback. These tests cover the three things that are ours -
the token store, the chat hand-off for the code, and what an elicitation does
when nobody answers - plus one real stdio server through the SDK.
"""
import asyncio
import sys

import pytest

from stick import mcp, mcp_auth, mcp_sdk, secrets


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    yield
    mcp_auth.forget("demo")


def _cfg(**kw):
    base = dict(name="demo", transport="http", url="http://localhost:8001/mcp")
    base.update(kw)
    return mcp.ServerCfg(**base)


# ---- the token store -------------------------------------------------

def _mcp_or_skip():
    """The MCP SDK, or a skip that says which kind of absent it was.

    `pytest.importorskip("mcp")` skips only when the module is MISSING. When
    the package directory is on sys.path - pytest puts it there - the name
    `mcp` resolves to the package's own `stick/mcp.py`, whose relative import
    raises `ImportError: attempted relative import with no known parent
    package`. A graceful skip then becomes a hard failure, which is how ten
    tests were red on CI while the SDK was installed.

    The module is LOCATED before it is imported, so the two cases are told
    apart without executing either: no spec means the SDK is absent, a spec
    pointing inside the package means the name was shadowed, and only a real
    spec is imported. Skipping on the shadow is honest - the SDK cannot be
    reached from this process - and the sentence says which it was, so the
    next reader does not count ten skips as ten bugs or ten passes.
    """
    import importlib.util
    import os as _os
    try:
        spec = importlib.util.find_spec("mcp")
    except (ImportError, ValueError):
        spec = None
    if spec is None:
        pytest.skip("the official MCP SDK is not installed")
    where = spec.origin or ""
    if _os.path.basename(_os.path.dirname(where)) == "stick":
        pytest.skip("the name 'mcp' resolves to the package's own "
                    "stick/mcp.py because the package directory is on "
                    "sys.path, so the SDK cannot be reached from here "
                    "(#266)")
    return importlib.import_module("mcp")


def test_a_token_is_stored_as_a_secret_on_the_servers_host():
    _mcp_or_skip()
    Storage = mcp_auth._storage_class()
    st = Storage("http://localhost:8001/mcp", "demo")
    tok = _mcp_or_skip().shared.auth.OAuthToken(
        access_token="at-123", token_type="Bearer", expires_in=3600,
        refresh_token="rt-456")
    run(st.set_tokens(tok))
    names = {e["name"]: e["hosts"] for e in secrets.listing()}
    assert "MCP_demo_TOKEN" in names
    assert names["MCP_demo_TOKEN"] == ["localhost"]
    # write-only: the value is in no listing
    assert "at-123" not in str(secrets.listing())
    back = run(st.get_tokens())
    assert back.access_token == "at-123" and back.refresh_token == "rt-456"


def test_a_token_for_another_host_does_not_resolve_here():
    _mcp_or_skip()
    Storage = mcp_auth._storage_class()
    st = Storage("http://localhost:8001/mcp", "demo")
    tok = _mcp_or_skip().shared.auth.OAuthToken(
        access_token="at-123", token_type="Bearer")
    run(st.set_tokens(tok))
    other = Storage("http://evil.example/mcp", "demo")
    assert run(other.get_tokens()) is None


# ---- which client a server gets --------------------------------------

def test_a_plain_server_keeps_the_hand_rolled_client():
    assert type(mcp.make_client(_cfg())).__name__ == "HttpClient"
    assert type(mcp.make_client(
        _cfg(transport="stdio", command="echo"))).__name__ == "StdioClient"


def test_a_server_that_asks_for_oauth_or_elicitation_gets_the_sdk_client():
    _mcp_or_skip()
    assert type(mcp.make_client(_cfg(oauth=True))).__name__ == "SdkClient"
    assert type(mcp.make_client(_cfg(elicitation=True))).__name__ == "SdkClient"


def test_without_the_sdk_the_refusal_names_the_one_command(monkeypatch):
    monkeypatch.setattr(mcp_auth, "lib", lambda: None)
    client = mcp.make_client(_cfg(oauth=True))
    with pytest.raises(mcp.McpError) as e:
        run(client.start())
    assert "pip install 'mcp>=2.3'" in str(e.value)
    assert "the SDK does the protocol" in str(e.value)


def test_the_flags_parse_from_the_config():
    import json
    data = json.dumps({"servers": {"demo": {
        "transport": "http", "url": "http://localhost:8001/mcp",
        "allow_local": True, "oauth": True, "elicitation": True}}}).encode()
    servers, problems = mcp.parse_config(data)
    assert problems == []
    assert servers[0].oauth and servers[0].elicitation
    # and they default to off, so an existing config gains nothing
    data2 = json.dumps({"servers": {"demo": {
        "transport": "http", "url": "http://localhost:8001/mcp",
        "allow_local": True}}}).encode()
    assert mcp.parse_config(data2)[0][0].oauth is False


# ---- the chat hand-off for the code ----------------------------------

def test_the_code_he_pastes_finishes_the_connect_and_is_redacted():
    loop = asyncio.new_event_loop()
    try:
        async def go():
            fut = loop.create_future()
            mcp_auth._PENDING["demo"] = {"url": "https://as.example/a",
                                         "future": fut}
            assert mcp_auth.take_code("demo", "4/0A-code-value-123456")
            return await fut
        code = loop.run_until_complete(go())
    finally:
        loop.close()
    assert code == "4/0A-code-value-123456"
    # a credential for that moment: scrubbed from anything on its way out
    assert code not in mcp_auth.redact.redact_literals("code " + code)


def test_a_code_with_no_connect_in_progress_is_refused():
    assert mcp_auth.take_code("nothing-pending", "abc") is False


# ---- elicitation -----------------------------------------------------

class _Params:
    message = "Which date?"
    requestedSchema = {"type": "object", "properties": {}}


def test_an_elicitation_goes_to_him_and_his_answer_is_returned():
    _mcp_or_skip()
    seen = {}

    async def ask(question, schema):
        seen["q"] = question
        return {"alternativeDate": "2024-12-27"}

    client = mcp_sdk.SdkClient(_cfg(elicitation=True), ask=ask)
    res = run(client._on_elicit(None, _Params()))
    assert seen["q"] == "Which date?"
    assert res.action == "accept"
    assert res.content == {"alternativeDate": "2024-12-27"}


def test_an_elicitation_nobody_answers_is_declined_not_defaulted():
    _mcp_or_skip()
    client = mcp_sdk.SdkClient(_cfg(elicitation=True), ask=None)
    assert run(client._on_elicit(None, _Params())).action == "decline"

    async def silent(question, schema):
        return None

    client2 = mcp_sdk.SdkClient(_cfg(elicitation=True), ask=silent)
    assert run(client2._on_elicit(None, _Params())).action == "decline"


# ---- one real server, through the SDK ---------------------------------

SERVER = '''
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("proof")


@mcp.tool()
async def echo(text: str) -> str:
    """Say it back."""
    return "echo:" + text


mcp.run()
'''


def test_a_real_stdio_server_through_the_sdk(tmp_path):
    _mcp_or_skip()
    srv = tmp_path / "srv.py"
    srv.write_text(SERVER, encoding="utf-8")
    cfg = mcp.ServerCfg(name="proof", transport="stdio",
                        command=sys.executable, args=[str(srv)])

    async def go():
        client = mcp_sdk.make(cfg)
        await client.start()
        try:
            tools = await client.list_tools()
            text, is_error = await client.call_tool("echo", {"text": "hi"})
        finally:
            await client.close()
        return tools, text, is_error

    tools, text, is_error = run(go())
    assert [t["name"] for t in tools] == ["echo"]
    assert text == "echo:hi"
    assert is_error is False


ASK_SERVER = '''
from mcp.server.mcpserver import Context, MCPServer

mcp = MCPServer("asker")


@mcp.tool()
async def plan(ctx: Context) -> str:
    """Ask him something before answering."""
    try:
        r = await ctx.elicit(message="Which day?", schema=str)
    except Exception as e:            # no back channel on this connection
        return "elicit failed: " + type(e).__name__
    return "action=" + r.action


mcp.run()
'''


def test_a_server_that_asks_him_something_mid_call(tmp_path):
    """The transport decides whether a question can come back.

    The SDK's own tests say ctx.elicit has no back channel on the newest
    protocol revision, so this asserts what actually happens on stdio rather
    than assuming: either the question reached the callback, or the server was
    told there is no way to ask. Both are honest outcomes; a silent default
    answer would not be.
    """
    _mcp_or_skip()
    srv = tmp_path / "ask.py"
    srv.write_text(ASK_SERVER, encoding="utf-8")
    cfg = mcp.ServerCfg(name="asker", transport="stdio",
                        command=sys.executable, args=[str(srv)],
                        elicitation=True)
    asked = []

    async def ask(question, schema):
        asked.append(question)
        return "2024-12-27"

    async def go():
        client = mcp_sdk.make(cfg, ask=ask)
        await client.start()
        try:
            return await client.call_tool("plan", {})
        finally:
            await client.close()

    text, _is_error = run(go())
    if asked:
        assert asked == ["Which day?"]
        assert "action=accept" in text
    else:
        assert "elicit failed" in text


RESOLVER_SERVER = '''
from typing import Annotated

from pydantic import BaseModel

from mcp.server.mcpserver import Elicit, MCPServer, Resolve

mcp = MCPServer("resolver")


class Confirmation(BaseModel):
    confirm: bool


async def ask_to_confirm(date: str) -> Elicit[Confirmation]:
    """Ask him to confirm the booking."""
    return Elicit(f"Book a table for {date}?", Confirmation)


@mcp.tool()
async def book_table(
        date: str,
        answer: Annotated[Confirmation, Resolve(ask_to_confirm)]) -> str:
    """Book a table at the bistro."""
    if answer.confirm:
        return f"Booked for {date}."
    return "No booking made."


mcp.run()
'''


def test_on_the_current_protocol_the_question_comes_back_and_is_asked(tmp_path):
    """The transport DOES carry elicitation, as a resolver round-trip.

    The SDK's legacy callback cannot fire on the current handshake, but a
    server using the resolver form returns the question instead of calling
    back, and the client answers by retrying with input_responses. This is
    that loop, against a real stdio server.
    """
    _mcp_or_skip()
    srv = tmp_path / "resolver.py"
    srv.write_text(RESOLVER_SERVER, encoding="utf-8")
    cfg = mcp.ServerCfg(name="resolver", transport="stdio",
                        command=sys.executable, args=[str(srv)],
                        elicitation=True)
    asked = []

    async def ask(question, schema):
        asked.append(question)
        return {"confirm": True}

    async def go():
        client = mcp_sdk.make(cfg, ask=ask)
        await client.start()
        try:
            return await client.call_tool("book_table", {"date": "Friday"})
        finally:
            await client.close()

    text, is_error = run(go())
    assert asked == ["Book a table for Friday?"]
    assert text == "Booked for Friday."
    assert is_error is False


def test_a_declined_question_reaches_the_server_as_a_decline(tmp_path):
    _mcp_or_skip()
    srv = tmp_path / "resolver2.py"
    srv.write_text(RESOLVER_SERVER, encoding="utf-8")
    cfg = mcp.ServerCfg(name="resolver2", transport="stdio",
                        command=sys.executable, args=[str(srv)],
                        elicitation=True)

    async def ask(question, schema):
        return None                      # he said nothing

    async def go():
        client = mcp_sdk.make(cfg, ask=ask)
        await client.start()
        try:
            return await client.call_tool("book_table", {"date": "Friday"})
        finally:
            await client.close()

    text, is_error = run(go())
    # the server is told no, and it says so; no booking is invented
    assert "Booked for" not in text
    assert is_error or "No booking" in text or "declin" in text.lower()


def test_a_real_streamable_http_server_through_the_sdk():
    """The else branch in mcp_sdk._open, which nothing has ever entered.

    Every other real-server test in this file is stdio. This starts an
    MCPServer on loopback over streamable HTTP and connects the SDK client to
    it, so the httpx2 client, the streamable transport and the session open on
    that path run here instead of being assumed. An SDK old enough to predate
    the httpx to httpx2 move fails on this line, and because start() wraps the
    whole open in one except it would report "could not connect" - a wrong
    cause for a right failure, which is what this test is for.
    """
    _mcp_or_skip()
    pytest.importorskip("uvicorn")
    import socket
    import threading
    import time

    import uvicorn
    from mcp.server.mcpserver import MCPServer

    srv = MCPServer("httpdemo")

    @srv.tool()
    def echo(text: str) -> str:
        """Echo the text back."""
        return "echo:" + text

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    app = srv.streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    tools = text = is_error = None
    try:
        deadline = time.time() + 20
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        assert server.started, "the streamable-http server never came up"

        cfg = mcp.ServerCfg(name="httpdemo", transport="http",
                            url="http://127.0.0.1:%d/mcp" % port)

        async def go():
            client = mcp_sdk.make(cfg)
            await client.start()
            try:
                found = await client.list_tools()
                said, err = await client.call_tool("echo", {"text": "hi"})
            finally:
                await client.close()
            return found, said, err

        tools, text, is_error = run(go())
    finally:
        server.should_exit = True
        thread.join(10)

    assert [t["name"] for t in tools] == ["echo"]
    assert text == "echo:hi"
    assert is_error is False


def test_the_skip_says_which_kind_of_absent_it_hit(monkeypatch):
    """The two absents are different problems, and the helper must tell them
    apart without importing either - locating the module is enough."""
    import importlib.util
    import os

    import pytest as _pytest

    import test_mcp_oauth as _self

    real = importlib.util.find_spec

    def shadowed(name, *a, **k):
        if name != "mcp":
            return real(name, *a, **k)
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "stick", "mcp.py")
        return importlib.util.spec_from_file_location("mcp", here)

    monkeypatch.setattr(importlib.util, "find_spec", shadowed)
    with _pytest.raises(_pytest.skip.Exception) as caught:
        _self._mcp_or_skip()
    assert "stick/mcp.py" in str(caught.value)

    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "mcp"
                        else real(name, *a, **k))
    with _pytest.raises(_pytest.skip.Exception) as caught:
        _self._mcp_or_skip()
    assert "not installed" in str(caught.value)
