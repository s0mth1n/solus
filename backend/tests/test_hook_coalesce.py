"""A burst of hook deliveries becomes one turn (row 46, #148).

Hermes coalesces a burst of deliveries for one source into a single turn
(gateway/platforms/webhook_coalesce.py), and its MCP bridge lets a server's
events arrive on the same webhook path (webhook_mcp_events.py). Neither was
here: every delivery became its own task, so a provider that retries a push
five times in a second woke the agent five times.

These drive the real wiring - solus/hooks.py building solus/hook.HookServer
over a socket - because the thing being tested is where the coalescing sits:
after the signature, before the turn.
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from solus import hooks  # noqa: E402
from solus.hook import sign_body  # noqa: E402

SECRET = "test-secret"


class App:
    """The two things hooks.py uses: a place to delegate and a trace."""

    def __init__(self):
        self.store = None
        self.turns = []

    async def _delegate_fresh(self, title, brief):
        self.turns.append((title, brief))
        return (len(self.turns), True)

    def trace(self, *a, **k):
        pass


def _sig(body: bytes, secret: str = SECRET) -> dict:
    ts = int(time.time())
    return {"x-hook-signature": sign_body(ts, body, secret),
            "x-hook-timestamp": str(ts)}


def _push(message="one thing changed") -> bytes:
    return json.dumps({
        "ref": "refs/heads/main",
        "repository": {"full_name": "s0mth1n/solus"},
        "pusher": {"name": "cormac"},
        "commits": [{"message": message}],
    }).encode()


async def _post(port, path, body: bytes, headers=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = [f"POST {path} HTTP/1.1", "Host: localhost",
            f"Content-Length: {len(body)}"]
    for k, v in (headers or {}).items():
        head.append(f"{k}: {v}")
    writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + body)
    await writer.drain()
    raw = await reader.read(4096)
    writer.close()
    status = int(raw.split(b" ", 2)[1])
    return status, raw.split(b"\r\n\r\n", 1)[-1]


def _env(monkeypatch, **kw):
    monkeypatch.setenv("SOLUS_HOOK_SECRET", SECRET)
    monkeypatch.setenv("SOLUS_HOOK_NAMES", "github")
    # Any free port, so the tests can run side by side under -n 4.
    monkeypatch.setenv("SOLUS_HOOK_PORT", "0")
    for k, v in kw.items():
        monkeypatch.setenv(k, str(v))


def test_five_deliveries_inside_the_window_make_one_turn_in_order(monkeypatch):
    """The ask in #148, literally: five deliveries, one turn, all five payloads
    in the order they arrived."""
    _env(monkeypatch, SOLUS_HOOK_COALESCE_WINDOW=60)

    async def go():
        app = App()
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            for i in range(5):
                body = _push(f"change number {i}")
                status, _ = await _post(srv.port, "/hook/github", body,
                                        {**_sig(body),
                                         "x-github-event": "push"})
                assert status == 200, status
        finally:
            await hooks.stop(app)
        return app.turns

    turns = asyncio.run(go())
    assert len(turns) == 1, f"five deliveries made {len(turns)} turns"
    brief = turns[0][1]
    places = [brief.find(f"change number {i}") for i in range(5)]
    assert all(p >= 0 for p in places), brief[:800]
    assert places == sorted(places), f"out of order: {places}"
    assert brief.count("<untrusted") == 1, "one turn, one untrusted block"


def test_the_window_flushes_without_a_shutdown(monkeypatch):
    """A batch goes out on its own timer, not only when the agent stops."""
    _env(monkeypatch, SOLUS_HOOK_COALESCE_WINDOW=0.05)

    async def go():
        app = App()
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            for i in range(3):
                body = _push(f"timer {i}")
                await _post(srv.port, "/hook/github", body,
                            {**_sig(body), "x-github-event": "push"})
            await asyncio.sleep(0.4)
            early = list(app.turns)
        finally:
            await hooks.stop(app)
        return early, app.turns

    early, after = asyncio.run(go())
    assert len(early) == 1, f"the timer did not flush: {len(early)} turns"
    assert len(after) == 1, "the flush repeated on shutdown"
    assert "timer 0" in early[0][1] and "timer 2" in early[0][1]


def test_an_unsigned_delivery_is_refused_and_never_coalesced(monkeypatch):
    """The signature runs before the queue, so a stranger's body cannot ride
    along in the turn a real delivery starts."""
    _env(monkeypatch, SOLUS_HOOK_COALESCE_WINDOW=60)

    async def go():
        app = App()
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            bad = _push("unsigned stranger")
            status, _ = await _post(srv.port, "/hook/github", bad,
                                    {**_sig(bad, "wrong"),
                                     "x-github-event": "push"})
            assert status == 403, status
            good = _push("the real push")
            status, _ = await _post(srv.port, "/hook/github", good,
                                    {**_sig(good),
                                     "x-github-event": "push"})
            assert status == 200, status
        finally:
            await hooks.stop(app)
        return app.turns

    turns = asyncio.run(go())
    assert len(turns) == 1, turns
    assert "the real push" in turns[0][1]
    assert "unsigned stranger" not in turns[0][1], "a refused body was batched"


def test_a_full_queue_refuses_and_the_refused_delivery_is_not_recorded(
        monkeypatch):
    """An honest refusal: 503 means the sender retries, so the delivery must
    not be marked seen - a 200 duplicate on the retry would lose it."""
    _env(monkeypatch, SOLUS_HOOK_COALESCE_WINDOW=60,
         SOLUS_HOOK_COALESCE_QUEUE=1)

    async def go():
        app = App()
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            first = _push("the one the queue took")
            s1, _ = await _post(srv.port, "/hook/github", first,
                                {**_sig(first), "x-github-event": "push"})
            second = _push("the one the queue refused")
            s2, _ = await _post(srv.port, "/hook/github", second,
                                {**_sig(second), "x-github-event": "push"})
            await hooks.flush(app)
            s3, payload = await _post(srv.port, "/hook/github", second,
                                      {**_sig(second),
                                       "x-github-event": "push"})
            verdict = json.loads(payload).get("status")
        finally:
            await hooks.stop(app)
        return s1, s2, s3, verdict, app.turns

    s1, s2, s3, verdict, turns = asyncio.run(go())
    assert (s1, s2) == (200, 503), (s1, s2)
    assert s3 == 200 and verdict == "ok", (s3, verdict)
    assert len(turns) == 2, turns
    assert "the one the queue took" in turns[0][1]
    assert "the one the queue refused" in turns[1][1]


def test_an_mcp_event_is_404_while_the_bridge_is_off(monkeypatch):
    """Off by default means the route does not exist, the same way no secret
    means no endpoint at all."""
    _env(monkeypatch)
    monkeypatch.delenv("SOLUS_HOOK_MCP", raising=False)
    assert "mcp" not in hooks.names()

    async def go():
        app = App()
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            body = json.dumps({"server": "files",
                               "method": "notifications/tools/list_changed",
                               "params": {}}).encode()
            status, _ = await _post(srv.port, "/hook/mcp", body,
                                    {**_sig(body), "x-mcp-event":
                                     "notifications/tools/list_changed"})
        finally:
            await hooks.stop(app)
        return status, app.turns

    status, turns = asyncio.run(go())
    assert status == 404, status
    assert turns == []


def test_an_mcp_event_reaches_the_same_coalescing_path(monkeypatch):
    """With the bridge on, a server's events arrive at POST /hook/mcp and are
    batched like any other delivery - the same queue, the same one turn."""
    _env(monkeypatch, SOLUS_HOOK_COALESCE_WINDOW=60, SOLUS_HOOK_MCP=1)
    assert "mcp" in hooks.names()

    async def go():
        app = App()
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            for i in range(2):
                body = json.dumps({
                    "server": "files",
                    "method": "notifications/resources/updated",
                    "params": {"uri": f"file:///tmp/doc{i}.md"}}).encode()
                status, _ = await _post(
                    srv.port, "/hook/mcp", body,
                    {**_sig(body),
                     "x-mcp-event": "notifications/resources/updated"})
                assert status == 200, status
        finally:
            await hooks.stop(app)
        return app.turns

    turns = asyncio.run(go())
    assert len(turns) == 1, f"two MCP events made {len(turns)} turns"
    brief = turns[0][1]
    assert "doc0.md" in brief and "doc1.md" in brief, brief[:800]
    assert "files" in brief, brief[:800]
