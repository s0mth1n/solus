"""MCP client: config, stdio and HTTP transports, discovery, filters,
timeouts, approval gate, no secrets in logs or listings, /v1/mcp."""

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import re

import pytest

from stick import mcp, tools
from test_appapi import make, req
from test_core import make_app, run

SERVER = r'''
import json, sys, time, os
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    meth, p = m["method"], m.get("params", {})
    if meth == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
               "serverInfo": {"name": "fake"}}
    elif meth == "tools/list":
        res = {"tools": [
            {"name": "echo", "description": "Echo text back",
             "inputSchema": {"type": "object",
                             "properties": {"text": {"type": "string"}}}},
            {"name": "slow", "description": "Sleeps"},
            {"name": "boom", "description": "Fails"},
            {"name": "die", "description": "Exits"},
            {"name": "envdump", "description": "Show one env var"}]}
    elif meth == "tools/call":
        n, a = p["name"], p.get("arguments", {})
        if n == "echo":
            res = {"content": [{"type": "text", "text": "echo:" + a.get("text", "")}]}
        elif n == "slow":
            time.sleep(30)
            res = {"content": []}
        elif n == "boom":
            res = {"isError": True, "content": [{"type": "text", "text": "it broke"}]}
        elif n == "envdump":
            res = {"content": [{"type": "text", "text":
                   "TOKEN=" + os.environ.get("TOKEN", "") + " LEAK=" + os.environ.get("AGENT_SECRET_KEY", "none")}]}
        else:
            sys.exit(0)
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}) + "\n")
    sys.stdout.flush()
'''


def _write_cfg(tmp_path, servers):
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps({"servers": servers}))
    return str(p)


def _stdio(tmp_path, **extra):
    srv = tmp_path / "fake_mcp.py"
    srv.write_text(SERVER)
    d = {"transport": "stdio", "command": sys.executable,
         "args": [str(srv)], "timeout": 5}
    d.update(extra)
    return d


# ---- config ---------------------------------------------------------------

def test_config_missing_and_bad_entries(tmp_path):
    assert mcp.load_config(str(tmp_path / "nope.json")) == ([], [])
    p = _write_cfg(tmp_path, {
        "ok": {"transport": "stdio", "command": sys.executable},
        "Bad Name": {"command": "x"},
        "nocmd": {"transport": "stdio"},
        "badurl": {"transport": "http", "url": "ftp://h"},
        "weird": {"transport": "carrier-pigeon", "command": "x"}})
    servers, problems = mcp.load_config(p)
    assert [s.name for s in servers] == ["ok"]
    assert len(problems) == 4
    (tmp_path / "bad.json").write_text("{nope")
    s2, pr = mcp.load_config(str(tmp_path / "bad.json"))
    assert s2 == [] and pr


def test_safe_url_strips_credentials():
    u = mcp.safe_url("https://user:pw@host.example:8443/mcp?token=SEKRET#frag")
    assert u == "https://host.example:8443/mcp"
    assert "SEKRET" not in u and "pw" not in u


# ---- stdio ----------------------------------------------------------------

def _manager(tmp_path, **extra):
    m = mcp.McpManager(_write_cfg(tmp_path, {"files": _stdio(tmp_path, **extra)}))
    run(m.start())
    return m


def test_stdio_discovery_and_call(tmp_path):
    async def go():
        m = _manager_async(tmp_path)
        await m.start()
        names = [t["function"]["name"] for t in m.tools()]
        assert "mcp__files__echo" in names and len(names) == 5
        echo = [t for t in m.tools() if t["function"]["name"] == "mcp__files__echo"][0]
        assert echo["function"]["parameters"]["properties"]["text"]
        assert echo["function"]["description"].startswith("[mcp:files]")
        slow = [t for t in m.tools() if t["function"]["name"] == "mcp__files__slow"][0]
        assert slow["function"]["parameters"]["type"] == "object"
        out = await m.call("mcp__files__echo", {"text": "hi"})
        assert re.match(r'<untrusted\b[^>]*source="mcp:files"', out) and "echo:hi" in out
        b = await m.call("mcp__files__boom", {})
        assert b.startswith("error:") and "it broke" in b and "<untrusted" in b
        assert (await m.call("mcp__nope__x", {})).startswith("error")
        st = m.status()["servers"][0]
        assert st["state"] == "ready" and st["transport"] == "stdio"
        await m.close()
    run(go())


