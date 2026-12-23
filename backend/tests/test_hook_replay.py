"""A captured delivery cannot be presented again later.

The signature covers the timestamp and the body (signed_bytes), so a replay
either carries the old timestamp, which is outside HOOK_WINDOW and refused, or
a new one, which no longer matches the signature. Before 12-18 the signature
covered the body alone and the only thing bounding a replay was the
store-backed dedupe: empty after a restart when there is no store, holding 2000
entries, and answering 200 "duplicate" rather than refusing.

The test that matters is the first one: a delivery that was valid, presented
again later, refused.
"""

import asyncio
import json

from stick import hook as H
from stick.store import Store

SECRET = "s3cret"
# HOOK_WINDOW + 1, written out rather than derived: a test that advances its own
# clock by the constant it is testing cannot notice that constant being removed.
LATER = 301
BODY = b'{"event":"push","repository":{"full_name":"s0mth1n/solus"},' \
       b'"ref":"refs/heads/main","commits":[{"message":"one"}]}'


def run(coro):
    return asyncio.run(coro)


async def http(port, body=b"", headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    h = {"Host": "x", "Content-Length": str(len(body))}
    h.update(headers or {})
    w.write((f"POST /hook HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + body)
    await w.drain()
    raw = await r.read()
    head, _, payload = raw.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), payload


def make(tmp_path, got=None, store=True):
    got = [] if got is None else got

    async def on_event(payload):
        got.append(payload)

    srv = H.HookServer(SECRET, on_event,
                       store=Store(str(tmp_path)) if store else None,
                       port=0, rate=50)
    return srv, got


def delivery(ts):
    """The two headers a sender puts on one delivery, for a given clock."""
    return {"X-Hook-Signature": H.sign_body(ts, BODY, SECRET),
            "X-Hook-Timestamp": str(ts)}


def test_a_captured_delivery_replayed_later_is_refused(tmp_path, monkeypatch):
    """THE ONE THAT MATTERS. Valid now, the same bytes later, refused."""
    clock = {"t": 1_700_000_000.0}
    monkeypatch.setattr(H, "time", type("T", (), {"time": staticmethod(
        lambda: clock["t"])}))
    hdrs = delivery(int(clock["t"]))

    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            first, payload = await http(srv.port, BODY, hdrs)
            assert first == 200, (first, payload)
            assert json.loads(payload)["status"] == "ok"
            # the same delivery, presented again after the window
            clock["t"] += LATER
            again, why = await http(srv.port, BODY, hdrs)
            assert again == 403, (again, why)
            assert why == b"stale timestamp", why
            assert len(got) == 1, got
        finally:
            await srv.close()

    run(go())


def test_a_replay_after_a_restart_is_refused_without_a_store(tmp_path,
                                                             monkeypatch):
    """The dedupe is the second line, not the first: with no store it is empty
    after a restart, and the window still refuses the old delivery."""
    clock = {"t": 1_700_000_000.0}
    monkeypatch.setattr(H, "time", type("T", (), {"time": staticmethod(
        lambda: clock["t"])}))
    hdrs = delivery(int(clock["t"]))

    async def go():
        first_srv, got = make(tmp_path, store=False)
        await first_srv.start()
        try:
            first, _ = await http(first_srv.port, BODY, hdrs)
            assert first == 200
        finally:
            await first_srv.close()
        clock["t"] += LATER
        second_srv, got2 = make(tmp_path, store=False)
        await second_srv.start()
        try:
            again, why = await http(second_srv.port, BODY, hdrs)
            assert again == 403, (again, why)
            assert got2 == [], got2
        finally:
            await second_srv.close()

    run(go())


def test_re_dating_a_captured_delivery_breaks_the_signature(tmp_path,
                                                           monkeypatch):
    """A fresh timestamp header with the old signature: the timestamp is
    signed, so this cannot work."""
    clock = {"t": 1_700_000_000.0}
    monkeypatch.setattr(H, "time", type("T", (), {"time": staticmethod(
        lambda: clock["t"])}))
    old = delivery(int(clock["t"]))

    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            assert (await http(srv.port, BODY, old))[0] == 200
            clock["t"] += LATER
            redated = dict(old, **{"X-Hook-Timestamp": str(int(clock["t"]))})
            again, why = await http(srv.port, BODY, redated)
            assert again == 403, (again, why)
            assert why == b"bad signature", why
            assert len(got) == 1, got
        finally:
            await srv.close()

    run(go())


def test_a_delivery_with_no_timestamp_is_refused(tmp_path):
    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            signed_only = {"X-Hook-Signature": "sha256=" + "0" * 64}
            status, why = await http(srv.port, BODY, signed_only)
            assert status == 403 and why == b"bad signature", (status, why)
            assert got == []
        finally:
            await srv.close()

    run(go())


def test_a_delivery_from_the_far_future_is_refused(tmp_path, monkeypatch):
    clock = {"t": 1_700_000_000.0}
    monkeypatch.setattr(H, "time", type("T", (), {"time": staticmethod(
        lambda: clock["t"])}))
    ahead = delivery(int(clock["t"]) + LATER + 60)

    async def go():
        srv, got = make(tmp_path)
        await srv.start()
        try:
            status, why = await http(srv.port, BODY, ahead)
            assert status == 403 and why == b"stale timestamp", (status, why)
            assert got == []
        finally:
            await srv.close()

    run(go())


def test_the_window_is_symmetric_and_bounded():
    now = 1_700_000_000.0
    assert H.HOOK_WINDOW == 300, "the window the tests below assume"
    assert H.timestamp_ok(now, now)
    assert H.timestamp_ok(now - H.HOOK_WINDOW, now)
    assert H.timestamp_ok(now + H.HOOK_WINDOW, now)
    assert not H.timestamp_ok(now - H.HOOK_WINDOW - 1, now)
    assert not H.timestamp_ok(now + H.HOOK_WINDOW + 1, now)
    assert not H.timestamp_ok("", now)
    assert not H.timestamp_ok("not-a-number", now)
