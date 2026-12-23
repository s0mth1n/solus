"""Words to another person have a row before they leave, and one after.

send_to is the path where a lost message is least recoverable: the person on
the other end cannot tell that anything was meant for them, and the outbound
ledger that names them is written by the caller after the send returns. So a
crash in between left nothing at all, and a failure left the raise and no
record of what the transport actually said (main 12-17).

Pinned here: the row is there while the send is in flight, one row for a
message sent in pieces, a failure leaves a row that says what happened and
what it may have cost, and an error that may have landed marks the row so a
resend cannot be blind.
"""
import asyncio

from test_core import make_app, run
from stick import telegram as T


def _tg(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1
    return app, srv, tg


def _rows(app):
    return [dict(r) for r in app.store.delivery_rows(None, limit=50)]


def test_the_row_exists_while_it_is_on_its_way_to_someone_else(tmp_path):
    app, srv, tg = _tg(tmp_path)
    try:
        seen = {}

        async def post(method, **kw):
            if "rows" not in seen:
                seen["rows"] = _rows(app)
            return {"message_id": 4}
        tg._post = post
        run(tg.send_to(77, "the words he approved"))
        assert seen["rows"], "no row existed while the send was in flight"
        assert seen["rows"][0]["state"] == "pending", seen["rows"]
        assert "the words he approved" in str(seen["rows"][0]["summary"])
        rows = _rows(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_message_sent_in_pieces_is_one_row(tmp_path):
    app, srv, tg = _tg(tmp_path)
    try:
        async def post(method, **kw):
            return {"message_id": 5}
        tg._post = post
        run(tg.send_to(77, " ".join(f"w{i}" for i in range(2500))))
        rows = _rows(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_failure_leaves_a_row_that_says_what_happened(tmp_path):
    app, srv, tg = _tg(tmp_path)
    try:
        async def post(method, **kw):
            raise RuntimeError("graph 400: user not found")
        tg._post = post
        try:
            run(tg.send_to(77, "the words he approved"))
            assert False, "send_to must raise: the caller tells him why"
        except RuntimeError:
            pass
        rows = _rows(app)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "dead", rows
        assert "user not found" in str(rows[0]["error"]), rows
        # and nothing was quietly queued for him: this is not his chat
        assert tg._outbox == [], tg._outbox
    finally:
        srv.stop()


def test_a_failure_that_may_have_landed_marks_the_row(tmp_path):
    """Half of it went, and the error does not prove the rest did not. A
    resend that cannot see that is a duplicate to a real person."""
    app, srv, tg = _tg(tmp_path)
    try:
        calls = {"n": 0}

        async def post(method, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"message_id": 6}
            raise TimeoutError("read timed out")
        tg._post = post
        try:
            run(tg.send_to(77, " ".join(f"w{i}" for i in range(2500))))
            assert False, "send_to must raise"
        except TimeoutError:
            pass
        rows = _rows(app)
        assert len(rows) == 1, rows
        assert rows[0]["dup_risk"] == 1, rows
        assert "read timed out" in str(rows[0]["dup_error"]), rows
        assert "part of it had already gone" in str(rows[0]["error"]), rows
    finally:
        srv.stop()