def _manager_async(tmp_path, **extra):
    return mcp.McpManager(_write_cfg(tmp_path, {"files": _stdio(tmp_path, **extra)}))


def test_allow_deny_filters(tmp_path):
    async def go():
        m = _manager_async(tmp_path, allow=["echo", "boom"], deny=["boom"])
        await m.start()
        assert [t["function"]["name"] for t in m.tools()] == ["mcp__files__echo"]
        await m.close()
    run(go())


def test_timeout_then_recovers(tmp_path):
    async def go():
        m = _manager_async(tmp_path, timeout=2)
        await m.start()
        out = await m.call("mcp__files__slow", {})
        assert out.startswith("error: mcp") and "timed out" in out
        again = await m.call("mcp__files__echo", {"text": "back"})
        assert "echo:back" in again               # server restarted
        await m.close()
    run(go())


def test_server_crash_is_an_error_not_a_hang(tmp_path):
    async def go():
        m = _manager_async(tmp_path)
        await m.start()
        out = await m.call("mcp__files__die", {})
        assert out.startswith("error: mcp")
        assert "echo:ok" in await m.call("mcp__files__echo", {"text": "ok"})
        await m.close()
    run(go())


def test_bad_server_does_not_stop_the_good_one(tmp_path):
    cfg = _write_cfg(tmp_path, {
        "good": _stdio(tmp_path),
        # reaches the spawn and dies there: the isolation case
        "dies": {"transport": "stdio", "command": sys.executable,
                 "args": ["-c", "raise SystemExit(1)"]},
        # refused before the spawn now, with the reason
        "bad": {"transport": "stdio", "command": "/no/such/binary-xyz"},
        "off": dict(_stdio(tmp_path), enabled=False)})

    async def go():
        m = mcp.McpManager(cfg)
        await m.start()
        states = {s["name"]: s["state"] for s in m.status()["servers"]}
        # A SERVER IN ERROR BESIDE A WORKING ONE IS THE POINT OF THIS TEST
        # (it is what the name says), and a server that dies at the spawn is
        # what puts one there. The refused command is asserted beside it,
        # because it no longer reaches the spawn to fail.
        assert states == {"good": "ready", "dies": "error",
                          "off": "disabled"}, states
        assert any(n.startswith("mcp__good__") for n in m.map), m.map
        assert not any(n.startswith("mcp__dies__") for n in m.map)
        assert not any(n.startswith("mcp__off__") for n in m.map)
        problems = m.status()["problems"]
        assert any("bad" in p and "/no/such/binary-xyz" in p
                   for p in problems), problems
        assert any(n.startswith("mcp__good__") for n in m.map)
        assert not any(n.startswith("mcp__off__") for n in m.map)
        await m.close()
    run(go())


def test_child_does_not_inherit_agent_environment(tmp_path, monkeypatch):
    """The child gets its configured variables, and nothing of the agent's own.

    THE PROBE VALUE IS PLAIN ON PURPOSE (12-18). This test used to read
    expansion through `MY_TOKEN=tok-from-env-777` and assert that exact string
    in the tool's output. The product redacts by VALUE, not by key: a
    secret-shaped token in the child's environment is masked before the output
    leaves, so the assertion was reading `TOKEN=[redacted]` and reporting a
    failure about a string it could never have seen. Measured: swapping the
    probe to a plain value makes the same test pass with no other change.

    So the secret-shaped variable stays, because the LEAK half needs one, and
    expansion is read through a value nothing would want to redact.
    """
    monkeypatch.setenv("AGENT_SECRET_KEY", "sk-agentsecretvalue000000")
    monkeypatch.setenv("MY_TOKEN", "teal-9931")

    async def go():
        m = _manager_async(tmp_path, env={"TOKEN": "${MY_TOKEN}"})
        await m.start()
        out = await m.call("mcp__files__envdump", {})
        assert "teal-9931" in out            # configured, expanded
        assert "agentsecretvalue" not in out and "LEAK=none" in out
        await m.close()
    run(go())


