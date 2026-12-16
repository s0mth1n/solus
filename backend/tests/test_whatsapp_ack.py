"""A send is sent only when the server acked it with a wamid.

Measured before this: three responses - a real ack, an empty 200, and a 200
carrying an error body - all returned a message id and were remembered as
delivered, so the caller could not tell a delivery from a silence.

The discipline is Baileys' (WhiskeySockets/Baileys, packages/baileys/src/
Socket/messages-send.ts at 20e78d4: the awaitServerAck option resolves only
after the server acknowledged, rejects on an error ack, and waitForAck times
out rather than assuming). A response with no wamid is unconfirmed: it may
have gone, which is not the same as "it did not go", and neither may be
reported as sent (12-16).
"""

import asyncio

import pytest

from solus import whatsapp as W
from solus.store import Store


def _ch(tmp_path, response):
    ch = W.WhatsApp({"phone_id": "p", "token": "t"}, Store(str(tmp_path)))
    ch.to = "REDACTED"

    async def post(payload):
        if isinstance(response, Exception):
            raise response
        return response
    ch._post = post
    return ch


def _send(ch):
    return asyncio.run(ch.send("the answer"))


def test_a_real_ack_is_sent(tmp_path):
    ch = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    assert _send(ch) is not None


def test_an_empty_200_is_unconfirmed_not_sent(tmp_path):
    """It may have gone; it is not remembered as delivered and it is queued
    so it is not lost either."""
    ch = _ch(tmp_path, {})
    assert _send(ch) is None
    assert ch._outbox, "an unconfirmed send was dropped, not queued"


def test_an_error_body_at_200_is_a_failure(tmp_path):
    ch = _ch(tmp_path, {"error": {"message": "boom"}})
    assert _send(ch) is None
    assert ch._outbox, "a failed send was dropped, not queued"


def test_a_socket_that_never_answers_times_out_rather_than_succeeding(
        tmp_path):
    """The case an ack discipline cannot cover: the connection stays up and
    nothing comes back. It must end as a failure, not as remembered."""
    ch = _ch(tmp_path, asyncio.TimeoutError())
    assert _send(ch) is None
    assert ch._outbox, "an unanswered send was dropped, not queued"


def test_a_send_with_an_ack_is_not_queued(tmp_path):
    ch = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    assert _send(ch) is not None
    assert not ch._outbox, "a delivered send was queued again"
