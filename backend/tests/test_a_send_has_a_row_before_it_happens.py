"""The ledger's row exists BEFORE the send, not only after a failure.

Measured before this (main 12-17): every `delivery` row was written after
something failed, so a crash between "the answer is ready" and the platform's
ACK left nothing at all - the words gone and nothing saying so. Upstream
Hermes opens an obligation in 'pending' before the send for exactly this
window.

Pinned here: the row is there while the send is in flight, it is settled on
success, a failed send hands that same row to the queue (one row, not two),
a doubtful send leaves one 'unconfirmed' row, and a ledger that cannot write
never blocks a send.
"""
import asyncio

import pytest

from test_core import make_app, run
from solus import telegram as T


def _app(tmp_path):
    """The real transport over a real store, with no network."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def ok_post(method, **kw):
        body = kw.get("json") or {}
        app.tg.sent.append(("text", str(body.get("text") or "")))
        return {"message_id": len(app.tg.sent)}
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg._post = ok_post
    return app, srv, tg


def _states(app):
    return [dict(r) for r in app.store.delivery_rows(None, limit=50)]


def test_the_row_exists_while_the_send_is_in_flight(tmp_path):
    """The crash window itself: the row is there before the ACK."""
    app, srv, tg = _app(tmp_path)
    try:
        seen = {}
        real_post = tg._post

        async def post(method, **kw):
            # what a crash at this instant would leave behind
            seen["pending"] = [r for r in _states(app)
                               if r["state"] == "pending"]
            return await real_post(method, **kw)

        tg._post = post
        run(tg.send("the answer is ready"))
        assert seen["pending"], "no row existed while the send was in flight"
        row = seen["pending"][0]
        assert row["kind"] == "text", row
        assert "the answer is ready" in str(row["summary"]).lower(), row
        # and the same row is settled afterwards, not a second one
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_document_row_names_the_file(tmp_path):
    app, srv, tg = _app(tmp_path)
    try:
        p = tmp_path / "report.md"
        p.write_text("# Report\n")
        run(tg.send_document(str(p), caption="", name="the report.md"))
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["kind"] == "document", rows
        assert rows[0]["summary"] == "the report.md", rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_failed_send_keeps_one_row_and_the_queue_adopts_it(tmp_path):
    """Not two rows for one failure: the queue takes the pending row."""
    app, srv, tg = _app(tmp_path)
    try:
        async def dead_post(method, **kw):
            raise RuntimeError("connecterror: connection refused")
        tg._post = dead_post
        run(tg.send("words that will not go"))
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "pending", rows
        # the queued item carries that row's id, not a fresh one
        assert [it.get("id") for it in tg._outbox] == [rows[0]["id"]], \
            (tg._outbox, rows)
    finally:
        srv.stop()


def test_a_doubtful_send_leaves_one_unconfirmed_row(tmp_path):
    app, srv, tg = _app(tmp_path)
    try:
        async def timeout_post(method, **kw):
            raise TimeoutError("read timeout")
        tg._post = timeout_post
        run(tg.send("words that may have landed"))
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "unconfirmed", rows
    finally:
        srv.stop()


def test_a_ledger_that_cannot_write_never_blocks_the_send(tmp_path):
    app, srv, tg = _app(tmp_path)
    try:
        def boom(*a, **k):
            raise RuntimeError("database is locked")
        app.store.delivery_add = boom
        mid = run(tg.send("the send must still go"))
        assert mid is not None
        assert any("the send must still go" in str(b).lower()
                   for _k, b in app.tg.sent), app.tg.sent
    finally:
        srv.stop()


def test_a_message_sent_in_pieces_has_its_row_before_the_first_piece(tmp_path):
    """The same defect one level up (main 12-17).

    A long reply is several transport calls. The record has to exist before
    the first of them, for the whole message - not only for the pieces after
    the first, which is what opening the row per call gave.
    """
    app, srv, tg = _app(tmp_path)
    try:
        seen = {}
        real_post = tg._post

        async def post(method, **kw):
            if "rows" not in seen:
                # the instant the first piece is on its way
                seen["rows"] = _states(app)
            return await real_post(method, **kw)
        tg._post = post
        body = " ".join(f"w{i}" for i in range(2500))    # several pieces
        run(tg.send(body))
        assert seen["rows"], "no row existed before the first piece"
        assert len(seen["rows"]) == 1, seen["rows"]
        assert seen["rows"][0]["state"] == "pending", seen["rows"]
        # one row for the message when it is all out, not one per piece
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_piece_that_fails_leaves_the_message_row_and_the_tail_row(tmp_path):
    """What landed is the message row; what is owed is the tail's own row."""
    app, srv, tg = _app(tmp_path)
    try:
        calls = {"n": 0}

        async def post(method, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"message_id": 1}
            raise OSError("ConnectError: connection refused")
        tg._post = post
        body = " ".join(f"w{i}" for i in range(2500))
        run(tg.send(body))
        rows = _states(app)
        assert len(rows) == 2, rows
        states = sorted(r["state"] for r in rows)
        assert states == ["pending", "sent"], rows
        assert len(tg._outbox) == 1, tg._outbox
    finally:
        srv.stop()