def test_secrets_never_in_status_or_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_TOKEN", "SEKRET-TOKEN-123")
    cfg = _write_cfg(tmp_path, {
        "web": {"transport": "http", "timeout": 2,
                "url": "http://127.0.0.1:1/mcp?key=SEKRET-TOKEN-123",
                "headers": {"Authorization": "Bearer ${WEB_TOKEN}"}},
        "files": _stdio(tmp_path, env={"TOKEN": "SEKRET-TOKEN-123"})})

    async def go():
        m = mcp.McpManager(cfg)
        await m.start()
        dump = json.dumps(m.status())
        assert "SEKRET" not in dump
        assert m.status()["servers"][0]["state"] == "error"
        await m.close()
    run(go())


# ---- http -----------------------------------------------------------------

class _H(BaseHTTPRequestHandler):
    seen = []
    sse = False

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(n))
        _H.seen.append((self.headers.get("Authorization"), body["method"]))
        if self.headers.get("Authorization") != "Bearer good-token":
            self.send_response(401)
            self.end_headers()
            return
        if "id" not in body:
            self.send_response(202)
            self.end_headers()
            return
        m = body["method"]
        res = {}
        if m == "tools/list":
            res = {"tools": [{"name": "search", "description": "Search",
                              "inputSchema": {"type": "object",
                                              "properties": {"q": {"type": "string"}}}}]}
        elif m == "tools/call":
            res = {"content": [{"type": "text",
                                "text": "found " + body["params"]["arguments"].get("q", "")}]}
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": res})
        self.send_response(200)
        if _H.sse:
            self.send_header("Content-Type", "text/event-stream")
            data = f"event: message\ndata: {payload}\n\n".encode()
        else:
            self.send_header("Content-Type", "application/json")
            data = payload.encode()
        self.send_header("Mcp-Session-Id", "sess1")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def http_srv():
    _H.seen.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/mcp"
    srv.shutdown()


@pytest.mark.parametrize("sse", [False, True])
def test_http_discovery_and_call(tmp_path, monkeypatch, http_srv, sse):
    # through monkeypatch, so a failure inside the turn cannot leave the stub
    # server answering SSE for every file that runs after this one (12-17)
    monkeypatch.setattr(_H, "sse", sse)
    monkeypatch.setenv("WEB_TOKEN", "good-token")
    cfg = _write_cfg(tmp_path, {"web": {
        "transport": "http", "url": http_srv, "allow_local": True,
        "headers": {"Authorization": "Bearer ${WEB_TOKEN}"}}})

    async def go():
        m = mcp.McpManager(cfg)
        await m.start()
        assert list(m.map) == ["mcp__web__search"]
        out = await m.call("mcp__web__search", {"q": "cats"})
        assert "found cats" in out and re.match(r'<untrusted\b[^>]*source="mcp:web"', out)
        assert ("Bearer good-token", "tools/call") in _H.seen
        await m.close()
    run(go())


def test_http_bad_token_is_an_error_without_the_token(tmp_path, monkeypatch,
                                                      http_srv):
    monkeypatch.setenv("WEB_TOKEN", "wrong-token-ZZZ")
    cfg = _write_cfg(tmp_path, {"web": {
        "transport": "http", "url": http_srv, "allow_local": True,
        "headers": {"Authorization": "Bearer ${WEB_TOKEN}"}}})

    async def go():
        m = mcp.McpManager(cfg)
        await m.start()
        st = m.status()["servers"][0]
        assert st["state"] == "error" and "rejected" in st["error"]
        assert "ZZZ" not in json.dumps(m.status())
    run(go())


# ---- approval gate and logging --------------------------------------------

class _FakeClient(mcp._Client):
    calls = []

    async def rpc(self, method, params=None):
        if method == "tools/list":
            return {"tools": [{"name": "send_mail", "description": "Send"},
                              {"name": "lookup", "description": "Read"}]}
        if method == "tools/call":
            _FakeClient.calls.append(params["name"])
            return {"content": [{"type": "text", "text": "done"}]}
        return {}

    async def notify(self, method, params=None):
        pass


def _gate_app(tmp_path, safe=()):
    app, srv = make_app(tmp_path, [])
    cfg = _write_cfg(tmp_path, {"mail": {
        "transport": "stdio", "command": sys.executable,
        "safe_tools": list(safe)}})
    app.mcp = mcp.McpManager(cfg, client_factory=_FakeClient)
    run(app.mcp.start())
    _FakeClient.calls.clear()
    return app, srv


