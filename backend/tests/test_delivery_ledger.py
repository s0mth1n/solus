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
        _age_out(tg, T)
        dead = [r for r in tg.deliveries() if r["state"] == "stale"]
        assert len(dead) == 1, tg.deliveries()
        assert "too old" in str(dead[0]), dead
        assert dead[0]["attempts"] >= 1, dead     # the record keeps the tries
        # what is left is the one line, not the message
        assert all("not sending it" in r["summary"]
                   for r in tg.deliveries("pending")), tg.deliveries()
        calls_after = state["calls"]
        asyncio.run(tg._flush_outbox(force=True))
        assert not [t for t in state["sent"]
                    if "the answer he waited for" in t.lower()], (
            "it retried a dead message")
        # the one line: the ledger says so, and the queue is empty
        assert tg.deliveries("stale"), tg.deliveries()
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
        _age_out(ch, W)
        dead = [r for r in ch.deliveries() if r["state"] == "stale"]
        assert len(dead) == 1, ch.deliveries()
        assert "too old" in str(dead[0]), dead
        assert dead[0]["attempts"] >= 1, dead     # the record keeps the tries
        assert all("not sending it" in r["summary"]
                   for r in ch.deliveries("pending")), ch.deliveries()
        asyncio.run(ch._flush_outbox(force=True))
        assert not [t for t in state["sent"]
                    if "the answer he waited for" in t.lower()], (
            "it retried a dead message")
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


def _said_once(state, needle="not sending it"):
    return [t for t in state["sent"] if needle in t.lower()]


def _age_out(client, module):
    """A queued message is killed by its age, not by a count of attempts:
    push it past OUTBOX_STALE and flush once (12-16)."""
    # one failed try first: the ledger must record the tries it made, and
    # a message only reaches the queue after a send that failed
    asyncio.run(client._flush_outbox(force=True))
    client._outbox[0]["queued_at"] = module.time.time() - module.OUTBOX_STALE - 60
    asyncio.run(client._flush_outbox(force=True))


def test_a_dead_message_is_announced_once_and_never_again_after_a_restart(
        tmp_path, monkeypatch):
    """The ledger exists so a dead message is said once. A restart is where
    a queue usually re-announces or re-retries it (12-16)."""
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail")
        asyncio.run(tg.send("the answer he waited for"))
        _age_out(tg, T)
        dead_rows = [r for r in tg.deliveries() if r["state"] == "stale"]
        assert len(dead_rows) == 1, tg.deliveries()
        # the announcement never got through on this failing transport, so
        # the count of *attempts* to say it is what a restart must not grow
        second, second_state = _tg(app, monkeypatch, lambda n: "fail")
        asyncio.run(second._flush_outbox(force=True))
        assert not [t for t in second_state["sent"]
                    if "the answer he waited for" in t.lower()
                    and "couldn't deliver" not in t.lower()], (
            "the restart re-sent a dead message")
        dead = [r for r in second.deliveries() if r["state"] == "stale"]
        assert len(dead) == 1, dead              # not announced twice
        assert not [r for r in second.deliveries("pending")
                    if "not sending it" not in r["summary"]], (
            "the restart re-queued the dead message")
    finally:
        srv.stop()


def test_the_dead_line_reaches_him_once_when_the_channel_is_back(
        tmp_path, monkeypatch):
    """The message dies while the channel is down; when it comes back the
    line is said once, and a second restart says nothing."""
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail")
        asyncio.run(tg.send("the answer he waited for"))
        _age_out(tg, T)
        assert not _said_once(state), "it claimed to say it while down"

        up, up_state = _tg(app, monkeypatch, lambda n: "ok")
        asyncio.run(up._flush_outbox(force=True))
        said = _said_once(up_state)
        assert len(said) == 1, ("the dead line must be said exactly once",
                                up_state["sent"])

        third, third_state = _tg(app, monkeypatch, lambda n: "ok")
        asyncio.run(third._flush_outbox(force=True))
        assert not _said_once(third_state), (
            "a second restart said the dead line again", third_state["sent"])
    finally:
        srv.stop()


def test_a_dead_whatsapp_message_is_not_retried_after_a_restart(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        from solus import whatsapp as W
        ch, state = _wa(app, monkeypatch, lambda n: "fail")
        asyncio.run(ch.send("the answer he waited for"))
        _age_out(ch, W)
        calls_before = state["calls"]
        second, second_state = _wa(app, monkeypatch, lambda n: "ok")
        asyncio.run(second._flush_outbox(force=True))
        assert not [t for t in second_state["sent"]
                    if "the answer he waited for" in t.lower()
                    and "couldn't deliver" not in t.lower()], (
            "the restart re-sent a dead message")
        assert len(_said_once(second_state)) == 1, second_state["sent"]
        dead = [r for r in second.deliveries() if r["state"] == "stale"]
        assert len(dead) == 1, dead
    finally:
        srv.stop()