def test_a_card_has_one_row_before_its_first_piece(tmp_path):
    """The button path, which split with _split and left obligation at its
    default, so every chunk opened a row of its own (main 12-17).

    Cards are usually one piece, which is why this went unnoticed; the shape
    is the one the text path was just fixed for.
    """
    app, srv, tg = _app(tmp_path)
    try:
        seen = {}
        real_post = tg._post

        async def post(method, **kw):
            if "rows" not in seen:
                seen["rows"] = _states(app)
            return await real_post(method, **kw)
        tg._post = post
        body = " ".join(f"w{i}" for i in range(2500))     # several pieces
        run(tg.send(body, buttons=[("Yes", "yes")]))
        assert seen["rows"], "no row existed before the card's first piece"
        assert len(seen["rows"]) == 1, seen["rows"]
        assert seen["rows"][0]["state"] == "pending", seen["rows"]
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_card_piece_that_did_not_go_is_kept_not_dropped(tmp_path):
    """A refused piece used to be thrown away while the pieces after it were
    still sent: a lost line, no row, no queue, nothing said (main 12-17)."""
    app, srv, tg = _app(tmp_path)
    try:
        calls = {"n": 0}

        async def post(method, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"message_id": 1}
            raise OSError("ConnectError: connection refused")
        tg._post = post
        body = " ".join(f"w{i}" for i in range(2500))
        run(tg.send(body, buttons=[("Yes", "yes")]))
        # the piece that failed is stopped at, not stepped over
        assert calls["n"] < 10, calls["n"]
        rows = _states(app)
        states = sorted(r["state"] for r in rows)
        assert states == ["pending", "sent"], rows
        assert len(tg._outbox) == 1, tg._outbox
        assert str(tg._outbox[0].get("text") or "").strip(), tg._outbox
    finally:
        srv.stop()


def test_a_queued_message_in_pieces_keeps_the_row_it_already_has(tmp_path):
    """The flush path opened a second row for every piece of a queued
    message, on top of the row the item already carried: a three-piece item
    left four rows for one thing he was told (main 12-17)."""
    app, srv, tg = _app(tmp_path)
    try:
        async def ok_post(method, **kw):
            return {"message_id": 3}
        tg._post = ok_post
        body = " ".join(f"w{i}" for i in range(900))      # two pieces, no
        # overflow tail: past the burst cap the rest is its own delivery and
        # its own row, which is a different fact from this one
        did = app.store.delivery_add("telegram", "text", body[:40])
        import time as _time
        tg._outbox = [{"kind": "text", "text": body, "id": did,
                       "attempts": 0, "next_at": 0.0,
                       "queued_at": _time.time()}]   # not a late line
        tg._outbox_note = False
        run(tg._flush_outbox(force=True))
        rows = _states(app)
        assert len(rows) == 1, rows
        assert rows[0]["id"] == did, rows
        assert rows[0]["state"] == "sent", rows
        assert tg._outbox == [], tg._outbox
    finally:
        srv.stop()