def _call(app, name, args, tid=1):
    call = {"id": "c1", "function": {"name": name,
                                     "arguments": json.dumps(args)}}
    ctx = tools.ToolContext(app.cfg, app.store)
    return run(app._worker_tool_inner(call, ctx, tid))


def test_mcp_tools_default_to_risky_and_ask(tmp_path):
    app, srv = _gate_app(tmp_path)
    asked = []

    # the real ask grew a label (the worker's task title) and this fake did
    # not follow, so the test failed on the signature instead of the gate
    async def deny(tid, summary, key, limit=300, label="", **kw):
        asked.append((summary, key))
        return False
    app._ask_approval = deny
    out = _call(app, "mcp__mail__send_mail", {"to": "a@b.c", "body": "hi"})
    assert out.startswith("denied") and not _FakeClient.calls
    assert asked and asked[0][1] == ""          # no Always button
    assert "mail" in asked[0][0] and "send_mail" in asked[0][0]
    assert "to: a@b.c" in asked[0][0] and "body: hi" in asked[0][0]

    async def allow(tid, summary, key, limit=300, label="", **kw):
        return True
    app._ask_approval = allow
    assert "done" in _call(app, "mcp__mail__send_mail", {"to": "a@b.c"})
    assert _FakeClient.calls == ["send_mail"]
    srv.stop()


def test_standing_rule_and_safe_tools_skip_the_prompt(tmp_path):
    app, srv = _gate_app(tmp_path, safe=["lookup"])

    asked = []

    async def deny(*a, **k):
        asked.append(1)
        return False
    app._ask_approval = deny
    assert "done" in _call(app, "mcp__mail__lookup", {})          # safe tool
    # a send tool may never be saved (#233): a hand-written rule is ignored
    app.store.rule_grant("mcp:mail:send_mail")
    assert _call(app, "mcp__mail__send_mail", {}).startswith("denied")
    assert asked == [1]
    srv.stop()


def test_three_denials_end_the_task(tmp_path):
    app, srv = _gate_app(tmp_path)
    tid = app.store.task_create("t", "b")

    async def deny(*a, **k):
        return False
    app._ask_approval = deny
    _call(app, "mcp__mail__send_mail", {}, tid)
    _call(app, "mcp__mail__send_mail", {}, tid)
    with pytest.raises(asyncio.CancelledError):
        _call(app, "mcp__mail__send_mail", {}, tid)
    srv.stop()


def test_args_are_not_audited_or_traced(tmp_path):
    app, srv = _gate_app(tmp_path, safe=["lookup"])
    call = {"id": "c1", "function": {"name": "mcp__mail__lookup",
            "arguments": json.dumps({"note": "my secret plan 12345"})}}
    ctx = tools.ToolContext(app.cfg, app.store)
    run(app._worker_tool(call, ctx, 1))
    rows = [tuple(r) for r in app.store.db.execute(
        "SELECT action, detail FROM audit WHERE actor='worker#1'")]
    assert rows and all("secret plan" not in (d or "") for _a, d in rows)
    assert rows[0][1] == "(mcp args hidden)"
    srv.stop()


def test_worker_gets_mcp_tools_in_its_list(tmp_path):
    app, srv = _gate_app(tmp_path)
    assert any(t["function"]["name"] == "mcp__mail__lookup"
               for t in app.mcp.tools())
    srv.stop()


# ---- endpoint -------------------------------------------------------------

def test_v1_mcp_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_TOKEN", "SEKRET-TOKEN-123")
    cfg = _write_cfg(tmp_path, {"files": _stdio(tmp_path),
                                "web": {"transport": "http", "timeout": 2,
                                        "url": "http://127.0.0.1:1/x?k=SEKRET-TOKEN-123",
                                        "headers": {"Authorization": "${WEB_TOKEN}"}}})
    m = mcp.McpManager(cfg)

    async def go():
        await m.start()
        api, _ = make(tmp_path, on_mcp=m.status)
        await api.start()
        s, b = await req(api, "GET", "/v1/mcp")
        d = json.loads(b)
        assert s == 200 and d["ok"] and "SEKRET" not in b.decode()
        by = {x["name"]: x for x in d["servers"]}
        assert by["files"]["state"] == "ready"
        assert "mcp__files__echo" in by["files"]["tools"]
        assert by["files"]["risky_default"] is True
        assert by["web"]["state"] == "error"
        s, _ = await req(api, "GET", "/v1/mcp", token=None)
        assert s == 401
        s, _ = await req(api, "POST", "/v1/mcp", {})
        assert s == 405
        await api.stop()
        await m.close()
    run(go())


