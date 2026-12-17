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
