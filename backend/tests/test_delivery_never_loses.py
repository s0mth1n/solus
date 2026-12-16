"""A message that fails to send is never swallowed, and a long answer is
split rather than truncated.

Both are what the owner experiences on a bad network or with a long reply:
he either gets the words late with one line saying what happened, or he gets
all of them. Neither path may end in silence (12-16).
"""

import asyncio

import pytest

from solus import telegram as T
from solus import whatsapp as W
from test_whatsapp import creds


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)


def _telegram(monkeypatch):
    tg = T.Telegram(token="t", allowed_users=[1])
    state = {"fail": True, "sent": []}

    async def post(method, **kw):
        if state["fail"]:
            raise RuntimeError("network down")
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
    ch.to = "REDACTED"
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
