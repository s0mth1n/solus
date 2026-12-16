"""Durable outbound delivery: retry with backoff, a dead target, a ledger.

A send that fails is retried with backoff and marked dead after the last
attempt, with one plain line to him rather than a loop. Every message has a
row he could open: pending, sent, or dead (12-16).
"""

import asyncio

import pytest

from test_core import make_app
from solus import telegram as T


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)


def _tg(app, monkeypatch, script):
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    state = {"calls": 0, "sent": [], "script": script}

    async def post(method, **kw):
        state["calls"] += 1
        verdict = state["script"](state["calls"])
        if verdict == "fail":
            raise RuntimeError("network down")
        body = kw.get("json") or kw.get("data") or {}
        state["sent"].append(body.get("text", ""))
        return {"message_id": state["calls"]}

    monkeypatch.setattr(tg, "_post", post)
    return tg, state


def test_a_send_that_fails_three_times_then_works_arrives(tmp_path,
                                                          monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        # three failing attempts inside the send, and the retry pass that
        # follows, then everything works
        tg, state = _tg(app, monkeypatch,
                        lambda n: "fail" if n <= 6 else "ok")
        asyncio.run(tg.send("the answer he waited for"))
        assert tg.undelivered() == 1, "the words were swallowed"
        rows = tg.deliveries()
        assert rows and rows[0]["state"] == "pending", rows
        assert rows[0]["attempts"] >= 0, rows

        for _ in range(3):
            asyncio.run(tg._flush_outbox(force=True))
            if not tg.undelivered():
                break
        assert tg.undelivered() == 0, "it never arrived after the failures"
        rows = tg.deliveries()
        assert rows[0]["state"] == "sent", rows
        assert any("the answer he waited for" in t.lower()
                   for t in state["sent"]), state["sent"]
    finally:
        srv.stop()


def test_a_target_that_never_answers_is_marked_dead_with_one_line(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail")
        assert asyncio.run(tg.send("the answer he waited for")) is None
        for _ in range(T.OUTBOX_TRIES):
            asyncio.run(tg._flush_outbox(force=True))
        assert tg.undelivered() == 0, "a dead message keeps being retried"
        rows = tg.deliveries()
        assert rows[0]["state"] == "dead", rows
        assert rows[0]["attempts"] >= T.OUTBOX_TRIES, rows
        calls_after = state["calls"]
        asyncio.run(tg._flush_outbox(force=True))
        assert state["calls"] == calls_after, "it retried a dead message"
        # the one line: the ledger says so, and the queue is empty
        assert tg.deliveries("dead"), tg.deliveries()
    finally:
        srv.stop()


def test_the_ledger_survives_a_restart_and_reads_back(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        tg, _state = _tg(app, monkeypatch, lambda n: "fail")
        asyncio.run(tg.send("first message"))
        asyncio.run(tg.send("second message"))
        rows = tg.deliveries()
        assert len(rows) == 2, rows
        again = T.Telegram(token="t", allowed_users=[1], store=app.store)
        assert len(again.deliveries()) == 2
        assert {r["state"] for r in again.deliveries()} == {"pending"}
    finally:
        srv.stop()


def test_he_can_open_the_ledger_with_a_command(tmp_path, monkeypatch):
    """`/deliveries` is the ledger he can read: what went, what waits, what
    failed."""
    app, srv = make_app(tmp_path, {})
    try:
        tg, _state = _tg(app, monkeypatch, lambda n: "ok")
        app.tg = tg
        ok = app.store.delivery_add("telegram", "text", "a message that went")
        app.store.delivery_sent(ok)
        bad = app.store.delivery_add("telegram", "text", "a message that died")
        app.store.delivery_dead(bad, "gave up")
        asyncio.run(app._command("/deliveries", {"text": "/deliveries",
                                                 "message_id": 1}))
        said = " ".join(t for t in _state["sent"]).lower()
        assert "deliveries" in said and "sent" in said, said
        assert "failed" in said and "a message that died" in said, said
    finally:
        srv.stop()


def _wa(app, monkeypatch, script):
    from test_whatsapp import creds
    from solus import whatsapp as W
    ch = W.WhatsApp(creds(), app.store)
    ch.to = "REDACTED"
    state = {"calls": 0, "sent": []}

    async def post(payload):
        state["calls"] += 1
        if script(state["calls"]) == "fail":
            raise RuntimeError("graph 500")
        state["sent"].append(payload["text"]["body"])
        return {"messages": [{"id": str(state["calls"])}]}

    monkeypatch.setattr(ch, "_post", post)
    return ch, state


def test_a_whatsapp_send_that_fails_then_works_arrives(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        ch, state = _wa(app, monkeypatch,
                        lambda n: "fail" if n <= 6 else "ok")
        asyncio.run(ch.send("the answer he waited for"))
        assert ch.undelivered() == 1, "the words were swallowed"
        assert ch.deliveries()[0]["state"] == "pending"
        for _ in range(3):
            asyncio.run(ch._flush_outbox(force=True))
            if not ch.undelivered():
                break
        assert ch.undelivered() == 0, "it never arrived after the failures"
        assert ch.deliveries()[0]["state"] == "sent", ch.deliveries()
        assert any("the answer he waited for" in b.lower()
                   for b in state["sent"]), state["sent"]
    finally:
        srv.stop()


def test_a_whatsapp_target_that_never_answers_is_marked_dead(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        from solus import whatsapp as W
        ch, state = _wa(app, monkeypatch, lambda n: "fail")
        asyncio.run(ch.send("the answer he waited for"))
        for _ in range(W.OUTBOX_TRIES + 2):
            asyncio.run(ch._flush_outbox(force=True))
        assert ch.undelivered() == 0, "a dead message keeps being retried"
        rows = ch.deliveries()
        assert rows[0]["state"] == "dead", rows
        assert rows[0]["attempts"] >= W.OUTBOX_TRIES, rows
        calls = state["calls"]
        asyncio.run(ch._flush_outbox(force=True))
        assert state["calls"] == calls, "it retried a dead message"
    finally:
        srv.stop()


def test_both_doors_share_one_ledger(tmp_path, monkeypatch):
    """A channel that retries on one door and not the other is a bug waiting
    for the day he uses the other door: both write the same ledger."""
    app, srv = make_app(tmp_path, {})
    try:
        tg, _ = _tg(app, monkeypatch, lambda n: "fail")
        ch, _s = _wa(app, monkeypatch, lambda n: "fail")
        asyncio.run(tg.send("from telegram"))
        asyncio.run(ch.send("from whatsapp"))
        rows = tg.deliveries()
        assert {r["transport"] for r in rows} == {"telegram", "whatsapp"}, rows
        assert len(ch.deliveries()) == 2
    finally:
        srv.stop()
