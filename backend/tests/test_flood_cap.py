"""A flood wait must not park the retry past our own stale deadline.

Our stale deadline is one hour. An uncapped "retry after 3600" therefore
schedules the retry after the row would already be pruned, so a platform
that says "come back in an hour" makes us drop the message without ever
retrying it once. Hermes caps the wait at fifteen minutes and adds a little
slack so the timer lands after the deadline rather than on it (12-16).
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

    async def post(method, **kw):
        raise RuntimeError(error)
    monkeypatch.setattr(tg, "_post", post)
    return tg, srv


def test_an_hour_long_flood_wait_is_capped_inside_our_deadline(
        tmp_path, monkeypatch, clock):
    tg, srv = _tg(tmp_path, monkeypatch,
                  "429 Too Many Requests: retry after 3600")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        wait = tg._outbox[0]["next_at"] - T0
        assert wait <= T.FLOOD_CAP + T.FLOOD_SLACK + 1, wait
        # and it is inside the stale deadline, which is the point
        assert wait < T.OUTBOX_STALE, (wait, T.OUTBOX_STALE)
    finally:
        srv.stop()


def test_the_platforms_short_wait_is_still_honoured(tmp_path, monkeypatch,
                                                   clock):
    tg, srv = _tg(tmp_path, monkeypatch,
                  "429 Too Many Requests: retry after 12")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        wait = tg._outbox[0]["next_at"] - T0
        assert 12 <= wait <= 12 + T.FLOOD_SLACK + 1, wait
    finally:
        srv.stop()


def test_a_capped_flood_wait_is_actually_retried_before_the_deadline(
        tmp_path, monkeypatch, clock):
    """The loss case: with the cap the message gets its retry; without it
    the row is pruned first and the message is gone."""
    tried = []

    app, srv = make_app(tmp_path, {})
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

        async def post(method, **kw):
            tried.append(T.time.time())
            raise RuntimeError("429 Too Many Requests: retry after 3600")
        monkeypatch.setattr(tg, "_post", post)
        asyncio.run(tg.send("the answer"))
        while clock.now < T0 + T.OUTBOX_STALE:
            clock.now += 60.0
            asyncio.run(tg._flush_outbox())
        row = [r for r in tg.deliveries() if r["kind"] == "text"][0]
        assert row["attempts"] >= 2, row     # it was retried, not just parked
    finally:
        srv.stop()
