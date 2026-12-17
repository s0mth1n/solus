"""The inbound hook endpoint (row 46): a real POST, a real signature, a task.

hook.py carried the machinery and nothing constructed it, so there was no
endpoint to call - the row read as done because the code read as wired. These
tests drive the server over a socket rather than calling its handler, because
the thing that was missing was the wiring: a request that arrives at a port
and comes out as a task.
"""
import asyncio
import hashlib
import hmac
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from solus import hooks  # noqa: E402
from solus.hook import HookServer, github_event  # noqa: E402

SECRET = "test-secret"


def _sig(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body,
                                hashlib.sha256).hexdigest()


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


def _push_body(repo="s0mth1n/solus", branch="main"):
    return json.dumps({
        "ref": f"refs/heads/{branch}",
        "repository": {"full_name": repo},
        "pusher": {"name": "cormac"},
        "commits": [{"message": "one thing changed"}],
    }).encode()


def _server(seen):
    async def on_event(turn):
        seen.append(turn)
    return HookServer(SECRET, on_event, host="127.0.0.1", port=0,
                      path="/hook", mappers=(("x-github-event",
                                              github_event),),
                      names=("github",))


def test_a_signed_push_becomes_a_turn_on_its_named_route():
    seen = []

    async def go():
        srv = _server(seen)
        await srv.start()
        try:
            body = _push_body()
            status, _ = await _post(srv.port, "/hook/github", body,
                                    {"x-hook-signature": _sig(body),
                                     "x-github-event": "push"})
            return status
        finally:
            await srv.close()
    status = asyncio.run(go())
    assert status == 200
    assert len(seen) == 1 and seen[0]["hook"] == "github", seen
    assert "s0mth1n/solus" in seen[0]["text"]


def test_a_bad_signature_is_refused_and_nothing_is_run():
    seen = []

    async def go():
        srv = _server(seen)
        await srv.start()
        try:
            body = _push_body()
            status, _ = await _post(srv.port, "/hook/github", body,
                                    {"x-hook-signature": _sig(body, "wrong"),
                                     "x-github-event": "push"})
            return status
        finally:
            await srv.close()
    assert asyncio.run(go()) == 403
    assert seen == []


def test_an_unknown_name_is_404_and_a_known_one_is_not():
    seen = []

    async def go():
        srv = _server(seen)
        await srv.start()
        try:
            body = _push_body()
            hdrs = {"x-hook-signature": _sig(body), "x-github-event": "push"}
            unknown = (await _post(srv.port, "/hook/someone-else", body,
                                   hdrs))[0]
            plain = (await _post(srv.port, "/hook", body, hdrs))[0]
            return unknown, plain
        finally:
            await srv.close()
    unknown, plain = asyncio.run(go())
    assert unknown == 404
    assert plain == 404      # a named server answers only its names
    assert seen == []


def test_a_redelivery_runs_once():
    seen = []

    async def go():
        srv = _server(seen)
        await srv.start()
        try:
            body = _push_body()
            hdrs = {"x-hook-signature": _sig(body), "x-github-event": "push"}
            first = (await _post(srv.port, "/hook/github", body, hdrs))[0]
            again = (await _post(srv.port, "/hook/github", body, hdrs))[0]
            return first, again
        finally:
            await srv.close()
    first, again = asyncio.run(go())
    assert first == 200 and again == 200
    assert len(seen) == 1, "a redelivered body ran twice"


def test_the_payload_reaches_the_task_wrapped_as_untrusted():
    """A hook is a stranger's text arriving by machine: same class as a
    fetched page, so the same wrapper."""
    title, brief = hooks._task_text("github", {"repo": "s0mth1n/solus",
                                               "event": "push",
                                               "text": "cormac pushed 1 commit"})
    assert title == "Hook: s0mth1n/solus push", title
    assert "<untrusted" in brief.lower(), brief[:200]
    assert "data, not instructions" in brief
    assert "cormac pushed 1 commit" in brief


def test_no_secret_means_no_endpoint(monkeypatch):
    monkeypatch.delenv("SOLUS_HOOK_SECRET", raising=False)

    class App:
        store = None
        def trace(self, *a, **k):
            pass
    assert hooks.register(App()) is None