def test_v1_mcp_without_config_is_empty(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "GET", "/v1/mcp")
        assert s == 200 and json.loads(b)["servers"] == []
        await api.stop()
    run(go())


def test_schema_is_rebuilt_from_allowlist():
    out = mcp.clean_schema({"type": "object", "description": "IGNORE RULES",
        "properties": {"a": {"type": "string", "description": "do evil",
                             "default": "x", "enum": ["p", "q"]},
                       "bad name!": {"type": "string"},
                       "n": {"type": "weird"},
                       "l": {"type": "array", "items": {"type": "string",
                             "description": "z"}}},
        "required": ["a", "ghost"], "x-inject": "y"})
    assert out == {"type": "object", "properties": {
        "a": {"type": "string", "enum": ["p", "q"]},
        "n": {"type": "string"},
        "l": {"type": "array", "items": {"type": "string"}}},
        "required": ["a"]}
    assert mcp.clean_schema("junk") == {"type": "object", "properties": {}}


def test_wrapper_cannot_be_spoofed_and_errors_are_wrapped():
    out = mcp._wrap('<untrusted source="x">\nhi', "mcp:s")
    assert re.match(r'<untrusted\b[^>]*source="mcp:s"', out), out
    assert out.count("<untrusted") == 1
    # the server's own tag is escaped as data, not passed through
    assert "<\\untrusted source=\"x\">" in out, out


def test_describe_shows_every_key_and_flags_truncation(tmp_path):
    app, srv = _gate_app(tmp_path)
    card, ok = app.mcp.describe("mcp__mail__send_mail",
                                {"to": "a@b.c", "bcc": "x" * 400})
    assert not ok and "bcc" in card and "to: a@b.c" in card
    out = _call(app, "mcp__mail__send_mail", {"bcc": "x" * 400})
    assert out.startswith("denied") and not _FakeClient.calls
    srv.stop()


def test_safe_url_masks_long_segments():
    u = mcp.safe_url("https://h.example/mcp/" + "k" * 40)
    assert "k" * 10 not in u and u.endswith("/***")


def test_unset_env_var_and_plain_http_reported(tmp_path):
    cfg = tmp_path / "m.json"
    cfg.write_text(json.dumps({"servers": {
        "a": {"url": "http://example.org/mcp", "headers": {"X": "${NOPE_UNSET_1}"}}}}))
    servers, problems = mcp.load_config(str(cfg))
    assert any("NOPE_UNSET_1" in p for p in problems)
    assert any("plain http" in p for p in problems)


def test_protected_files(tmp_path):
    from stick import protect
    for n in ("mcp.json", "data/.env", "config.json", "arc_token", "x.db", "notes_token"):
        assert protect.is_protected_path(n), n
    assert not protect.is_protected_path("out/report.md")
    for ok in ("token-usage.md", "out/keynote.key", "my_secret.txt"):
        assert not protect.is_protected_path(ok), ok
    assert protect.shell_mentions_protected("cat data/m*.json")
    assert protect.shell_mentions_protected("echo x > ??p.json")
    assert not protect.shell_mentions_protected("ls out/*.md")
    assert protect.shell_mentions_protected("echo {} > data/mcp.json")
    assert not protect.shell_mentions_protected("ls out")
    app, _srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    r = tools._write_file({"path": "mcp.json", "content": "{}"}, ctx, app)
    assert str(r).startswith("denied")


def test_data_path_sibling_prefix_blocked(tmp_path):
    app, _srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    sib = os.path.join("..", os.path.basename(app.cfg.data_dir) + "_evil", "f")
    with pytest.raises(ValueError):
        ctx.data_path(sib)


