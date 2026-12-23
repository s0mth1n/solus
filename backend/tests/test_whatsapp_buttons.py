"""Approval cards on WhatsApp, and the negative that matters more.

He has said being asked for approval repeatedly irritates him, so the test
that matters is that work he already asked for completes with no button
anywhere. The happy path is second (12-16).

Row 92 names interactive buttons as the WhatsApp gap against Hermes. They
exist in both directions here; what was missing was the same ack discipline
the text path got, so a card could vanish without a trace.
"""

import asyncio

import pytest

from test_whatsapp import creds
from stick import whatsapp as W
from stick.store import Store


def _ch(tmp_path, response):
    ch = W.WhatsApp(creds(), Store(str(tmp_path)))
    ch.to = "919000000001"
    sent = []

    async def post(payload):
        sent.append(payload)
        return response
    ch._post = post
    return ch, sent


def test_work_he_asked_for_never_raises_a_button(tmp_path):
    """The negative, built first: a plain reply carries no interactive
    payload, so nothing asks him to confirm what he already asked for."""
    ch, sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    asyncio.run(ch.send("here is the answer you asked for"))
    assert sent, "nothing was sent"
    for payload in sent:
        assert payload.get("type") != "interactive", payload
        assert "interactive" not in payload, payload


def test_a_card_goes_as_reply_buttons(tmp_path):
    ch, sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    asyncio.run(ch.send("run the migration?", buttons=[("Yes", "yes"),
                                                       ("No", "no")]))
    assert sent and sent[0]["type"] == "interactive", sent
    buttons = sent[0]["interactive"]["action"]["buttons"]
    assert [b["reply"]["id"] for b in buttons] == ["yes", "no"], buttons


def test_a_card_with_no_ack_is_unconfirmed_not_remembered(tmp_path):
    ch, sent = _ch(tmp_path, {})           # 200, no wamid
    assert asyncio.run(ch.send("run the migration?",
                               buttons=[("Yes", "yes")])) is None
    assert ch.unconfirmed, "a card that may never have shown was not flagged"


def test_a_tapped_button_comes_back_as_the_decision(tmp_path):
    """The answer routes on the same callback path a Telegram tap takes."""
    ch, _sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "919000000001", "id": "wamid.1", "type": "interactive",
         "interactive": {"type": "button_reply",
                         "button_reply": {"id": "yes", "title": "Yes"}}}]}}]}]}
    items = ch.inbound(payload)
    assert len(items) == 1, items
    assert items[0]["callback_id"] == "yes", items[0]
    assert items[0]["data"] == "yes", items[0]


def test_a_card_too_long_to_be_buttons_still_reaches_him_as_text(tmp_path):
    """The docstring says a card is never silently dropped. Pin it: a title
    over the limit must arrive as text naming the labels, and this reds if
    the fallback returns None instead."""
    ch, sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    long_label = "Yes, run the migration on the production database now"
    assert len(long_label) > W.BUTTON_TITLE
    assert asyncio.run(ch.send("run the migration?",
                               buttons=[(long_label, "yes")])) is not None
    assert sent, "nothing was sent at all"
    assert sent[0].get("type") != "interactive", sent[0]
    body = sent[0]["text"]["body"]
    assert long_label in body, body
    assert "run the migration?" in body, body
