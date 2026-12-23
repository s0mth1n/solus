"""The four classes, and the deadline the unknown class may not outlive.

Each class exists because a different thing is true about it: a flood wait
is a wait the platform chose, a reconnect is fixed by the adapter, a dead
target never succeeds, and an unclassified outage must never be able to
exhaust the attempt that would recover it (12-16).
"""

import asyncio

import pytest

from test_core import make_app
from stick import telegram as T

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


def test_a_reconnect_is_unconfirmed_and_never_requeued(
        tmp_path, monkeypatch, clock):
    """A reset is a failure that may have been a delivery (12-17).

    This used to pin "queued, due at once": the connection dropped mid-flight,
    so the words were kept and retried immediately. The reset says the request
    may already have been accepted, and retrying there is the same words to a
    real person twice, so the policy changed - the row is recorded unconfirmed
    (never retried automatically) and he is told once, in the chat, on the
    next send that works. What is kept is the silence half: a doubt is not a
    guess, and it gets a sentence.
    """
    tg, tries, srv = _tg(tmp_path, monkeypatch, "connection reset by peer")
    try:
        asyncio.run(tg.send("the answer"))
        asyncio.run(tg._flush_outbox(force=True))
        assert tg._outbox == [], tg._outbox
        rows = tg.deliveries()
        assert [r["state"] for r in rows] == ["unconfirmed"], rows
        assert "connection reset" in (rows[0]["error"] or ""), rows[0]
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
    """An error nobody recognises used to be queued and retried until the
    stale deadline (12-17 changed that).

    The old policy was "keep trying, and land the last attempt before the
    deadline". That is the wrong default for a send: an unrecognised error is
    not proof the words never left, and the retry is exactly the duplicate
    this property forbids. So an unknown failure is recorded unconfirmed on
    the first attempt and nothing is queued - which also means the deadline
    cannot be outlived, because there is nothing left to retry.
    """
    tg, tries, srv = _tg(tmp_path, monkeypatch, "kaboom")
    try:
        asyncio.run(tg.send("the answer"))
        while clock.now < T0 + T.OUTBOX_STALE + 120:
            clock.now += 30.0
            asyncio.run(tg._flush_outbox())
        row = [r for r in tg.deliveries() if r["kind"] == "text"][0]
        assert row["state"] == "unconfirmed", row
        # one attempt, and nothing offered to the channel after it
        assert len([t for t, text in tries
                    if text.strip().lower().startswith("the answer")]) == 1, \
            tries
        assert tg._outbox == [], tg._outbox
    finally:
        srv.stop()
