"""A send is sent only when the server acked it with a wamid.

Measured before this: three responses - a real ack, an empty 200, and a 200
carrying an error body - all returned a message id and were remembered as
delivered, so the caller could not tell a delivery from a silence.

The discipline is Baileys' (WhiskeySockets/Baileys, packages/baileys/src/
Socket/messages-send.ts at 20e78d4, read here: awaitServerAck at 987/1000
and used at 1839; waitForAck defined at 1901, called at 1936 and 1996,
throwing "Server rejected the message" on an error ack and timing out on
config.defaultQueryTimeoutMs). A response with no wamid is unconfirmed: it may
have gone, which is not the same as "it did not go", and neither may be
reported as sent (12-16).
"""

import asyncio

import pytest

from stick import whatsapp as W
from stick.store import Store


def _ch(tmp_path, response):
    ch = W.WhatsApp({"phone_id": "p", "token": "t"}, Store(str(tmp_path)))
    ch.to = "919000000001"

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
    # NOT queued: a message that may have landed must never be resent
    assert not ch._outbox, "an unconfirmed send was queued for retry"
    assert ch.unconfirmed, "an unconfirmed send was not reported at all"
    assert "the answer" in ch.unconfirmed[0]["text"].lower()


def test_an_error_body_at_200_is_a_failure(tmp_path):
    """The check lives in _post, so this drives _post itself: a 200 whose
    body is an error must raise, not be read as a delivery."""
    # no fake _post here: this test drives the real one
    from test_whatsapp import creds
    ch = W.WhatsApp(creds(), Store(str(tmp_path)))
    ch.to = "919000000001"

    class R:
        status_code = 200

        def json(self):
            return {"error": {"message": "boom"}}

    class C:
        async def post(self, *a, **k):
            return R()
    ch._client = C()
    with pytest.raises(RuntimeError):
        asyncio.run(ch._post({"x": 1}))


def test_a_socket_that_never_answers_times_out_rather_than_succeeding(
        tmp_path):
    """The case an ack discipline cannot cover: the connection stays up and
    nothing comes back. It must end as a failure, not as remembered."""
    ch = _ch(tmp_path, asyncio.TimeoutError())
    assert _send(ch) is None
    assert not ch._outbox, "an unanswered send was queued for retry"
    # and it must say which send is in doubt: a timeout that left the send
    # looking confirmed is a check that cannot fail (12-16)
    assert ch.unconfirmed, "an unanswered send was not reported at all"
    assert "the answer" in ch.unconfirmed[0]["text"].lower(), ch.unconfirmed


def test_a_send_with_an_ack_is_not_queued(tmp_path):
    ch = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    assert _send(ch) is not None
    assert not ch._outbox, "a delivered send was queued again"
