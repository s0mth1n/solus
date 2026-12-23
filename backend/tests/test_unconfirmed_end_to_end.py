"""A send that leaves and is never confirmed, end to end.

Driven through the channel with a transport that withholds the ack, rather
than through the unit: the three questions are what he is told, what the
queue records, and whether a late confirmation corrects the record (12-16).
"""

import asyncio

import pytest

from test_whatsapp import creds
from stick import whatsapp as W
from stick.store import Store


def _channel(tmp_path, behaviour):
    ch = W.WhatsApp(creds(), Store(str(tmp_path)))
    ch.to = "919000000001"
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


def test_a_receipt_with_no_candidate_changes_nothing(tmp_path):
    """The other side of the rule: a receipt that fits nothing must not be
    attached to a send it cannot be shown to belong to."""
    ch, _calls = _channel(tmp_path, lambda c: {})
    asyncio.run(ch.send("the answer"))
    receipt = {"object": "whatsapp_business_account", "entry": [{"changes": [
        {"field": "messages", "value": {"statuses": [
            {"id": "wamid.UNKNOWN", "status": "delivered",
             "recipient_id": "919000000001"}]}}]}]}
    ch.unconfirmed.clear()            # nothing left to match against
    ch.inbound(receipt)
    assert ch.deliveries()[0]["state"] == "unconfirmed"


def _receipt(status="delivered"):
    return {"object": "whatsapp_business_account", "entry": [{"changes": [
        {"field": "messages", "value": {"statuses": [
            {"id": "wamid.X", "status": status,
             "recipient_id": "919000000001"}]}}]}]}


def test_one_candidate_is_resolved_by_a_receipt(tmp_path):
    ch, _calls = _channel(tmp_path, lambda c: {})
    asyncio.run(ch.send("the answer"))
    assert ch.deliveries()[0]["state"] == "unconfirmed"
    ch.inbound(_receipt())
    assert ch.unconfirmed == [], ch.unconfirmed
    assert ch.deliveries()[0]["state"] == "sent", ch.deliveries()


def test_two_candidates_stay_unconfirmed(tmp_path):
    """Picking the most recent of several is a guess dressed as a fact."""
    ch, _calls = _channel(tmp_path, lambda c: {})
    asyncio.run(ch.send("the first answer"))
    asyncio.run(ch.send("the second answer"))
    assert len(ch.unconfirmed) == 2
    ch.inbound(_receipt())
    assert len(ch.unconfirmed) == 2, ch.unconfirmed
    assert all(r["state"] == "unconfirmed" for r in ch.deliveries())


def test_the_sentence_comes_once_on_the_next_turn(tmp_path):
    import time as _t
    ch, _calls = _channel(tmp_path, lambda c: {})
    asyncio.run(ch.send("the answer"))
    assert ch.unconfirmed and not ch.unconfirmed[0].get("told")
    # younger than the quiet period: nothing is said yet
    asyncio.run(ch.send("a later reply"))
    assert not ch.unconfirmed[0].get("told")
    # old enough: the next turn says it, once, before its own reply
    ch.unconfirmed[0]["ts"] = _t.time() - 400
    said = []
    async def ok(text):
        said.append(text)
        return 1
    ch._send_text = ok
    asyncio.run(ch.send("the next reply"))
    assert said and "never got word" in said[0], said
    assert ch.unconfirmed[0]["told"] is True
    said.clear()
    asyncio.run(ch.send("another reply"))
    assert not [t for t in said if "never got word" in t], said
