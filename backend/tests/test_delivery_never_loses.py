"""A message that fails to send is never swallowed, and a long answer is
split rather than truncated.

Both are what the owner experiences on a bad network or with a long reply:
he either gets the words late with one line saying what happened, or he gets
all of them. Neither path may end in silence (12-16).
"""

import asyncio

import pytest

from stick import telegram as T
from stick import whatsapp as W
from test_whatsapp import creds


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)


# THE ERROR DECIDES THE PATH (main 12-17). A refused connection provably never
# left, so the words are kept and retried; "network down" proves nothing about
# whether they arrived, so they are recorded as a doubt and never resent. The
# tests here about the queue drive the first, the doubt test at the end drives
# the second.
NEVER_LEFT = "ConnectError: connection refused"
MAY_HAVE_LANDED = "ReadTimeout"


def _telegram(monkeypatch, err=NEVER_LEFT):
    tg = T.Telegram(token="t", allowed_users=[1])
    state = {"fail": True, "sent": [], "err": err}

    async def post(method, **kw):
        if state["fail"]:
            raise RuntimeError(state["err"])
        state["sent"].append(kw.get("json", {}).get("text", ""))
        return {"message_id": len(state["sent"])}

    monkeypatch.setattr(tg, "_post", post)
    return tg, state


def test_a_failed_telegram_send_is_kept_and_then_reported(monkeypatch):
    tg, state = _telegram(monkeypatch)
    assert asyncio.run(tg.send("the answer he waited for")) is None
    assert tg.undelivered() == 1, "the words were swallowed"

    state["fail"] = False
    assert asyncio.run(tg.send("the next line")) is not None
    sent = " ".join(state["sent"]).lower()
    assert "the next line" in sent
    assert "one message didn't get through earlier" in sent
    assert "the answer he waited for" in sent
    assert tg.undelivered() == 0


def test_a_whatsapp_send_that_fails_is_kept_and_then_reported(monkeypatch):
    ch = W.WhatsApp(creds())
    ch.to = "919000000001"
    state = {"fail": True, "sent": []}

    async def post(payload):
        if state["fail"]:
            raise RuntimeError("graph 500")
        state["sent"].append(payload["text"]["body"])
        return {"messages": [{"id": str(len(state["sent"]))}]}

    monkeypatch.setattr(ch, "_post", post)
    assert asyncio.run(ch.send("the answer he waited for")) is None
    assert ch.undelivered() == 1, "the words were swallowed"

    state["fail"] = False
    assert asyncio.run(ch.send("the next line")) is not None
    sent = " ".join(state["sent"]).lower()
    assert "the next line" in sent
    assert "one message didn't get through earlier" in sent
    assert "the answer he waited for" in sent
    assert ch.undelivered() == 0


def test_a_long_answer_arrives_whole(monkeypatch):
    tg, state = _telegram(monkeypatch)
    state["fail"] = False
    body = "\n".join(f"line {i} of a long answer" for i in range(4000))
    assert asyncio.run(tg.send(body)) is not None
    sent = " ".join(state["sent"]).lower()
    assert "[truncated" not in sent
    assert "line 0 of a long answer" in sent
    assert "line 3999 of a long answer" in sent, "the end of the answer was dropped"
    assert tg.undelivered() == 0


