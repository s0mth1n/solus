"""WhatsApp: the row exists before the words leave, and one after.

This was the one channel where it was not true. Every delivery row on this
path was written after a failure, so a crash between "the answer is ready"
and the server's ack left nothing at all, and a card had no row either - a
refused card was dropped with no row, no queue and nothing said (main 12-17).

Pinned here: the row is there while a text send is in flight, a card has one
row before it and keeps its words when it is refused, a failed send hands that
same row to the queue, a doubtful send leaves one unconfirmed row and is
never retried, a redelivery that may duplicate carries the mark, and a queued
message sent in pieces keeps the row it already carries.
"""
import asyncio

from test_core import make_app
from test_whatsapp import creds
from solus import whatsapp as W

OWNER = "919000000001"


def _ch(tmp_path):
    app, srv = make_app(tmp_path, {})
    ch = W.WhatsApp(creds(), app.store)
    ch.to = OWNER
    return app, srv, ch


def _rows(ch):
    return ch.deliveries(limit=50)


def test_the_row_exists_while_a_text_send_is_in_flight(tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        seen = {}

        async def post(payload):
            if "rows" not in seen:
                seen["rows"] = _rows(ch)
            return {"messages": [{"id": "wamid.1"}]}
        ch._post = post
        asyncio.run(ch.send("the answer he is waiting for"))
        assert seen["rows"], "no row existed while the send was in flight"
        assert seen["rows"][0]["state"] == "pending", seen["rows"]
        rows = _rows(ch)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()


def test_a_card_has_one_row_before_it_and_keeps_its_words_when_refused(
        tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        seen = {}

        async def post(payload):
            if "rows" not in seen:
                seen["rows"] = _rows(ch)
            return {"messages": [{"id": "wamid.2"}]}
        ch._post = post
        asyncio.run(ch.send("delete the old logs?", buttons=[("Yes", "yes")]))
        assert seen["rows"], "no row existed while the card was in flight"
        assert seen["rows"][0]["state"] == "pending", seen["rows"]
        rows = _rows(ch)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows

        # and a refused card is kept, not dropped
        async def refuse(payload):
            raise RuntimeError("graph 400: unsupported")
        ch._post = refuse
        asyncio.run(ch.send("delete the new logs?", buttons=[("Yes", "yes")]))
        rows = _rows(ch)
        assert len(rows) == 2, rows
        kept = [r for r in rows if r["state"] == "pending"]
        assert kept, rows
        assert [it.get("id") for it in ch._outbox] == [kept[0]["id"]], \
            (ch._outbox, rows)
    finally:
        srv.stop()


def test_a_failed_send_keeps_one_row_and_the_queue_adopts_it(tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        async def refuse(payload):
            raise RuntimeError("graph 400: unsupported")
        ch._post = refuse
        asyncio.run(ch.send("words that will not go"))
        rows = _rows(ch)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "pending", rows
        assert [it.get("id") for it in ch._outbox] == [rows[0]["id"]], \
            (ch._outbox, rows)
    finally:
        srv.stop()


def test_a_doubtful_send_leaves_one_unconfirmed_row_and_is_never_queued(
        tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        calls = []

        async def post(payload):
            calls.append(payload)
            raise TimeoutError("read timed out")
        ch._post = post
        asyncio.run(ch.send("words that may have landed"))
        rows = _rows(ch)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "unconfirmed", rows
        assert ch._outbox == [], ch._outbox
        # this channel retries a timeout inside _retry, so copies may exist -
        # the row says so (dup_risk) and the state is still unconfirmed, not
        # sent and not queued. What is NOT true is a second delivery later.
        assert rows[0]["dup_risk"] == 1, rows      # the first attempt
        assert "read timed out" in str(rows[0]["dup_error"]), rows
        assert calls, "it must have tried"
    finally:
        srv.stop()


def test_a_redelivery_that_may_duplicate_carries_the_mark(tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        calls = []

        async def post(payload):
            calls.append(str(payload.get("text", {}).get("body") or ""))
            if len(calls) == 1:
                raise RuntimeError("graph 500")      # may have landed
            return {"messages": [{"id": "wamid.3"}]}
        ch._post = post
        asyncio.run(ch.send("the words"))
        assert len(calls) == 2, calls
        assert calls[0] == "The words", calls
        assert calls[1].startswith(W.WhatsApp.DUP_MARK), calls
        rows = _rows(ch)
        assert len(rows) == 1, rows
        assert rows[0]["state"] == "sent", rows
        assert rows[0]["dup_risk"] == 1, rows      # which attempt, and
        assert "graph 500" in str(rows[0]["dup_error"]), rows   # what it said
    finally:
        srv.stop()


def test_a_retry_after_a_proved_non_delivery_is_clean(tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        calls = []

        async def post(payload):
            calls.append(str(payload.get("text", {}).get("body") or ""))
            if len(calls) == 1:
                raise OSError("ConnectError: connection refused")
            return {"messages": [{"id": "wamid.4"}]}
        ch._post = post
        asyncio.run(ch.send("the words"))
        assert calls[1] == "The words", calls
        assert W.WhatsApp.DUP_MARK not in calls[1], calls
        rows = _rows(ch)
        assert len(rows) == 1, rows
        assert rows[0]["dup_risk"] == 0, rows
    finally:
        srv.stop()


def test_a_queued_message_in_pieces_keeps_the_row_it_already_has(tmp_path):
    app, srv, ch = _ch(tmp_path)
    try:
        async def ok(payload):
            return {"messages": [{"id": "wamid.5"}]}
        ch._post = ok
        body = " ".join(f"w{i}" for i in range(900))      # two pieces
        did = app.store.delivery_add("whatsapp", "text", body[:40])
        ch._outbox = [{"kind": "text", "text": body, "id": did,
                       "attempts": 0, "next_at": 0.0,
                       "queued_at": __import__("time").time()}]
        asyncio.run(ch._flush_outbox(force=True))
        rows = [r for r in _rows(ch)
                if str(r.get("summary") or "").lower().startswith("w0")]
        assert len(rows) == 1, _rows(ch)
        assert rows[0]["id"] == did, rows
        assert rows[0]["state"] == "sent", rows
    finally:
        srv.stop()
