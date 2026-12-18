"""One authenticated POST /hook, ported from Hermes' webhook adapter.

The order is what the port is for: the body cap before reading and again
after, the signature before the rate limit, and the delivery recorded only
after the work is committed (12-16). Their test for the signature/rate-limit
ordering came with it.
"""

import asyncio
import hashlib
import hmac
import json
import time

from solus import hook as H
from solus.store import Store

SECRET = "s3cret"


def sign(body: bytes, secret: str = SECRET, ts=None) -> dict:
    """The headers a sender puts on a delivery.

    Since 12-18 the timestamp is inside the signature, so a captured delivery
    cannot be re-dated and one outside the window is refused. A sender builds
    both headers from one number, which is why this returns the pair.
    """
    ts = int(time.time()) if ts is None else int(ts)
    return {"X-Hook-Signature": H.sign_body(ts, body, secret),
            "X-Hook-Timestamp": str(ts)}


async def http(port, method="POST", path="/hook", body=b"", headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    h = {"Host": "x", "Content-Length": str(len(body))}
    h.update(headers or {})
    w.write((f"{method} {path} HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + body)
    await w.drain()
    try:
        raw = await r.read()
    except ConnectionResetError:
        return 0, b""
    head, _, payload = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, payload


def run(coro):
    return asyncio.run(coro)


def make(tmp_path, **kw):
    got = []
    kw.setdefault("rate", 5)
    srv = H.HookServer(SECRET, lambda payload: _record(got, payload),
                       store=Store(str(tmp_path)), port=0, **kw)
    return srv, got


async def _record(got, payload):
    got.append(payload)


def test_a_bad_signature_never_consumes_the_rate_limit(tmp_path):
    """Hermes' ordering: auth first, so a stranger cannot spend the budget
    the real sender needs."""
    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            for _ in range(6):            # more than the limit, all unsigned
                status, _ = await http(srv.port, body=b'{"a":1}')
                assert status == 403, status
            body = b'{"real":true}'
            status, payload = await http(
                srv.port, body=body, headers=sign(body))
            assert status == 200, (status, payload)
            assert got == [{"real": True}], got
        finally:
            await srv.close()
    run(go())


def test_a_body_over_the_cap_is_refused_before_it_is_read(tmp_path):
    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            big = b"x" * (H.HOOK_MAX_BODY + 10)
            status, _ = await http(
                srv.port, body=big,
                headers=sign(big))
            # 413, or a reset when the client was still writing a body we
            # refused to read: either way nothing was dispatched
            assert status in (413, 0), status
            assert got == [], got
            assert srv._seen == {}, srv._seen
        finally:
            await srv.close()
    run(go())


def test_the_same_signed_body_twice_is_one_delivery(tmp_path):
    """The id is a digest of the signed bytes, so a redelivery is recognised
    even when the provider sends no id header at all."""
    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            body = b'{"event":"push"}'
            first, p1 = await http(
                srv.port, body=body, headers=sign(body))
            second, p2 = await http(
                srv.port, body=body, headers=sign(body))
            assert (first, second) == (200, 200)
            assert json.loads(p2)["status"] == "duplicate", p2
            assert json.loads(p1)["status"] == "ok", p1
            assert len(got) == 1, got
        finally:
            await srv.close()
    run(go())


def test_nothing_committed_means_503_and_the_retry_is_accepted(tmp_path):
    """The difference between a provider retrying and an event vanishing."""
    async def go():
        got = []
        state = {"refuse": True}

        async def on_event(payload):
            if state["refuse"]:
                raise H.Refused()
            got.append(payload)

        srv = H.HookServer(SECRET, on_event, store=Store(str(tmp_path)),
                           port=0, rate=5)
        await srv.start()
        try:
            body = b'{"event":"push"}'
            status, _ = await http(
                srv.port, body=body, headers=sign(body))
            assert status == 503, status
            state["refuse"] = False
            status, payload = await http(
                srv.port, body=body, headers=sign(body))
            assert status == 200, (status, payload)
            assert json.loads(payload)["status"] == "ok", payload
            assert len(got) == 1, got
        finally:
            await srv.close()
    run(go())


def test_a_wrong_path_or_method_is_not_a_delivery(tmp_path):
    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            body = b"{}"
            status, _ = await http(srv.port, path="/other", body=body,
                                   headers=sign(body))
            assert status == 404, status
            status, _ = await http(srv.port, method="GET", body=b"")
            assert status == 405, status
            assert got == [], got
        finally:
            await srv.close()
    run(go())
