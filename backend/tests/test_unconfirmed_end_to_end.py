"""A send that leaves and is never confirmed, end to end.

Driven through the channel with a transport that withholds the ack, rather
than through the unit: the three questions are what he is told, what the
queue records, and whether a late confirmation corrects the record (12-16).
"""

import asyncio

import pytest

from test_whatsapp import creds
from solus import whatsapp as W
from solus.store import Store


def _channel(tmp_path, behaviour):
    ch = W.WhatsApp(creds(), Store(str(tmp_path)))
    ch.to = "REDACTED"
    calls = []

    async def post(payload):
        calls.append(payload)
        return behaviour(calls)
    ch._post = post
    return ch, calls


def test_what_is_told_and_recorded_while_the_send_is_in_doubt(tmp_path):
    ch, calls = _channel(tmp_path, lambda c: {})      # 200, no ack, ever
    assert asyncio.run(ch.send("the answer he waited for")) is None
    # recorded: a ledger row in doubt, with the reason, and nothing queued
    rows = ch.deliveries()
    assert len(rows) == 1, rows
    assert rows[0]["state"] == "unconfirmed", rows
    assert "ack" in (rows[0]["error"] or "").lower(), rows
    assert not ch._outbox, "it was queued for a retry it must not have"
    # and the send is named, so a later check can tell which one is in doubt
    assert ch.unconfirmed and "the answer" in ch.unconfirmed[0]["text"].lower()
    assert len(calls) == 1, "it retried a send it could not confirm"


def test_a_confirmed_send_is_never_marked_in_doubt(tmp_path):
    ch, _calls = _channel(
        tmp_path, lambda c: {"messages": [{"id": "wamid.OK"}]})
    assert asyncio.run(ch.send("the answer")) is not None
    assert ch.unconfirmed == [], ch.unconfirmed
    # nothing is recorded as owed or in doubt: the ack is the record
    assert not [r for r in ch.deliveries()
                if r["state"] in ("unconfirmed", "pending", "stale")], (
        ch.deliveries())


def test_a_late_delivery_receipt_cannot_correct_the_record_today(tmp_path):
    """The honest third answer: WhatsApp confirms delivery with a `statuses`
    payload, and this channel never reads one - inbound() only walks
    `messages`. So an unconfirmed record is permanent today, not because a
    correction is refused but because the event that would carry it is not
    parsed (12-16)."""
    ch, _calls = _channel(tmp_path, lambda c: {})
    asyncio.run(ch.send("the answer"))
    receipt = {"object": "whatsapp_business_account", "entry": [{"changes": [
        {"field": "messages", "value": {"statuses": [
            {"id": "wamid.UNKNOWN", "status": "delivered",
             "recipient_id": "REDACTED"}]}}]}]}
    items = ch.inbound(receipt)
    assert items == [], items
    assert ch.deliveries()[0]["state"] == "unconfirmed"
