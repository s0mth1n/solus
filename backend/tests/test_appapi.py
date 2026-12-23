"""App API: auth, lockout, outbox replay, SSE, attachments, files."""

import asyncio
import base64
import json
import os

from stick.appapi import AppAPI, load_token, safe_name
from stick.store import Store


async def req(api, method, path, body=None, token="tok", headers=None,
              raw_body=None):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    data = raw_body if raw_body is not None else (
        json.dumps(body).encode() if body is not None else b"")
    h = {"Host": "x", "Content-Length": str(len(data))}
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    w.write((f"{method} {path} HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + data)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    status = int(head.split()[1])
    return status, payload


def run(coro):
    return asyncio.run(coro)


def make(tmp_path, **kw):
    st = Store(str(tmp_path))
    got = []
    kw.setdefault("on_message", lambda item: got.append(item))
    api = AppAPI(st, str(tmp_path), token="tok", port=0, **kw)
    return api, got


def test_health_and_auth(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "GET", "/v1/health")
        h = json.loads(b)
        # the version the box reports is the release number in VERSION, not
        # a literal: it was "1" until the release number became 1.0.0 on
        # 12-16 and this assertion did not move with it. Compared against the
        # file, so the next bump does not turn this red again.
        from stick import releases
        assert s == 200 and h["ok"] and h["build"]
        assert h["version"] == releases.version(), (h["version"],
                                                    releases.version())
        s, _ = await req(api, "GET", "/v1/health", token=None)
        assert s == 401
        s, _ = await req(api, "GET", "/v1/health", token="nope")
        assert s == 401
        s, _ = await req(api, "GET", "/v1/nothing")
        assert s == 404
        s, _ = await req(api, "DELETE", "/v1/health")
        assert s == 404 or s == 405
        await api.stop()
    run(go())


def test_lockout_after_five_bad_tries(tmp_path):
    async def go():
        t = [1000.0]
        api, _ = make(tmp_path, now=lambda: t[0])
        await api.start()
        for _ in range(5):
            s, _ = await req(api, "GET", "/v1/health", token="bad")
            assert s == 401
        s, _ = await req(api, "GET", "/v1/health", token="bad")
        assert s == 429                                   # guesses are locked
        s, _ = await req(api, "GET", "/v1/health")        # the real token is not
        assert s == 200
        for _ in range(5):                                # and it clears the lock
            s, _ = await req(api, "GET", "/v1/health", token="bad")
            assert s == 401
        t[0] += 61
        s, _ = await req(api, "GET", "/v1/health")
        assert s == 200
        await api.stop()
    run(go())


def test_missing_token_never_counts_toward_lockout(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        for _ in range(12):
            s, _ = await req(api, "GET", "/v1/health", token=None)
            assert s == 401
        assert (await req(api, "GET", "/v1/health"))[0] == 200
        await api.stop()
    run(go())


def test_good_token_resets_counter(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        for _ in range(4):
            await req(api, "GET", "/v1/health", token="bad")
        assert (await req(api, "GET", "/v1/health"))[0] == 200
        for _ in range(4):
            assert (await req(api, "GET", "/v1/health", token="bad"))[0] == 401
        assert (await req(api, "GET", "/v1/health"))[0] == 200
        await api.stop()
    run(go())


def test_browser_origin_rejected(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, _ = await req(api, "GET", "/v1/health",
                         headers={"Origin": "http://evil.example"})
        assert s == 403
        await api.stop()
    run(go())


def test_message_delivered_and_attachment_saved(tmp_path):
    async def go():
        api, got = make(tmp_path)
        await api.start()
        b64 = base64.b64encode(b"hello").decode()
        s, b = await req(api, "POST", "/v1/message", {
            "text": " hi ", "attachments": [
                {"name": "../../etc/pw.txt", "mime": "text/plain",
                 "b64": b64}]})
        assert s == 202 and json.loads(b)["ok"] is True and json.loads(b)["msg_id"] > 0
        await asyncio.sleep(0.05)
        assert len(got) == 1
        item = got[0]
        assert item["text"] == "hi" and item["source"] == "app"
        att = item["app_attachments"][0]
        assert att["name"] == "pw.txt"
        assert os.path.dirname(att["path"]) == api.in_dir
        assert open(att["path"], "rb").read() == b"hello"
        await api.stop()
    run(go())


def test_message_validation(tmp_path):
    async def go():
        api, got = make(tmp_path)
        await api.start()
        assert (await req(api, "POST", "/v1/message", {"text": ""}))[0] == 400
        assert (await req(api, "POST", "/v1/message", {"text": 5}))[0] == 400
        assert (await req(api, "POST", "/v1/message",
                          raw_body=b"{nope"))[0] == 400
        assert (await req(api, "POST", "/v1/message", {
            "text": "x", "attachments": [{"name": "a", "b64": "!!"}]}))[0] == 400
        assert (await req(api, "POST", "/v1/message", {
            "text": "x", "attachments": "no"}))[0] == 400
        assert (await req(api, "POST", "/v1/message",
                          raw_body=b"[1]"))[0] == 400
        assert got == []
        await api.stop()
    run(go())


def test_on_message_error_does_not_break_server(tmp_path):
    async def go():
        def boom(item):
            raise RuntimeError("x")
        api, _ = make(tmp_path, on_message=boom)
        await api.start()
        assert (await req(api, "POST", "/v1/message", {"text": "a"}))[0] == 202
        await asyncio.sleep(0.05)
        assert (await req(api, "GET", "/v1/health"))[0] == 200
        await api.stop()
    run(go())


def test_approval(tmp_path):
    async def go():
        seen = []

        async def appr(aid, yes):
            seen.append((aid, yes))
            return aid == "a1"
        api, _ = make(tmp_path, on_approval=appr)
        await api.start()
        s, _ = await req(api, "POST", "/v1/approval",
                         {"id": "a1", "decision": "yes"})
        assert s == 200
        s, _ = await req(api, "POST", "/v1/approval",
                         {"id": "zz", "decision": "no"})
        assert s == 404
        s, _ = await req(api, "POST", "/v1/approval",
                         {"id": "a1", "decision": "maybe"})
        assert s == 400
        assert seen == [("a1", True), ("zz", False)]
        await api.stop()
    run(go())


def test_approval_without_handler(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, _ = await req(api, "POST", "/v1/approval",
                         {"id": "a", "decision": "yes"})
        assert s == 404
        await api.stop()
    run(go())


def test_outbox_replay_and_scrub(tmp_path):
    api, _ = make(tmp_path)
    s1 = api.emit("reply", text="done with task #34 now")
    s2 = api.emit("react", emoji="👍")
    s3 = api.emit("approval", approval={"id": "x", "summary": "s",
                                        "risk": "high"})
    assert (s1, s2, s3) == (1, 2, 3)
    evs = api.events_since(0)
    assert [e["seq"] for e in evs] == [1, 2, 3]
    assert "#34" not in evs[0]["text"]
    assert evs[1]["emoji"] == "👍"
    assert [e["seq"] for e in api.events_since(2)] == [3]
    assert api.events_since(3) == []


def test_unknown_event_type_rejected(tmp_path):
    api, _ = make(tmp_path)
    try:
        api.emit("bogus")
    except ValueError:
        return
    assert False


def test_sse_replays_then_streams_live(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        api.emit("reply", text="old")
        api.emit("reply", text="missed")
        await api.start()
        r, w = await asyncio.open_connection("127.0.0.1", api.port)
        w.write(b"GET /v1/events?since=1 HTTP/1.1\r\nHost: x\r\n"
                b"Authorization: Bearer tok\r\n\r\n")
        await w.drain()

        async def read_event():
            buf = b""
            while b"\n\n" not in buf.split(b"\r\n\r\n", 1)[-1] \
                    or b"data:" not in buf:
                buf += await asyncio.wait_for(r.read(1024), 3)
            body = buf.split(b"\r\n\r\n", 1)[1]
            line = [x for x in body.decode().split("\n")
                    if x.startswith("data:")][0]
            return json.loads(line[5:])
        first = await read_event()
        assert first["text"] == "missed" and first["seq"] == 2
        api.emit("proactive", text="live one")
        buf = b""
        while b"live one" not in buf:
            buf += await asyncio.wait_for(r.read(1024), 3)
        w.close()
        await api.stop()
    run(go())


def test_sse_needs_auth_and_since(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        assert (await req(api, "GET", "/v1/events", token=None))[0] == 401
        assert (await req(api, "GET", "/v1/events?since=x"))[0] == 400
        await api.stop()
    run(go())


def test_emit_from_thread_wakes_stream(tmp_path):
    async def go():
        import threading
        api, _ = make(tmp_path)
        await api.start()
        r, w = await asyncio.open_connection("127.0.0.1", api.port)
        w.write(b"GET /v1/events HTTP/1.1\r\nHost: x\r\n"
                b"Authorization: Bearer tok\r\n\r\n")
        await w.drain()
        await asyncio.sleep(0.1)
        threading.Thread(target=lambda: api.emit("reply", text="thr")).start()
        buf = b""
        while b"thr" not in buf:
            buf += await asyncio.wait_for(r.read(1024), 3)
        w.close()
        await api.stop()
    run(go())


def test_file_download_and_traversal(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        with open(os.path.join(api.out_dir, "r.txt"), "wb") as f:
            f.write(b"data")
        with open(os.path.join(str(tmp_path), "secret.txt"), "wb") as f:
            f.write(b"secret")
        s, b = await req(api, "GET", "/v1/file/r.txt")
        assert s == 200 and b == b"data"
        assert (await req(api, "GET", "/v1/file/r.txt", token=None))[0] == 401
        for bad in ("../secret.txt", "..%2Fsecret.txt", "%2e%2e/secret.txt",
                    "missing.txt", ".hidden", "a%5Cb"):
            s, b = await req(api, "GET", "/v1/file/" + bad)
            assert s == 404 and b"secret" not in b
        await api.stop()
    run(go())


def test_symlink_escape_blocked(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        outside = os.path.join(str(tmp_path), "outside.txt")
        with open(outside, "wb") as f:
            f.write(b"secret")
        os.symlink(outside, os.path.join(api.out_dir, "link.txt"))
        s, b = await req(api, "GET", "/v1/file/link.txt")
        assert s == 404
        await api.stop()
    run(go())


def test_token_created_once_with_private_mode(tmp_path):
    t1 = load_token(str(tmp_path))
    assert len(t1) >= 32
    assert load_token(str(tmp_path)) == t1
    assert oct(os.stat(os.path.join(str(tmp_path), "app_token")).st_mode
               & 0o777) == "0o600"


def test_safe_name():
    assert safe_name("../../x/y.txt") == "y.txt"
    assert safe_name("") == "file"
    assert safe_name("..") == "file"
    assert safe_name("a\\b\\c.pdf") == "c.pdf"
    assert safe_name("we ird$%.txt") == "we ird__.txt"


def test_outbox_pruned(tmp_path, monkeypatch):
    from stick import appapi
    monkeypatch.setattr(appapi, "MAX_OUTBOX", 5)
    api, _ = make(tmp_path)
    for i in range(12):
        api.emit("progress", text=str(i))
    seqs = [e["seq"] for e in api.events_since(0)]
    assert seqs == [8, 9, 10, 11, 12]


def test_register_hook(tmp_path):
    from stick import appapi

    class Cfg:
        data_dir = str(tmp_path)
        app_port = 0

    class App:
        cfg = Cfg()
        store = Store(str(tmp_path))

        async def handle(self, item):
            pass
    app = App()
    api = appapi.register(app)
    assert app.appapi is api and api.port == 0
    assert appapi.tools() == [] and appapi.schema()


def test_control_endpoints_and_health_status(tmp_path):
    async def go():
        calls = []

        async def ctl(action):
            calls.append(action)
            return {"paused": action == "pause"}
        api, _ = make(tmp_path, on_control=ctl)
        await api.start()
        s, b = await req(api, "GET", "/v1/health")
        assert json.loads(b)["paused"] is False
        for act in ("stop", "pause", "resume", "chat/clear"):
            s, b = await req(api, "POST", "/v1/" + act)
            assert s == 200 and json.loads(b)["ok"] is True
        assert calls[-4:] == ["stop", "pause", "resume", "clear"]
        s, _ = await req(api, "GET", "/v1/stop")
        assert s == 405
        await api.stop()
        api2, _ = make(tmp_path)
        await api2.start()
        s, _ = await req(api2, "POST", "/v1/stop")
        assert s == 404
        await api2.stop()
    run(go())


def test_tool_hook_runs_browser_tools_without_a_model(tmp_path):
    async def go():
        seen = []

        async def on_tool(name, args):
            seen.append((name, args))
            return "page text"
        api, _ = make(tmp_path, on_tool=on_tool)
        await api.start()
        s, b = await req(api, "POST", "/v1/tool",
                         {"name": "browser_open", "args": {"url": "https://x.example"}})
        assert s == 200 and json.loads(b) == {"ok": True, "result": "page text"}
        assert seen == [("browser_open", {"url": "https://x.example"})]
        seen.clear()
        from stick.browser import Fail
        for txt in ("Browser error: x", "FAILED #n (not found)",
                    "ok a\nFAILED b (x)", Fail("Nothing matched to click.")):
            async def bad(name, args, txt=txt):
                return txt
            api._app_tool = None
            api.on_tool = bad
            s, b = await req(api, "POST", "/v1/tool",
                             {"name": "browser_click", "args": {}})
            assert json.loads(b)["ok"] is False, txt
        s, _ = await req(api, "POST", "/v1/tool", {"name": "shell", "args": {}})
        assert s == 404                          # browser tools only
        s, _ = await req(api, "POST", "/v1/tool", {"args": {}})
        assert s == 400
        await api.stop()
    run(go())


def test_health_reports_build(tmp_path, monkeypatch):
    monkeypatch.setenv("STICK_BUILD", "abc1234def")

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "GET", "/v1/health")
        assert s == 200 and json.loads(b)["build"] == "abc1234def"


def test_telegram_pairing_endpoints(tmp_path):
    async def go():
        calls = []

        async def ctl(action):
            calls.append(action)
            return {"enabled": True, "pending": [], "approved": 0}
        api, _ = make(tmp_path, on_control=ctl)
        await api.start()
        s, b = await req(api, "GET", "/v1/telegram")
        assert s == 200 and json.loads(b)["enabled"] is True
        s, _ = await req(api, "POST", "/v1/telegram/approve", {"code": "ABCD2345"})
        assert s == 200
        s, _ = await req(api, "POST", "/v1/telegram/revoke", {"user": 5})
        assert s == 200
        s, _ = await req(api, "POST", "/v1/telegram/approve", {})
        assert s == 400
        assert calls == ["telegram", "telegram_approve:ABCD2345",
                         "telegram_revoke:5"]

def test_message_dedupe(tmp_path):
    """A replayed POST (the app retries a message whose events never
    arrived) is acked with the original msg_id and writes no second
    history row, pending entry or delivered turn; a genuine repeat
    after the turn finished is a new message."""
    async def go():
        api, got = make(tmp_path)
        await api.start()
        s, b = await req(api, "POST", "/v1/message", {"text": "ping"})
        d = json.loads(b)
        assert s == 202 and d["ok"] and not d.get("deduped")
        first = d["msg_id"]
        # text fallback: still pending (the turn never ran here)
        s, b = await req(api, "POST", "/v1/message", {"text": "ping"})
        d2 = json.loads(b)
        assert s == 202 and d2["deduped"] and d2["msg_id"] == first
        # client_id: same key dedupes even with a different text
        s, b = await req(api, "POST", "/v1/message",
                         {"text": "hello", "client_id": "c-1"})
        d3 = json.loads(b)
        assert s == 202 and not d3.get("deduped")
        s, b = await req(api, "POST", "/v1/message",
                         {"text": "hello again", "client_id": "c-1"})
        d4 = json.loads(b)
        assert s == 202 and d4["deduped"] and d4["msg_id"] == d3["msg_id"]
        await asyncio.sleep(0.1)
        # two real deliveries only (ping, hello); the replays made none
        assert len(got) == 2
        users = [m for m in api.history()["messages"]
                 if m["role"] == "user"]
        assert [m["text"] for m in users] == ["ping", "hello"]
        # pending cleared -> the same text is a genuine new message
        api.store.kv_set("pending_msgs", "{}")
        s, b = await req(api, "POST", "/v1/message", {"text": "ping"})
        d5 = json.loads(b)
        assert s == 202 and not d5.get("deduped")
        await api.stop()
    run(go())


def test_history_pages_and_persists(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, _ = await req(api, "POST", "/v1/message", {"text": "hi there"})
        assert s == 202
        await asyncio.sleep(0.05)
        for i in range(5):
            api.emit("reply", text=f"r{i}")
        api.emit("react", emoji="x")          # not logged
        api.emit("file", text="doc", file={"name": "a.pdf", "mime": "application/pdf",
                                           "url": "/v1/file/a.pdf"})
        s, b = await req(api, "GET", "/v1/history?limit=3")
        d = json.loads(b)
        assert s == 200 and d["has_more"] is True and len(d["messages"]) == 3
        assert [m["text"] for m in d["messages"]] == ["r3", "r4", "doc"]
        assert d["messages"][2]["file"]["name"] == "a.pdf"
        # +1 over the pre-queued-event count: accepting the POST emits
        # "queued" to the outbox (never to chat history)
        assert d["last_seq"] == api.last_seq() == 8
        s, b = await req(api, "GET", f"/v1/history?limit=50&before={d['oldest_id']}")
        d2 = json.loads(b)
        assert d2["has_more"] is False
        assert [m["text"] for m in d2["messages"]] == ["hi there", "r0", "r1", "r2"]
        assert d2["messages"][0]["role"] == "user"
        assert all(m["role"] == "agent" for m in d2["messages"][1:])
        s, _ = await req(api, "GET", "/v1/history?limit=x")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/history", token=None)
        assert s == 401
        s, _ = await req(api, "POST", "/v1/history")
        assert s == 405
        await api.stop()
        # survives a restart of the process (same data dir)
        api2, _ = make(tmp_path)
        assert len(api2.history()["messages"]) == 7
    run(go())


def test_history_cleared_with_chat(tmp_path):
    async def go():
        api, _ = make(tmp_path, on_control=lambda a: {})
        await api.start()
        api.emit("reply", text="one")
        assert len(api.history()["messages"]) == 1
        s, _ = await req(api, "POST", "/v1/chat/clear")
        assert s == 200
        d = api.history()
        assert d["messages"] == [] and d["oldest_id"] is None

def test_provider_list_and_set(tmp_path):
    async def go():
        state = {"pinned": None}
        calls = []

        def on_provider(action, name):
            calls.append((action, name))
            if action == "list":
                return {"pinned": state["pinned"],
                        "providers": [{"name": "nim", "model": "m",
                                       "state": "ready", "light": False,
                                       "pinned": state["pinned"] == "nim",
                                       "served_last": True}]}
            if action == "set":
                if name not in (None, "nim"):
                    return None
                state["pinned"] = name
                return {"pinned": name, "providers": []}
            return None

        api, _ = make(tmp_path, on_provider=on_provider)
        await api.start()
        s, b = await req(api, "GET", "/v1/provider")
        assert s == 200
        body = json.loads(b)
        assert body["ok"] and body["pinned"] is None
        assert body["providers"][0]["name"] == "nim"
        s, b = await req(api, "POST", "/v1/provider", {"name": "nim"})
        assert s == 200 and json.loads(b)["pinned"] == "nim"
        s, b = await req(api, "POST", "/v1/provider", {"name": "ghost"})
        assert s == 404
        s, b = await req(api, "POST", "/v1/provider", {"name": None})
        assert s == 200 and json.loads(b)["pinned"] is None
        s, _ = await req(api, "POST", "/v1/provider", {"name": 42})
        assert s == 400
        s, _ = await req(api, "GET", "/v1/provider", token="nope")
        assert s == 401
        assert ("set", "nim") in calls and ("list", None) in calls
        await api.stop()
    run(go())


def test_provider_unavailable_without_hook(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, _ = await req(api, "GET", "/v1/provider")
        assert s == 404
        await api.stop()
    run(go())


def test_delta_events_flow_through_outbox(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        seq = api.emit("delta", text="partial draft")
        ev = api.events_since(seq - 1)
        assert ev[0]["type"] == "delta" and ev[0]["text"] == "partial draft"
        try:
            api.emit("nonsense", text="x")
            assert False, "expected ValueError"
        except ValueError:
            pass
        await api.stop()
    run(go())

def _trace_tool_capture():
    from types import SimpleNamespace
    from stick.agent import Stick
    sent = []
    fake = SimpleNamespace(
        _emit_app=lambda type_, **kw: sent.append((type_, kw)),
        trace=lambda *a, **kw: None,
    )
    return Stick._trace_tool, fake, sent


def test_tool_call_event_carries_redacted_summaries():
    trace_tool, fake, sent = _trace_tool_capture()
    secret = "nvapi-AbCdEfGh123456789xYz"
    trace_tool(fake,
               {"name": "shell",
                "arguments": '{"command": "echo api_key=' + secret + '"}'},
               "done api_key=" + secret + " " + "x" * 500, True, 1)
    (type_, kw), = sent
    assert type_ == "tool_call"
    assert kw["name"] == "shell" and kw["ok"] is True
    assert secret not in kw["args"] and secret not in kw["result"]
    assert "[redacted]" in kw["result"]
    assert len(kw["args"]) <= 1000 and len(kw["result"]) <= 2000
    assert kw["truncated"] is False


def test_tool_call_shell_row_has_exit_code_full_command_and_truncation():
    trace_tool, fake, sent = _trace_tool_capture()
    cmd = "ls " + "a" * 600
    trace_tool(fake, {"name": "shell",
                      "arguments": json.dumps({"command": cmd})},
               "exit 2\n" + "y" * 2500, False, 1, 5, "c1-1")
    (_, kw), = sent
    assert kw["exit_code"] == 2 and kw["call_id"] == "c1-1"
    assert kw["args"] == cmd and len(kw["result"]) == 2000
    assert kw["truncated"] is True
    sent.clear()
    trace_tool(fake, {"name": "shell",
                      "arguments": '{"command": "true"}'}, "", True, 1)
    assert sent[0][1]["exit_code"] == 0
    sent.clear()
    trace_tool(fake, {"name": "browser_open", "arguments": "{}"},
               "z" * 400, True, 1, 5, "c1-2")
    kw = sent[0][1]
    assert "exit_code" not in kw and kw["truncated"] is True
    assert len(kw["result"]) == 300 and kw["call_id"] == "c1-2"


def test_skill_read_is_emitted_as_skill_load_with_title():
    trace_tool, fake, sent = _trace_tool_capture()
    trace_tool(fake, {"name": "skill_read",
                      "arguments": '{"name": "pdf-reports"}'},
               "body text", True, 1, 5, "c9")
    (_, kw), = sent
    assert kw["name"] == "skill_load" and kw["title"] == "pdf-reports"
    assert kw["call_id"] == "c9" and "result" not in kw


def test_started_event_has_ok_null_and_same_call_id(tmp_path):
    from types import SimpleNamespace
    from stick.agent import Stick

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        fake = SimpleNamespace(
            _emit_app=lambda t, **kw: api.emit(t, **kw))
        cid = Stick._tool_started(fake, {"name": "shell", "arguments":
                                         '{"command": "echo hi"}'})
        Stick._trace_tool(SimpleNamespace(
            _emit_app=fake._emit_app, trace=lambda *a, **k: None),
            {"name": "shell", "arguments": '{"command": "echo hi"}'},
            "exit 0\nhi", True, 1, 3, cid)
        rows = [json.loads(r[0]) for r in api.store.db.execute(
            "SELECT payload FROM app_outbox WHERE type='tool_call' "
            "ORDER BY seq")]
        assert rows[0]["ok"] is None and rows[0]["call_id"] == cid
        assert rows[0]["args"] == "echo hi"
        assert rows[1]["ok"] is True and rows[1]["call_id"] == cid
        assert rows[1]["exit_code"] == 0
        await api.stop()
    run(go())


def test_tool_call_event_hides_typed_text():
    trace_tool, fake, sent = _trace_tool_capture()
    trace_tool(fake,
               {"name": "browser_type",
                "arguments": '{"text": "hunter2hunter2"}'},
               "ok", True, 1)
    (type_, kw), = sent
    assert kw["args"] == "(typed text hidden)"
    assert "hunter2" not in kw["args"]


def test_tool_call_event_marks_failure():
    trace_tool, fake, sent = _trace_tool_capture()
    trace_tool(fake, {"name": "shell", "arguments": "{}"},
               "error: no such file", False, 1)
    (type_, kw), = sent
    assert kw["ok"] is False and kw["result"].startswith("error:")


def test_history_search(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, _ = await req(api, "POST", "/v1/message",
                         {"text": "what did the iPhone 16 cost?"})
        assert s == 202
        await asyncio.sleep(0.05)
        api.emit("reply", text="iPhone 16 is Rs 79,900 on apple.com/in.")
        api.emit("reply", text="workout plan is ready.")
        api.emit("file", text="compare table",
                 file={"name": "iphone16.pdf", "mime": "application/pdf",
                       "url": "/v1/file/iphone16.pdf"})
        # finds both roles, newest hit first (the file event's text is
        # "compare table"; its file name lives in extra, not the index)
        s, b = await req(api, "GET", "/v1/history/search?q=iphone")
        d = json.loads(b)
        assert s == 200 and d["ok"] and d["q"] == "iphone"
        assert [m["text"] for m in d["messages"]] == [
            "iPhone 16 is Rs 79,900 on apple.com/in.",
            "what did the iPhone 16 cost?"]
        assert d["messages"][0]["role"] == "agent"
        assert d["messages"][-1]["role"] == "user"
        assert d["has_more"] is False
        # a hit keeps its extra fields, same as /v1/history
        s, b = await req(api, "GET", "/v1/history/search?q=compare")
        d = json.loads(b)
        assert d["messages"][0]["file"]["name"] == "iphone16.pdf"
        # every word must match (fts5 splits "79,900" into "79" + "900")
        s, b = await req(api, "GET", "/v1/history/search?q=iphone%20900")
        d = json.loads(b)
        assert [m["text"] for m in d["messages"]] == [
            "iPhone 16 is Rs 79,900 on apple.com/in."]
        # no match -> empty page, not an error
        s, b = await req(api, "GET", "/v1/history/search?q=zucchini")
        d = json.loads(b)
        assert s == 200 and d["messages"] == [] and d["oldest_id"] is None
        # fts-special characters in q are treated as plain words
        s, b = await req(api, "GET", "/v1/history/search?q=%22workout")
        assert s == 200
        s, b = await req(api, "GET", "/v1/history/search?q=NEAR%2F1")
        assert s == 200
        # validation and auth
        s, _ = await req(api, "GET", "/v1/history/search")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/history/search?q=%20%20")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/history/search?q=x&limit=nope")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/history/search?q=x", token=None)
        assert s == 401
        s, _ = await req(api, "POST", "/v1/history/search", {"q": "x"})
        assert s == 405
        await api.stop()
    run(go())


def test_history_search_pages(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        for i in range(7):
            api.emit("reply", text=f"market note {i}")
        s, b = await req(api, "GET", "/v1/history/search?q=market&limit=3")
        d = json.loads(b)
        assert [m["text"] for m in d["messages"]] == [
            "market note 6", "market note 5", "market note 4"]
        assert d["has_more"] is True
        s, b = await req(api, "GET",
                         f"/v1/history/search?q=market&limit=3"
                         f"&before={d['oldest_id']}")
        d2 = json.loads(b)
        assert [m["text"] for m in d2["messages"]] == [
            "market note 3", "market note 2", "market note 1"]
        assert d2["has_more"] is True
        s, b = await req(api, "GET",
                         f"/v1/history/search?q=market&limit=3"
                         f"&before={d2['oldest_id']}")
        d3 = json.loads(b)
        assert [m["text"] for m in d3["messages"]] == ["market note 0"]
        assert d3["has_more"] is False
        await api.stop()
    run(go())


def test_history_search_keeps_redaction(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        api.emit("reply", text="done with task #34, the file is ready")
        s, b = await req(api, "GET", "/v1/history/search?q=file")
        d = json.loads(b)
        assert s == 200 and len(d["messages"]) == 1
        text = d["messages"][0]["text"]
        assert "#34" not in text and "task #34" not in text
        await api.stop()
    run(go())


def test_history_search_clear_and_backfill(tmp_path):
    async def go():
        api, _ = make(tmp_path, on_control=lambda a: {})
        await api.start()
        api.emit("reply", text="secret errand")
        assert len(api.search("errand")["messages"]) == 1
        s, _ = await req(api, "POST", "/v1/chat/clear")
        assert s == 200
        assert api.search("errand")["messages"] == []
        await api.stop()
    run(go())
    # rows written while the index was away are backfilled at startup
    api, _ = make(tmp_path)
    api.emit("reply", text="old news")
    api.store.db.execute("DELETE FROM app_history_fts")
    api.store.db.commit()
    api2, _ = make(tmp_path)
    assert [m["text"] for m in api2.search("news")["messages"]] == ["old news"]


def test_secret_endpoint_is_write_only(tmp_path):
    from stick import secrets
    secrets.configure(str(tmp_path))

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "POST", "/v1/secret", {
            "name": "SHOP_PW", "value": "topsecret-9", "hosts": ["shop.example"]})
        assert s == 200
        s, b = await req(api, "GET", "/v1/secret")
        assert s == 200 and "topsecret" not in b.decode() \
            and json.loads(b)["secrets"][0]["name"] == "SHOP_PW"
        s, _ = await req(api, "POST", "/v1/secret", {"name": "X", "value": "v"})
        assert s == 400                                  # no hosts
        s, b = await req(api, "DELETE", "/v1/secret?name=SHOP_PW")
        assert json.loads(b)["ok"] is True
        await api.stop()
    run(go())


def test_history_delete_one_search_follows_and_restore(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        api.record_user("buy zebra stickers")
        api.emit("reply", text="Zebra stickers ordered", usage_note=None)
        s, b = await req(api, "GET", "/v1/history/search?q=zebra")
        hits = json.loads(b)["messages"]
        assert len(hits) == 2
        mid = hits[0]["id"]
        s, b = await req(api, "DELETE", f"/v1/history/{mid}")
        out = json.loads(b)
        assert s == 200 and out["removed"][0]["id"] == mid
        s, b = await req(api, "GET", "/v1/history/search?q=zebra")
        assert len(json.loads(b)["messages"]) == 1       # index cleaned
        s, _ = await req(api, "DELETE", f"/v1/history/{mid}")
        assert s == 404
        s, b = await req(api, "POST", "/v1/history/restore",
                         {"messages": out["removed"]})
        assert json.loads(b)["restored"] == 1
        s, b = await req(api, "GET", "/v1/history/search?q=zebra")
        assert len(json.loads(b)["messages"]) == 2
        await api.stop()
    run(go())


def test_history_delete_by_day(tmp_path):
    import time as _t
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        api.record_user("old note pineapple")
        api.store.db.execute("UPDATE app_history SET ts=?",
                             (_t.mktime((2026, 1, 5, 12, 0, 0, 0, 0, -1)),))
        api.store.db.commit()
        api.record_user("today note pineapple")
        s, b = await req(api, "DELETE", "/v1/history?day=2026-01-05")
        assert s == 200 and len(json.loads(b)["removed"]) == 1
        s, b = await req(api, "GET", "/v1/history")
        texts = [m["text"] for m in json.loads(b)["messages"]]
        assert texts == ["today note pineapple"]
        s, _ = await req(api, "DELETE", "/v1/history?day=nope")
        assert s == 400
        await api.stop()
    run(go())


def test_reply_event_carries_usage_and_reasoning(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        api.reply_meta = lambda: {"usage": {"used": 120, "limit": 8000},
                                  "reasoning": "thought about it"}
        api.emit("reply", text="hi")
        s, b = await req(api, "GET", "/v1/history")
        m = json.loads(b)["messages"][-1]
        assert m["usage"] == {"used": 120, "limit": 8000}
        assert m["reasoning"] == "thought about it"
        await api.stop()


def test_goal_endpoints(tmp_path):
    async def go():
        goals = {}
        next_id = [1]

        def on_goal(action, payload):
            if action == "list":
                return {"ok": True,
                        "goals": list(reversed(list(goals.values())))}
            if action == "add":
                text = (payload or {}).get("text") or ""
                if not text.strip():
                    raise ValueError("text is required")
                g = {"id": next_id[0], "text": text.strip(),
                     "status": "active", "steps_left": 40,
                     "minutes_left": 180.0, "task_id": None, "note": None}
                goals[g["id"]] = g
                next_id[0] += 1
                return {"ok": True, "goal": g}
            if action == "stop":
                g = goals.get((payload or {}).get("id"))
                if g is None:
                    return None
                g["status"] = "stopped"
                return {"ok": True, "goal": g}
            return None

        api, _ = make(tmp_path, on_goal=on_goal)
        await api.start()
        s, b = await req(api, "POST", "/v1/goal",
                         {"text": "learn Spanish", "steps": 10})
        d = json.loads(b)
        assert s == 200 and d["ok"] and d["goal"]["id"] == 1
        assert d["goal"]["status"] == "active"
        s, b = await req(api, "POST", "/v1/goal", {"text": "  "})
        assert s == 400
        s, b = await req(api, "GET", "/v1/goal")
        d = json.loads(b)
        assert s == 200 and len(d["goals"]) == 1
        s, b = await req(api, "DELETE", "/v1/goal?id=1")
        d = json.loads(b)
        assert s == 200 and d["goal"]["status"] == "stopped"
        s, b = await req(api, "DELETE", "/v1/goal?id=99")
        assert s == 404
        s, _ = await req(api, "DELETE", "/v1/goal")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/goal", token=None)
        assert s == 401
        s, _ = await req(api, "PUT", "/v1/goal", {"text": "x"})
        assert s == 405
        await api.stop()
        # no goal hook wired -> 404
        api2, _ = make(tmp_path)
        await api2.start()
        s, _ = await req(api2, "GET", "/v1/goal")
        assert s == 404
        await api2.stop()
    run(go())

def test_history_delete_day_works_without_a_tz_database(tmp_path, monkeypatch):
    import zoneinfo
    def boom(*a, **k):
        raise zoneinfo.ZoneInfoNotFoundError("no tzdata")
    monkeypatch.setattr(zoneinfo, "ZoneInfo", boom)
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        api.record_user("note")
        import time as _t
        s, b = await req(api, "DELETE", "/v1/history?day=" + _t.strftime("%Y-%m-%d"))
        assert s == 200, b
        s, _ = await req(api, "DELETE", "/v1/history?day=nope")
        assert s == 400
        await api.stop()
    run(go())


def test_live_state_ask_streams_no_text_before_a_tool_ran():
    import asyncio
    from types import SimpleNamespace
    from stick.agent import Stick
    sent = []

    async def inner(msgs, **kw):
        kw["_on_delta"]("Files in Download: old.hprof (7 items)")
        return {"content": "x"}
    fake = SimpleNamespace(
        _emit_app=lambda type_, **kw: sent.append((type_, kw)),
        appapi=object(), llm=SimpleNamespace(fast=False),
        _chat_inner=inner, _hold_front_text=True,
        _front_live_tool=False, _delegated_this_turn=False)
    asyncio.run(Stick._chat(fake, [], _stream_app=True))
    assert not [e for e in sent if e[0] == "delta"]
    fake._hold_front_text = False       # any other ask still streams
    asyncio.run(Stick._chat(fake, [], _stream_app=True))
    assert [e for e in sent if e[0] == "delta"]


def test_pause_with_paused_false_resumes(tmp_path):
    seen = []

    def ctl(action):
        seen.append(action)
        return {}

    async def go():
        api, _ = make(tmp_path, on_control=ctl)
        await api.start()
        s, _ = await req(api, "POST", "/v1/pause", {"paused": False})
        assert s == 200
        s, _ = await req(api, "POST", "/v1/pause", {"paused": True})
        s, _ = await req(api, "POST", "/v1/pause")
        await api.stop()
    run(go())
    assert seen == ["resume", "pause", "pause"], seen


def test_react_event_names_the_owner_message_not_an_agent_bubble(tmp_path):
    from stick.mirror import MirrorTG

    class Real:
        async def react(self, mid, emoji):
            return None

    async def go():
        api, got = make(tmp_path)
        await api.start()
        s, b0 = await req(api, "POST", "/v1/message", {"text": "hi"})
        assert s == 202
        sent_id = json.loads(b0)["msg_id"]
        await asyncio.sleep(0.05)
        mid = got[0]["message_id"]
        assert mid < 0
        m = MirrorTG(Real(), api)
        await m.react(mid, "👌")
        await m.send("Hi.", reply_to=mid)
        ev = [json.loads(r[0]) for r in api.store.db.execute(
            "SELECT payload FROM app_outbox WHERE type='react'")]
        hist = json.loads((await req(api, "GET", "/v1/history"))[1])["messages"]
        user = [h for h in hist if h["role"] == "user"][0]
        assert ev[0]["target"] == "user"
        assert ev[0]["msg_id"] == user["id"] == sent_id
        agent_ids = {h["id"] for h in hist if h["role"] == "agent"}
        assert ev[0]["msg_id"] not in agent_ids
        await api.stop()
    run(go())


def test_turn_events_carry_ms_timestamps_and_turn_ms():
    from types import SimpleNamespace
    from stick.agent import Stick
    sent = []

    async def inner(item):
        await asyncio.sleep(0.05)
    fake = SimpleNamespace(
        _emit_app=lambda t, **kw: sent.append((t, kw)),
        _front_tasks=set(), _stopped_tasks=set(), _handle_inner=inner,
        _hist_of=lambda m: None, _end_turn=lambda o, t0: Stick._end_turn(fake, o, t0),
        # the real key function, not a stub: _end_turn calls it before
        # it can emit anything, so a fake without it failed on an
        # AttributeError instead of on the events it is about
        _origin_key=Stick._origin_key,
        cfg=SimpleNamespace(_loaded_from=""),
        trace=lambda *a, **kw: None,
        store=SimpleNamespace(open_tasks_of=lambda o: []))
    # the config-generation boundary _turn now opens on (row 104), the real
    # methods rather than stubs: a fake without them failed on AttributeError
    # instead of on the events this test is about
    fake._generation_open = lambda item: Stick._generation_open(fake, item)
    fake._generation_close = lambda: Stick._generation_close(fake)
    # the post-turn review spawn _end_turn now ends on (row 17), the real
    # method: with no auto_memory on this fake config it spawns nothing
    fake._spawn_turn_review = lambda: Stick._spawn_turn_review(fake)

    async def go():
        await Stick._turn(fake, {"text": "hi"})
    run(go())
    (t0, a), (t1, b) = sent
    assert (t0, t1) == ("turn_start", "turn_end")
    assert b["ts_ms"] >= a["ts_ms"] and b["turn_ms"] >= 40
    assert b["ts_ms"] - a["ts_ms"] >= 40


def test_events_of_one_owner_message_carry_its_msg_id(tmp_path):
    """turn_start/turn_end/tool_call/reasoning inside a turn, and the
    worker's tool calls for a task that message started, share msg_id."""
    from types import SimpleNamespace
    from stick import agent as A

    async def go():
        api, got = make(tmp_path)
        await api.start()
        s, b0 = await req(api, "POST", "/v1/message", {"text": "list files"})
        sent_id = json.loads(b0)["msg_id"]
        await asyncio.sleep(0.05)
        mid = got[0]["message_id"]
        fake = SimpleNamespace(appapi=api, _front_tasks=set(),
                               _stopped_tasks=set())
        fake._emit_app = lambda t, **kw: A.Stick._emit_app(fake, t, **kw)
        fake._hist_of = lambda m: A.Stick._hist_of(fake, m)
        fake.store = api.store
        fake._end_turn = lambda o, t0: A.Stick._end_turn(fake, o, t0)
        # _end_turn's first call is the origin key; a fake without it
        # failed on AttributeError, not on the msg_id it is about
        fake._origin_key = A.Stick._origin_key
        # the config-generation boundary, the real methods (row 104)
        fake._generation_open = lambda item: A.Stick._generation_open(fake, item)
        fake._generation_close = lambda: A.Stick._generation_close(fake)
        fake.cfg = SimpleNamespace(_loaded_from="")
        fake.trace = lambda *a, **kw: None
        # the real post-turn review spawn (row 17); no auto_memory here, so
        # it spawns nothing and the events are the only thing under test
        fake._spawn_turn_review = lambda: A.Stick._spawn_turn_review(fake)

        async def inner(item):
            fake._emit_app("tool_call", name="shell", ok=True)
            fake._emit_app("reasoning", text="thinking")
            fake._emit_app("reply", text="done")
        fake._handle_inner = inner
        await A.Stick._turn(fake, {"text": "list files", "message_id": mid})
        rows = [(r[0], json.loads(r[1])) for r in api.store.db.execute(
            "SELECT type, payload FROM app_outbox ORDER BY seq")]
        by = {t: p for t, p in rows}
        for t in ("turn_start", "turn_end", "tool_call", "reasoning"):
            assert by[t]["msg_id"] == sent_id, t
        assert "msg_id" not in by["reply"]
        # outside a turn nothing is tagged
        fake._emit_app("tool_call", name="x", ok=True)
        last = json.loads(api.store.db.execute(
            "SELECT payload FROM app_outbox ORDER BY seq DESC LIMIT 1"
        ).fetchone()[0])
        assert "msg_id" not in last
        await api.stop()
    run(go())


def test_history_search_treats_what_he_typed_as_text(tmp_path):
    """History search is AND, and it stays AND (main 12-19): what the shared
    helper gives it is safety, not a wider answer. A hyphenated code is a
    phrase instead of a NOT, and an operator he types is a character."""
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        api.emit("reply", text="the safe combination is 41-17-22")
        # the code, typed as he types it: before the helper this was
        # "41" NOT "17" NOT "22" and found nothing
        d = api.search("41-17-22")
        assert len(d["messages"]) == 1, d
        # a word that is not there still finds nothing: AND is unchanged
        assert api.search("41-17-22 bicycle")["messages"] == []
        # an operator he typed does not break the query, it is a word
        assert api.search("safe NOT combination")["messages"] == []
        assert len(api.search("safe combination")["messages"]) == 1
        # a quote he typed used to be passed straight into the MATCH and the
        # query was malformed: this is the input the old builder could not
        # survive, and it is a thing people type
        assert len(api.search('safe "combination"')["messages"]) == 1
        await api.stop()
    run(go())
