"""The ledger has to say why a send failed, in the transport's own words.

A flood wait, a rate limit and a dead target want different answers, and a
retry policy that only ever hears "send failed" cannot tell them apart. The
real error is recorded where it happens, so a classifier has something to
read (12-16).
"""

import asyncio

import pytest

from test_core import make_app
from solus import telegram as T


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(T.time, "time", lambda: now[0])

    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)
    return now


def _tg(tmp_path, monkeypatch, error):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

    async def post(method, **kw):
        raise RuntimeError(error)
    monkeypatch.setattr(tg, "_post", post)
    return tg, srv


def test_a_flood_wait_is_recorded_as_a_flood_wait(tmp_path, monkeypatch, clock):
    tg, srv = _tg(tmp_path, monkeypatch, "429 Too Many Requests: retry in 120")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        rows = tg.deliveries()
        assert rows, "nothing was recorded at all"
        assert "429" in (rows[0].get("error") or ""), rows
        assert "send failed" not in (rows[0].get("error") or ""), rows
    finally:
        srv.stop()


def test_two_kinds_of_failure_are_told_apart(tmp_path, monkeypatch, clock):
    """The point of recording it: the same row shape, a different cause."""
    flood, srv = _tg(tmp_path / "a", monkeypatch, "429 flood wait 120")
    try:
        asyncio.run(flood.send("the answer"))
        asyncio.run(flood._flush_outbox(force=True))
        one = [r for r in flood.deliveries()
               if "the answer" in (r.get("summary") or "").lower()][0]["error"]
    finally:
        srv.stop()
    dead, srv2 = _tg(tmp_path / "b", monkeypatch, "403 chat not found")
    try:
        asyncio.run(dead.send("the answer"))
        asyncio.run(dead._flush_outbox(force=True))
        two = [r for r in dead.deliveries()
               if "the answer" in (r.get("summary") or "").lower()][0]["error"]
    finally:
        srv2.stop()
    assert one and two and one != two, (one, two)
