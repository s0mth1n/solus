"""A redelivery that might duplicate says so.

Three things are true at once, and the design rule that was already ruled on
is not weakened by this: an attempt that may have landed gets the marker, an
attempt that provably did not gets a clean retry, and the unconfirmed state
stays unconfirmed - it is never promoted into a retry by having a marker.

Where a redelivery can duplicate at all is the retry inside _post_quiet for
the callers that do not pass exactly_once: a notice, a lead-in, a queued
item's own piece. The exactly_once callers (the reply path) stop at the doubt
and record it, which is the stricter path and stays as it is.
"""
import asyncio

from test_core import make_app
from solus import telegram as T


def _tg(tmp_path):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1
    return app, srv, tg


def test_a_retry_after_a_doubt_carries_the_marker(tmp_path, monkeypatch):
    app, srv, tg = _tg(tmp_path)
    try:
        calls = []

        async def post(method, **kw):
            calls.append(str((kw.get("json") or {}).get("text") or ""))
            if len(calls) == 1:
                raise TimeoutError("read timed out")     # may have landed
            return {"message_id": 7}
        monkeypatch.setattr(tg, "_post", post)
        res = asyncio.run(tg._post_quiet(
            "sendMessage", json={"chat_id": 1, "text": "the words"}))
        assert res == {"message_id": 7}, res
        assert len(calls) == 2, calls
        assert calls[0] == "the words", calls
        assert calls[1].startswith(T.Telegram.DUP_MARK), calls
        assert "the words" in calls[1], calls
        rows = tg.deliveries()
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
        assert rows[0]["dup_risk"] == 1, rows
    finally:
        srv.stop()


def test_a_retry_after_a_proved_non_delivery_is_clean(tmp_path, monkeypatch):
    """The other half: an attempt that provably did not leave is retried with
    no mark, or the fix would turn every refused connection into a repeat."""
    app, srv, tg = _tg(tmp_path)
    try:
        calls = []

        async def post(method, **kw):
            calls.append(str((kw.get("json") or {}).get("text") or ""))
            if len(calls) == 1:
                raise OSError("ConnectError: connection refused")
            return {"message_id": 9}
        monkeypatch.setattr(tg, "_post", post)
        res = asyncio.run(tg._post_quiet(
            "sendMessage", json={"chat_id": 1, "text": "the words"}))
        assert res == {"message_id": 9}, res
        assert calls[1] == "the words", calls
        assert T.Telegram.DUP_MARK not in calls[1], calls
        rows = tg.deliveries()
        assert len(rows) == 1, rows
        assert rows[0]["dup_risk"] == 0, rows
    finally:
        srv.stop()


def test_the_unconfirmed_state_is_still_never_retried(tmp_path, monkeypatch):
    """A doubtful reply is not promoted into a marked retry: it stays
    unconfirmed, one attempt, nothing queued."""
    app, srv, tg = _tg(tmp_path)
    try:
        calls = []

        async def post(method, **kw):
            calls.append(str((kw.get("json") or {}).get("text") or ""))
            raise TimeoutError("read timed out")
        monkeypatch.setattr(tg, "_post", post)
        asyncio.run(tg.send("the answer he is waiting for"))
        assert len(calls) == 1, calls
        assert tg._outbox == [], tg._outbox
        rows = tg.deliveries()
        assert [r["state"] for r in rows] == ["unconfirmed"], rows
        assert rows[0]["dup_risk"] == 0, rows
    finally:
        srv.stop()