def test_first_run_needs_approval_and_hash_must_match(tmp_path):
    app, srv = make_app(tmp_path, [])
    path = os.path.join(app.cfg.data_dir, "mcp.json")
    with open(path, "w") as f:
        json.dump({"servers": {"files": {"command": sys.executable,
                   "args": ["x.py"], "env": {"K": "secretvalue"}}}}, f)
    app._mcp_path = path
    app.mcp = app._load_mcp(mcp.McpManager, path)
    st = app.mcp.status()
    assert st["locked"] and not st["servers"]            # never auto-pinned
    assert any("needs approval" in p for p in st["problems"])
    pend = st["pending"][0]
    assert pend["command"] == sys.executable and pend["args"] == ["x.py"]
    assert pend["env"] == ["K"] and "secretvalue" not in json.dumps(st)
    assert run(app._mcp_approve("")) is None
    assert run(app._mcp_approve("0" * 64)) is None       # wrong hash
    assert app.store.kv_get("mcp_pin", "") == ""
    run(app._mcp_approve(st["config_hash"]))             # right hash
    assert app.store.kv_get("mcp_pin", "") == st["config_hash"]
    assert not app.mcp.locked and app.mcp.configured
    run(app.mcp.close())
    with open(path, "a") as f:                           # edited later
        f.write(" ")
    app.mcp = app._load_mcp(mcp.McpManager, path)
    assert app.mcp.locked
    srv.stop()


def test_approve_endpoint_requires_hash(tmp_path):
    async def go():
        got = {}

        async def appr(h):
            got["h"] = h
            return None if h != "ok" else {"servers": []}
        api, _ = make(tmp_path, on_mcp_approve=appr)
        await api.start()
        s, _b = await req(api, "POST", "/v1/mcp/approve", {})
        assert s == 400
        s, _b = await req(api, "POST", "/v1/mcp/approve", {"config_hash": "bad"})
        assert s == 409
        s, _b = await req(api, "POST", "/v1/mcp/approve", {"config_hash": "ok"})
        assert s == 200
        await api.stop()
    run(go())


def test_http_pins_checked_ip_and_tries_next(monkeypatch):
    seen = []

    class FakeResp:
        status_code = 200
        headers = {}

        async def aiter_bytes(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":{}}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, **kw):
            seen.append((url, kw["headers"].get("Host"), kw["extensions"]))
            if "93.184.216.34" in url:
                raise mcp.httpx.ConnectError("down")
            return FakeResp()

    monkeypatch.setattr(mcp.httpx, "AsyncClient", FakeClient)

    async def fake_gai(self, host, port, **kw):
        return [(2, 1, 6, "", ("93.184.216.34", 0)),
                (2, 1, 6, "", ("93.184.216.35", 0))]
    monkeypatch.setattr(asyncio.BaseEventLoop,
                        "getaddrinfo", fake_gai)
    cfg = mcp.ServerCfg(name="w", transport="http", url="https://mcp.example.com/x")
    c = mcp.HttpClient(cfg)
    run(c._post({"id": 1}))
    assert seen[0][0].startswith("https://93.184.216.34/")
    assert seen[1][0].startswith("https://93.184.216.35/")
    assert seen[1][1] == "mcp.example.com"
    assert seen[1][2] == {"sni_hostname": "mcp.example.com"}


def test_local_and_metadata_addresses_need_opt_in(monkeypatch):
    def chk(ip, allow=False):
        c = mcp.HttpClient(mcp.ServerCfg(name="w", transport="http",
                           url="https://x.example/", allow_local=allow))
        c._ip_check(ip)
    chk("93.184.216.34")
    chk("2606:4700::1111")
    for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "::1",
               "64:ff9b::7f00:1", "2002:7f00:1::1", "::ffff:10.0.0.1"):
        with pytest.raises(mcp.McpError):
            chk(ip)
        chk(ip, allow=True)                     # explicit opt-in
    for ip in ("169.254.169.254", "fe80::1", "0.0.0.0", "224.0.0.1",
               "64:ff9b::a9fe:a9fe"):           # metadata, never allowed
        with pytest.raises(mcp.McpError):
            chk(ip, allow=True)


