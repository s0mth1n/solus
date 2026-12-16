"""The four classes, and the deadline the unknown class may not outlive.

Each class exists because a different thing is true about it: a flood wait
is a wait the platform chose, a reconnect is fixed by the adapter, a dead
target never succeeds, and an unclassified outage must never be able to
exhaust the attempt that would recover it (12-16).
"""

import asyncio

import pytest

from test_core import make_app
from solus import telegram as T

T0 = 1_000_000.0


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(T.time, "time", c)

    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)
    return c


def _tg(tmp_path, monkeypatch, error):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tries = []

    async def post(method, **kw):
        tries.append((T.time.time(),
                      str((kw.get("json") or {}).get("text") or "")))
        raise RuntimeError(error)
    monkeypatch.setattr(tg, "_post", post)
    return tg, tries, srv


def test_the_classes_are_told_apart():
    assert T.classify_send_error("Too Many Requests: retry after 12") == (
        "flood", 12.0)
    assert T.classify_send_error("429 flood wait 120") == ("flood", 120.0)
    assert T.classify_send_error("Connection reset by peer")[0] == "reconnect"
    assert T.classify_send_error("403 chat not found")[0] == "dead"
    # and it can say it does not know: a guess here is worse than none
    assert T.classify_send_error("kaboom") == ("unknown", 0.0)


def test_a_flood_wait_is_scheduled_at_the_platforms_own_deadline(
        tmp_path, monkeypatch, clock):
    tg, tries, srv = _tg(tmp_path, monkeypatch,
                         "429 Too Many Requests: retry after 120")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        nxt = tg._outbox[0]["next_at"]
        assert nxt >= T0 + 120, nxt                # not before the platform
        assert nxt <= T0 + 120 + T.FLOOD_SLACK + 1, nxt   # and not long after
    finally:
        srv.stop()


def test_a_reconnect_is_due_at_once(tmp_path, monkeypatch, clock):
    tg, tries, srv = _tg(tmp_path, monkeypatch, "connection reset by peer")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        assert tg._outbox[0]["next_at"] <= T0, tg._outbox[0]
    finally:
        srv.stop()


def test_a_dead_target_is_final_and_remembered(tmp_path, monkeypatch, clock):
    tg, tries, srv = _tg(tmp_path, monkeypatch, "403 chat not found")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        assert tg.target_dead(), "the dead target was not recorded"
        assert not [r for r in tg.deliveries() if r["state"] == "pending"], (
            tg.deliveries())
        assert [r for r in tg.deliveries() if r["state"] == "dead"], (
            tg.deliveries())
    finally:
        srv.stop()


def test_the_unknown_class_never_outlives_the_stale_deadline(
        tmp_path, monkeypatch, clock):
    """The whole policy in one case: an outage longer than the window must
    keep trying, and the last attempt must land before the deadline rather
    than after it - an attempt spent past the deadline recovers nothing."""
    tg, tries, srv = _tg(tmp_path, monkeypatch, "kaboom")
    try:
        asyncio.run(tg.send("the answer"))
        while clock.now < T0 + T.OUTBOX_STALE + 120:
            clock.now += 30.0
            asyncio.run(tg._flush_outbox())
        row = [r for r in tg.deliveries() if r["kind"] == "text"][0]
        assert row["state"] == "stale", row
        assert row["attempts"] >= 3, row          # it kept trying
        # nothing was offered to the channel after the deadline
        late = [t for t, text in tries
                if t > T0 + T.OUTBOX_STALE
                and text.strip().lower().startswith("the answer")]
        assert not late, late
    finally:
        srv.stop()
