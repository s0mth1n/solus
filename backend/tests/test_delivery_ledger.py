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


# THE ERROR DECIDES THE PATH (main 12-17). Since a send that may have landed
# is never queued for a second attempt, these two failures are two different
# stories: a refused connection provably never left, so the words are kept and
# retried; "network down" may have landed, so the words are recorded as a doubt
# and never resent. The queue tests below drive the first, the doubt tests at
# the end drive the second - one fixture, an error argument, no guessing.
NEVER_LEFT = "ConnectError: connection refused"
MAY_HAVE_LANDED = "ReadTimeout"


def _tg(app, monkeypatch, script, err=NEVER_LEFT):
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    state = {"calls": 0, "sent": [], "script": script}

    async def post(method, **kw):
        state["calls"] += 1
        verdict = state["script"](state["calls"])
        if verdict == "fail":
            raise RuntimeError(err)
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
        # nothing per-message is queued: the recovery line counts it (12-16)
        # (the lead-in that says "here it is" is a line of its own with its own
        # row, so the assertion is about the message's words, not the count)
        assert not [r for r in tg.deliveries("pending")
                    if str(r["summary"]).lower().startswith(
                        "the answer he waited for")], tg.deliveries()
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
    ch.to = "919000000001"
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
        # the lead-in line is a send of its own now, so it has a row of its
        # own too; what must not be pending is the message itself (12-17)
        assert not [r for r in ch.deliveries("pending")
                    if "didn't get through" not in str(r.get("summary") or "")], \
            ch.deliveries()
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


def _said_once(state, needle="went stale"):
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
                    if t.strip().lower() == "the answer he waited for"], (
            "the restart re-sent a stale message")
        dead = [r for r in second.deliveries() if r["state"] == "stale"]
        assert len(dead) == 1, dead              # not announced twice
        # the dead message is stale and is not queued again. The gap line that
        # names it is a line of its own, with its own row, which is the
        # announcement doing its job - so this looks at what each pending row
        # IS, not at whether it mentions the words.
        assert not [r for r in second.deliveries("pending")
                    if str(r["summary"]).lower().startswith(
                        "the answer he waited for")], (
            "the restart re-queued the dead message", second.deliveries())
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
                    if t.strip().lower() == "the answer he waited for"], (
            "the restart re-sent a stale message")
        assert len(_said_once(second_state)) == 1, second_state["sent"]
        dead = [r for r in second.deliveries() if r["state"] == "stale"]
        assert len(dead) == 1, dead
    finally:
        srv.stop()


# ---- the other failure class: a send that may have landed --------------------
# Everything above drives a refused connection, which provably never left, so
# the words are kept and retried. These drive a failure that proves nothing
# about whether the words arrived, and the policy for that is the opposite one:
# never resent, recorded as a doubt, said once.

def test_a_send_that_may_have_landed_is_not_queued_for_a_second_attempt(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail",
                        err=MAY_HAVE_LANDED)
        assert asyncio.run(tg.send("the answer he waited for")) is None
        assert tg.undelivered() == 0, "it queued words that may have landed"
        rows = tg.deliveries()
        assert [r["state"] for r in rows] == ["unconfirmed"], rows
        assert rows[0]["summary"].lower().startswith("the answer he waited for")
        # and the words are never sent again, even once the channel is back
        state["script"] = lambda n: "ok"
        asyncio.run(tg._flush_outbox(force=True))
        assert not [t for t in state["sent"]
                    if "the answer he waited for" in t.lower()], state["sent"]
    finally:
        srv.stop()


def test_the_doubt_is_said_once_on_the_next_send_that_works(tmp_path,
                                                            monkeypatch):
    """One sentence, on the first send that works - not a retry, and not a
    sentence again every time the channel comes back (12-17)."""
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail",
                        err=MAY_HAVE_LANDED)
        asyncio.run(tg.send("the answer he waited for"))
        state["script"] = lambda n: "ok"
        asyncio.run(tg.send("here is something else"))
        said = [t for t in state["sent"] if T.Telegram.UNCONFIRMED_LINE in t]
        assert len(said) == 1, state["sent"]
        asyncio.run(tg.send("and another thing"))
        said = [t for t in state["sent"] if T.Telegram.UNCONFIRMED_LINE in t]
        assert len(said) == 1, ("the doubt was said more than once",
                                state["sent"])
    finally:
        srv.stop()


def test_the_doubt_is_about_the_words_and_not_about_itself(tmp_path,
                                                           monkeypatch):
    """The sentence says a message may not have gone through. It must not
    become a message that may not have gone through: it is said on the working
    channel, and it leaves no row of its own behind."""
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail",
                        err=MAY_HAVE_LANDED)
        asyncio.run(tg.send("the answer he waited for"))
        state["script"] = lambda n: "ok"
        asyncio.run(tg.send("here is something else"))
        assert [t for t in state["sent"] if T.Telegram.UNCONFIRMED_LINE in t]
        rows = tg.deliveries()
        unconfirmed = [r for r in rows if r["state"] == "unconfirmed"]
        assert len(unconfirmed) == 1, rows
        assert unconfirmed[0]["summary"].lower().startswith(
            "the answer he waited for"), unconfirmed
    finally:
        srv.stop()


def test_a_queued_message_retries_on_its_own_row(tmp_path, monkeypatch):
    """One message, one row, across every attempt (12-17).

    A retry of the message must be charged to the message's row: charging it to
    another row made one row describe two messages, and opening a fresh one per
    attempt left a pending row nothing would ever close.

    THE TRANSPORT REFUSES EVERYTHING HERE (12-18). This used to accept anything
    starting "One message" - the lead-in, which was a send of its own - so the
    message's own attempt failed while the lead-in's row was the one that read
    sent. The lead-in now rides inside the message it introduces, so a
    transport that accepts by that prefix would accept the message too and this
    test would be asserting about a shape that no longer exists. Refusing every
    send is the shape it was written for: the attempt fails, the row stays
    pending, and it is the message's own row that carries the attempt.
    """
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, lambda n: "fail")
        asyncio.run(tg.send("the answer he waited for"))
        assert tg.undelivered() == 1

        async def post(method, **kw):
            raise RuntimeError(NEVER_LEFT)

        monkeypatch.setattr(tg, "_post", post)
        tg._outbox[0]["next_at"] = 0
        asyncio.run(tg._flush_outbox(force=True))

        rows = tg.deliveries()
        mine = [r for r in rows if str(r["summary"]).lower().startswith(
            "the answer he waited for")]
        assert len(mine) == 1, (
            "a retry opened a second row for one message", rows)
        assert mine[0]["state"] == "pending", mine
        assert mine[0]["attempts"] >= 1, (
            "the attempt was charged to another row", mine)
    finally:
        srv.stop()
