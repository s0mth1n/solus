"""A real push arrives as a turn.

The endpoint already authenticated and deduped; this is the adapter and the
event-to-turn mapping that make it a feature rather than plumbing. Driven
end to end over the socket with a GitHub-shaped body (12-16).
"""

import asyncio
import hashlib
import hmac
import json

from solus import hook as H
from solus.store import Store

SECRET = "s3cret"
PUSH = {
    "ref": "refs/heads/main",
    "repository": {"full_name": "s0mth1n/solus"},
    "pusher": {"name": "cormac"},
    "compare": "https://github.com/s0mth1n/solus/compare/a...b",
    "commits": [{"message": "fix: the delivery ledger\n\nlonger body"},
                {"message": "test: the cap"}],
}


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


async def post(port, body, event="push"):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    head = (f"POST /hook HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n"
            f"X-Hook-Signature: {sign(body)}\r\nX-GitHub-Event: {event}\r\n"
            f"Connection: close\r\n\r\n")
    w.write(head.encode() + body)
    await w.drain()
    raw = await r.read()
    return raw.split(b" ")[1].decode(), raw.split(b"\r\n\r\n", 1)[1]


def test_a_push_arrives_as_a_turn(tmp_path):
    async def go():
        got = []

        async def on_turn(turn):
            got.append(turn)
        srv = H.HookServer(SECRET, on_turn, store=Store(str(tmp_path)),
                           port=0, mappers=[("x-github-event", H.github_event)])
        await srv.start()
        try:
            status, body = await post(srv.port, json.dumps(PUSH).encode())
            assert status == "200", (status, body)
            assert json.loads(body)["status"] == "ok", body
        finally:
            await srv.close()
        assert len(got) == 1, got
        turn = got[0]
        assert turn["source"] == "github" and turn["event"] == "push"
        assert "s0mth1n/solus" in turn["text"] and "main" in turn["text"]
        assert "cormac" in turn["text"] and "fix: the delivery ledger" in turn["text"]
        # the first line of the message only, not the whole body
        assert "longer body" not in turn["text"]
    asyncio.run(go())


def test_an_event_we_do_not_act_on_is_acked_not_turned(tmp_path):
    async def go():
        got = []

        async def on_turn(turn):
            got.append(turn)
        srv = H.HookServer(SECRET, on_turn, store=Store(str(tmp_path)),
                           port=0, mappers=[("x-github-event", H.github_event)])
        await srv.start()
        try:
            status, body = await post(srv.port, json.dumps({"zen": "hi"}).encode(),
                                      event="ping")
            assert status == "200", (status, body)
            assert json.loads(body)["status"] == "ignored", body
        finally:
            await srv.close()
        assert got == [], got
    asyncio.run(go())


def test_a_branch_delete_with_no_commits_is_not_a_turn():
    assert H.github_event("push", {**PUSH, "commits": [], "deleted": True}) is None