def test_a_kept_message_survives_a_restart(tmp_path, monkeypatch):
    """The queue lives in the store, so a restart between the failure and
    the retry does not lose the words (12-16)."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {})
    try:
        first = T.Telegram(token="t", allowed_users=[1], store=app.store)

        async def down(method, **kw):
            raise RuntimeError(NEVER_LEFT)

        monkeypatch.setattr(first, "_post", down)
        assert asyncio.run(first.send("the answer he waited for")) is None
        assert first.undelivered() == 1

        # the process restarts: a new client over the same store
        second = T.Telegram(token="t", allowed_users=[1], store=app.store)
        assert second.undelivered() == 1, "the restart lost the queue"
        sent = []

        async def up(method, **kw):
            sent.append(kw.get("json", {}).get("text", ""))
            return {"message_id": len(sent)}

        monkeypatch.setattr(second, "_post", up)
        assert asyncio.run(second.send("after the restart")) is not None
        joined = " ".join(sent).lower()
        assert "one message didn't get through earlier" in joined
        assert "the answer he waited for" in joined
        assert second.undelivered() == 0
        assert T.Telegram(token="t", allowed_users=[1],
                          store=app.store).undelivered() == 0
    finally:
        srv.stop()


def test_the_queue_is_capped(tmp_path, monkeypatch):
    from test_core import make_app
    app, srv = make_app(tmp_path, {})
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

        async def down(method, **kw):
            raise RuntimeError(NEVER_LEFT)

        monkeypatch.setattr(tg, "_post", down)
        for i in range(T.OUTBOX_CAP + 5):
            asyncio.run(tg.send(f"message {i}"))
        assert tg.undelivered() == T.OUTBOX_CAP
        reloaded = T.Telegram(token="t", allowed_users=[1], store=app.store)
        assert reloaded.undelivered() == T.OUTBOX_CAP
    finally:
        srv.stop()


def test_a_kept_whatsapp_message_survives_a_restart(tmp_path, monkeypatch):
    from test_core import make_app
    app, srv = make_app(tmp_path, {})
    try:
        first = W.WhatsApp(creds(), store=app.store)
        first.to = "919000000001"

        async def down(payload):
            raise RuntimeError("graph 500")

        monkeypatch.setattr(first, "_post", down)
        assert asyncio.run(first.send("the answer he waited for")) is None
        assert first.undelivered() == 1

        second = W.WhatsApp(creds(), store=app.store)
        second.to = "919000000001"
        assert second.undelivered() == 1, "the restart lost the queue"
        sent = []

        async def up(payload):
            sent.append(payload["text"]["body"])
            return {"messages": [{"id": str(len(sent))}]}

        monkeypatch.setattr(second, "_post", up)
        assert asyncio.run(second.send("after the restart")) is not None
        joined = " ".join(sent).lower()
        assert "one message didn't get through earlier" in joined
        assert "the answer he waited for" in joined
        assert second.undelivered() == 0
    finally:
        srv.stop()


PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def test_a_document_that_fails_is_kept_with_its_name(tmp_path, monkeypatch):
    """A PDF he asked for is worth more than a sentence: it waits in the
    same outbox, keeps the name he will read, and the temp file is only
    deleted once it has actually gone through (12-16)."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {})
    try:
        pdf = tmp_path / "tmp7a2f.pdf"
        pdf.write_bytes(PDF)
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

        async def down(method, **kw):
            raise RuntimeError(NEVER_LEFT)

        monkeypatch.setattr(tg, "_post", down)
        assert asyncio.run(tg.send_document(
            str(pdf), caption="Your quote",
            name="quote-2026-12-16.pdf")) is False
        assert tg.undelivered() == 1, "the file was dropped"
        assert pdf.exists(), "the only copy was deleted before it was sent"

        calls = []
        second = T.Telegram(token="t", allowed_users=[1], store=app.store)
        assert second.undelivered() == 1

        async def up(method, **kw):
            calls.append((method, kw.get("data"),
                          {k: v[0] for k, v in (kw.get("files") or {}).items()}))
            return {"message_id": 1}

        monkeypatch.setattr(second, "_post", up)
        assert asyncio.run(second.send("after the restart")) is not None
        docs = [f for m, _d, f in calls if m == "sendDocument"]
        assert docs and docs[0]["document"] == "quote-2026-12-16.pdf", calls
        assert second.undelivered() == 0
        assert not pdf.exists(), "the temp copy outlived its delivery"
    finally:
        srv.stop()


def test_a_whatsapp_document_keeps_its_name_across_the_retry(tmp_path,
                                                             monkeypatch):
    from test_core import make_app
    app, srv = make_app(tmp_path, {})
    try:
        pdf = tmp_path / "tmp7a2f.pdf"
        pdf.write_bytes(PDF)
        ch = W.WhatsApp(creds(), store=app.store)
        ch.to = "919000000001"

        async def down(payload):
            raise RuntimeError("graph 500")

        monkeypatch.setattr(ch, "_post", down)
        assert asyncio.run(ch.send_document(
            str(pdf), caption="Your quote",
            name="quote-2026-12-16.pdf")) is False
        assert ch.undelivered() == 1

        bodies = []
        second = W.WhatsApp(creds(), store=app.store)
        second.to = "919000000001"

        async def up(payload):
            bodies.append(payload)
            if payload.get("type") == "document":
                return {"messages": [{"id": "1"}]}
            return {"messages": [{"id": "2"}]}

        async def upload(data, mime, name):
            return "media-1"

        monkeypatch.setattr(second, "_post", up)
        monkeypatch.setattr(second, "_upload", upload)
        assert asyncio.run(second.send("after the restart")) is not None
        docs = [b for b in bodies if b.get("type") == "document"]
        assert docs and docs[0]["document"]["filename"] == "quote-2026-12-16.pdf"
        assert second.undelivered() == 0
    finally:
        srv.stop()


def test_a_telegram_send_that_may_have_landed_is_not_kept(monkeypatch):
    """The other class: the failure proves nothing about whether the words
    arrived, so they are not held for a second attempt. He is told once, on
    the next send that works, and the words are never repeated."""
    tg, state = _telegram(monkeypatch, err=MAY_HAVE_LANDED)
    assert asyncio.run(tg.send("the answer he waited for")) is None
    assert tg.undelivered() == 0, "it kept words that may have landed"
    state["fail"] = False
    assert asyncio.run(tg.send("the next line")) is not None
    sent = " ".join(state["sent"]).lower()
    assert T.Telegram.UNCONFIRMED_LINE.lower() in sent
    assert "the answer he waited for" not in sent, (
        "it sent the words again", state["sent"])
    assert tg.undelivered() == 0
