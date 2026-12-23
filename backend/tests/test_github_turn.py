"""A real push arrives as a turn.

The endpoint already authenticated and deduped; this is the adapter and the
event-to-turn mapping that make it a feature rather than plumbing. Driven
end to end over the socket with a GitHub-shaped body (12-16).
"""

import asyncio
import json
import time

from stick import hook as H
from stick.store import Store

SECRET = "s3cret"
PUSH = {
    "ref": "refs/heads/main",
    "repository": {"full_name": "s0mth1n/solus"},
    "pusher": {"name": "tester"},
    "compare": "https://github.com/s0mth1n/solus/compare/a...b",
    "commits": [{"message": "fix: the delivery ledger\n\nlonger body"},
                {"message": "test: the cap"}],
}


def sign(body: bytes, ts: int | None = None) -> tuple:
    """The header pair a real sender puts on a delivery (12-18).

    The signature covers the timestamp AND the body (hook.signed_bytes), so a
    captured delivery cannot be re-dated. This helper signed the body alone
    until 12-19, which is exactly what the replay guard refuses - the three
    reds here were one stale helper, not three events. Both halves go through
    the product's own signer rather than a second HMAC in the test."""
    ts = int(time.time()) if ts is None else int(ts)
    return H.sign_body(ts, body, SECRET), str(ts)


async def post(port, body, event="push"):
    sig, ts = sign(body)
    r, w = await asyncio.open_connection("127.0.0.1", port)
    head = (f"POST /hook HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n"
            f"X-Hook-Signature: {sig}\r\nX-Hook-Timestamp: {ts}\r\n"
            f"X-GitHub-Event: {event}\r\n"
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
        assert "tester" in turn["text"] and "fix: the delivery ledger" in turn["text"]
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


def test_a_payload_we_cannot_render_is_ignored_not_retried(tmp_path):
    """503 would make the provider redeliver a body we can never render."""
    async def go():
        got = []

        async def on_turn(turn):
            got.append(turn)

        def broken(event, payload):
            raise ValueError("not a payload I understand")
        srv = H.HookServer(SECRET, on_turn, store=Store(str(tmp_path)),
                           port=0, mappers=[("x-github-event", broken)])
        await srv.start()
        try:
            status, body = await post(srv.port, b'{"what": "is this"}')
            assert status == "200", (status, body)
            assert json.loads(body)["status"] == "ignored", body
        finally:
            await srv.close()
        assert got == [], got
    asyncio.run(go())


def test_a_bad_signature_is_refused_before_any_mapper_runs(tmp_path):
    """Reachable from the internet: no signature, no door."""
    async def go():
        called = []

        def mapper(event, payload):
            called.append(event)
            return {"text": "should never be built"}
        srv = H.HookServer(SECRET, lambda t: None, store=Store(str(tmp_path)),
                           port=0, mappers=[("x-github-event", mapper)])
        await srv.start()
        try:
            r, w = await asyncio.open_connection("127.0.0.1", srv.port)
            body = b'{"ref":"refs/heads/main"}'
            w.write((f"POST /hook HTTP/1.1\r\nHost: x\r\n"
                     f"Content-Length: {len(body)}\r\n"
                     f"X-GitHub-Event: push\r\nConnection: close\r\n\r\n")
                    .encode() + body)
            await w.drain()
            raw = await r.read()
            assert raw.split(b" ")[1] == b"403", raw[:60]
        finally:
            await srv.close()
        assert called == [], called
    asyncio.run(go())