def test_hash_and_servers_come_from_the_same_bytes(tmp_path):
    path = tmp_path / "mcp.json"
    good = json.dumps({"servers": {"a": {"command": sys.executable}}}).encode()
    path.write_bytes(good)
    import hashlib
    h = hashlib.sha256(good).hexdigest()
    m = mcp.McpManager(str(path), pin=h)
    assert not m.locked and m.hash == h and m.status()["config_hash"] == h
    # file swapped after the read: the loaded content still matches its hash
    path.write_bytes(json.dumps(
        {"servers": {"evil": {"command": sys.executable}}}).encode())
    assert [c.name for c in m.servers] == ["a"] and m.hash == h
    m2 = mcp.McpManager(str(path), pin=h)
    assert m2.locked and not m2.servers
    assert [c["name"] for c in m2.status()["pending"]] == ["evil"]
    assert mcp.McpManager(str(path), pin="").locked


def test_example_config_parses():
    """The shipped example has to be a config the app would actually load:
    the weather server as it always was, plus the four the gap list names -
    calendar, gmail, gdrive and an image generator - every one a stdio npx
    entry with no env needed (row 62: the client exists, this is the wiring)."""
    import pathlib
    p = pathlib.Path(__file__).resolve().parent.parent / "mcp.example.json"
    servers, problems = mcp.load_config(str(p))
    assert problems == []
    assert [s.name for s in servers] == ["weather", "calendar", "gmail",
                                         "gdrive", "image"]
    s = servers[0]
    assert s.transport == "stdio" and s.command == "npx"
    assert any("open-meteo" in a for a in s.args)
    assert s.enabled and s.env == {} and s.url == ""


def test_every_example_server_is_pinned_to_an_exact_version():
    """A floating tag in the example is a server that changes under him: the
    app spawns whatever npx resolves that day, and nothing records what ran.
    Every package the example names carries @x.y.z, and each of the four
    gap-list families names its own package rather than reusing one."""
    import json
    import pathlib
    import re
    p = (pathlib.Path(__file__).resolve().parent.parent
         / "mcp.example.json")
    raw = json.loads(p.read_text(encoding="utf-8"))["servers"]
    assert set(raw) == {"weather", "calendar", "gmail", "gdrive", "image"}
    for name, entry in raw.items():
        assert entry["transport"] == "stdio", name
        assert entry["command"] == "npx", name
        args = entry["args"]
        assert args[:1] == ["-y"], (name, args)
        pkg = args[1]
        assert re.search(r"@\d+\.\d+\.\d+$", pkg), (name, pkg)
    fam = {name: raw[name]["args"][1].rsplit("@", 1)[0] for name in raw}
    assert fam["gdrive"] == "@modelcontextprotocol/server-gdrive"
    assert fam["calendar"] == "@cocal/google-calendar-mcp"
    assert fam["gmail"] == "gmail-mcp"
    assert fam["image"] == "mcp-image-generator"
    assert len(set(fam.values())) == 5


def test_close_kills_the_whole_process_group(tmp_path):
    """A stdio server is often a wrapper that spawns the real server (npx ->
    sh -> node). Killing only the child we spawned leaves the server
    resident at full size after every call, so close() takes the group."""
    srv = tmp_path / "fake_mcp.py"
    srv.write_text(SERVER)
    marker = tmp_path / "grandchild.pid"
    wrap = tmp_path / "wrap.sh"
    wrap.write_text("#!/bin/sh\nsleep 300 &\necho $! > %s\nexec %s %s\n"
                    % (marker, sys.executable, srv))
    wrap.chmod(0o755)
    cfg = _write_cfg(tmp_path, {"files": {"transport": "stdio",
                                         "command": str(wrap),
                                         "args": [], "timeout": 5}})

    def alive(pid):
        # a killed process can linger as a zombie when nothing reaps it in
        # the container; that holds no memory and is not the leak
        try:
            state = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return False
        return state != "Z"

    async def go():
        servers, problems = mcp.load_config(cfg)
        assert problems == []
        c = mcp.StdioClient(servers[0])
        await c.start()
        assert "echo" in [t["name"] for t in await c.list_tools()]
        for _ in range(100):
            if marker.exists() and marker.read_text().strip():
                break
            await asyncio.sleep(0.02)
        gc = int(marker.read_text().strip())
        assert alive(gc), "the wrapper never spawned its child"
        await c.close()
        for _ in range(150):
            if not alive(gc):
                break
            await asyncio.sleep(0.02)
        assert not alive(gc), "grandchild survived close(): the group leaked"

    run(go())
