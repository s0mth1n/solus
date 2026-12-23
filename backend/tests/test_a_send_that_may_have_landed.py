"""A send that may have landed is never sent again.

res is None from _post_quiet means every attempt failed, and for half of
those the request had already gone in: a read timeout, a reset, a 5xx after
the call was accepted. The words were then queued and re-sent by the next
flush, so a message that did land reached him twice - the reverse of the
silence property, and just as bad.

The ledger already has the state for it (store.delivery_unconfirmed: "it left
and nothing said it landed... never retried automatically: a duplicate to a
real person is worse than a delay") and until now WhatsApp was its only
caller. This is the Telegram text path using the state that exists rather
than inventing a second one (12-17).

The second test is the other half: an error that proves nothing left must
still be kept and retried, or the fix would trade a duplicate for a silence.
"""

import asyncio

from test_core import make_app
from stick import telegram as T


def _tg(tmp_path, monkeypatch, error, calls):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1

    async def post(method, **kw):
        calls.append((kw.get("json") or {}).get("text"))
        raise error
    monkeypatch.setattr(tg, "_post", post)
    return tg, srv


def test_a_send_that_timed_out_is_not_queued_and_not_retried(
        tmp_path, monkeypatch):
    """A read timeout may have landed. One attempt, no queue, and the ledger
    says the only true thing about it."""
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch, TimeoutError("read timed out"), calls)
    try:
        asyncio.run(tg.send("the answer he is waiting for"))
        # no second attempt of the same words
        assert len(calls) == 1, calls
        # and nothing kept to go out again on the next flush
        assert tg._outbox == [], tg._outbox
        assert [r["state"] for r in tg.deliveries()] == ["unconfirmed"], \
            tg.deliveries()
    finally:
        srv.stop()


def test_a_send_that_never_left_is_still_kept_for_a_retry(
        tmp_path, monkeypatch):
    """A connection that was refused proves nothing went. That one is kept:
    the fix must not turn a duplicate into a silence."""
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch,
                  OSError("ConnectError: connection refused"), calls)
    try:
        asyncio.run(tg.send("the answer he is waiting for"))
        # the retry budget still applies (three attempts of the formatted
        # send, three of the plain fallback, which is where 6 comes from)
        assert len(calls) > 1, calls
        assert [i.get("text", "").lower() for i in tg._outbox] == \
            ["the answer he is waiting for"], tg._outbox
        assert [r["state"] for r in tg.deliveries()] == ["pending"], \
            tg.deliveries()
        # nothing to say about a send that provably never left: the notice is
        # for the doubt, and there is no doubt here
        assert not [c for c in calls
                    if "may not have gone through" in (c or "")], calls
    finally:
        srv.stop()


def test_the_doubt_gets_one_sentence_and_no_second_copy(tmp_path, monkeypatch):
    """A LEDGER ROW IS NOT A MESSAGE (12-17).

    Recording the doubt where /deliveries reads it is right, and it is not
    enough: he reads the chat. So the doubt gets one sentence, on the first
    send that works (which is the first moment the channel is known to be
    back), and the words themselves are never offered to the channel twice.
    """
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1
    calls = []
    failing = {"on": True}

    async def post(method, **kw):
        calls.append((kw.get("json") or {}).get("text") or "")
        if failing["on"]:
            raise TimeoutError("read timed out")
        return {"message_id": 1}
    monkeypatch.setattr(tg, "_post", post)
    try:
        asyncio.run(tg.send("the answer he is waiting for"))
        # one attempt, and the words are never offered again
        assert len(calls) == 1, calls
        assert [c for c in calls if "waiting for" in c] == \
            ["The answer he is waiting for"], calls

        failing["on"] = False
        asyncio.run(tg.send("a later reply"))
        said = [c for c in calls if "may not have gone through" in c]
        assert len(said) == 1, calls

        # and once, not on every turn that follows
        asyncio.run(tg.send("another later reply"))
        said = [c for c in calls if "may not have gone through" in c]
        assert len(said) == 1, calls
        assert [c for c in calls if "waiting for" in c] == \
            ["The answer he is waiting for"], calls
    finally:
        srv.stop()


def test_the_notice_itself_is_offered_once_when_it_cannot_be_confirmed(
        tmp_path, monkeypatch):
    """THE SENTENCE ABOUT A DUPLICATE MUST NOT BECOME ONE (12-17).

    Every send raises a timeout, so the notice is in exactly the doubt it is
    reporting: an ambiguous failure may have landed. It was posted without
    exactly_once, so each turn offered it three more times and never marked it
    said - 0 offers after the first turn, 3 after the next, 6 after the one
    after that. Offered once now, and marked said even when the attempt is in
    doubt: a second copy of the sentence is worse than the doubt going
    unmentioned once.
    """
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1
    calls = []

    async def post(method, **kw):
        text = (kw.get("json") or {}).get("text") or ""
        calls.append(text)
        if "may not have gone through" in text:
            # the notice itself is in doubt: it may have landed
            raise TimeoutError("read timed out")
        if len([c for c in calls if c.startswith("Turn")]) == 1:
            raise TimeoutError("read timed out")      # only the first message
        return {"message_id": 1}
    monkeypatch.setattr(tg, "_post", post)
    try:
        for n in range(3):
            asyncio.run(tg.send(f"turn {n}"))
        said = [c for c in calls if "may not have gone through" in c]
        # offered once, not three times, and not again on the turns after
        assert len(said) == 1, calls
        # and it is not left waiting to be offered again for ever
        assert [u["told"] for u in tg._unconfirmed] == [True], tg._unconfirmed
    finally:
        srv.stop()


def test_a_second_chunk_that_fails_queues_the_tail_not_the_whole(
        tmp_path, monkeypatch):
    """CHUNK ONE WENT, SO CHUNK ONE IS NOT OWED AGAIN (12-17).

    A long reply is sent in pieces. When a later piece failed for a reason
    that proves nothing left, the whole message was queued - and the next
    flush sent the first piece to him a second time. The tail is what is owed,
    and the ledger says both halves: a sent row for what landed, a pending row
    for the rest, so nothing later decides the first piece was never said.
    """
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1
    landed, refused = [], []
    calls = {"n": 0}

    async def post(method, **kw):
        calls["n"] += 1
        text = (kw.get("json") or {}).get("text") or ""
        if calls["n"] == 1:
            landed.append(text)
            return {"message_id": 1}
        refused.append(text)
        raise OSError("ConnectError: connection refused")
    monkeypatch.setattr(tg, "_post", post)

    # numbered words so the two pieces share no token: the queue must resume
    # where the send stopped, not at the beginning
    body = " ".join(f"w{i}" for i in range(2500))
    try:
        asyncio.run(tg.send(body))
        assert len(landed) == 1, landed
        assert len(tg._outbox) == 1, tg._outbox
        queued = tg._outbox[0]["text"]
        first_words = set(landed[0].split())
        assert queued.split()[0] not in first_words, (
            queued[:80], landed[0][-80:])
        assert "w0" not in queued.split()
        states = sorted(r["state"] for r in tg.deliveries())
        assert states == ["pending", "sent"], states
    finally:
        srv.stop()
