"""A redelivered webhook is not a second turn.

Meta redelivers a body when it believes the ack was lost, and retries for
days, so the same message must be one turn however many times it arrives -
including after a restart, which is when a redelivery is likeliest (12-16).
"""

import asyncio

from test_whatsapp import body_for, creds, http, make, sign
from solus import whatsapp as wa
from solus.store import Store


def _post(port, body):
    return http(port, "POST", "/webhook", body,
                {"X-Hub-Signature-256": sign(body),
                 "Content-Type": "application/json"})


def test_the_same_signed_body_twice_is_one_turn(tmp_path):
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            body = body_for("what time is my flight")
            first, _ = await _post(ch.port, body)
            second, out = await _post(ch.port, body)
            for _ in range(50):
                if got:
                    break
                await asyncio.sleep(0.02)
        finally:
            await ch.close()
        # the redelivery is still acked: a 500 would make Meta try again
        assert (first, second) == (200, 200)
        assert out == b"EVENT_RECEIVED", out
        assert len(got) == 1, got
    asyncio.run(go())


def test_a_redelivery_after_a_restart_is_still_one_turn(tmp_path):
    """The dedupe record lives in the store, not in memory: a crash between
    the ack and the turn is exactly when Meta redelivers."""
    async def go():
        body = body_for("what time is my flight")
        ch, got, st = make(tmp_path)
        await ch.start()
        try:
            await _post(ch.port, body)
            for _ in range(50):
                if got:
                    break
                await asyncio.sleep(0.02)
        finally:
            await ch.close()
        assert len(got) == 1, got

        again = []
        ch2 = wa.WhatsApp(creds(), Store(str(tmp_path)), port=0,
                          on_message=lambda item: again.append(item))
        await ch2.start()
        try:
            status, _ = await _post(ch2.port, body)
            for _ in range(50):
                await asyncio.sleep(0.02)
        finally:
            await ch2.close()
        assert status == 200
        assert again == [], again
    asyncio.run(go())


def test_two_different_messages_are_two_turns(tmp_path):
    """Dedupe must not swallow a real second message that happens to look
    like the first: the body differs, so the id differs."""
    async def go():
        ch, got, _ = make(tmp_path)
        await ch.start()
        try:
            for text, mid in (("what time is my flight", "wamid.1"),
                              ("and the gate?", "wamid.2")):
                body = body_for(text, mid=mid)
                await _post(ch.port, body)
            for _ in range(80):
                if len(got) >= 2:
                    break
                await asyncio.sleep(0.02)
        finally:
            await ch.close()
        assert [g["text"] for g in got] == ["what time is my flight",
                                           "and the gate?"], got
    asyncio.run(go())
