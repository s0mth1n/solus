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
from stick import telegram as T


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
        # which attempt, and what it said: a flag alone could not tell this
        # from a 500 at the first attempt
        assert rows[0]["dup_risk"] == 1, rows
        assert "read timed out" in str(rows[0]["dup_error"]), rows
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


def test_a_store_from_before_the_mark_gains_the_column(tmp_path):
    """His box already has a delivery table. The mark must not be the thing
    that only works on a store created after this commit: the column is
    adopted on open, like every other column that arrived without a version
    moving (store._migrate), so the mark still lands on a real database."""
    from stick.store import Store
    app, srv = make_app(tmp_path, {})
    srv.stop()
    db = str(tmp_path / "stick.db")
    import sqlite3
    con = sqlite3.connect(db)
    # rebuilt rather than DROP COLUMN: sqlite cannot reparse this table's
    # definition once a column is removed (the comments in it swallow the
    # rest), and the rebuild is the honest simulation of an older file
    info = [r for r in con.execute("PRAGMA table_info(delivery)")]
    keep = [r for r in info if r[1] not in ("dup_risk", "dup_error")]
    defs = ", ".join(str(r[1]) + " " + str(r[2])
                     + (" PRIMARY KEY" if r[5] else "") for r in keep)
    names = ",".join(str(r[1]) for r in keep)
    con.execute("ALTER TABLE delivery RENAME TO delivery_old")
    con.execute("CREATE TABLE delivery (" + defs + ")")
    con.execute("INSERT INTO delivery (" + names + ") SELECT "
                + names + " FROM delivery_old")
    con.execute("DROP TABLE delivery_old")
    con.commit()
    cols = [r[1] for r in con.execute("PRAGMA table_info(delivery)")]
    con.close()
    assert "dup_risk" not in cols and "dup_error" not in cols, cols
    again = Store(str(tmp_path))
    try:
        cols = [r[1] for r in again.db.execute("PRAGMA table_info(delivery)")]
        assert "dup_risk" in cols and "dup_error" in cols, cols
        did = again.delivery_add("telegram", "text", "the words")
        again.delivery_dup_risk(did, "read timed out", attempt=2)
        row = [r for r in again.delivery_rows(None, limit=5)][0]
        assert row["dup_risk"] == 2, row
        assert "read timed out" in str(row["dup_error"]), row
    finally:
        again.close()
