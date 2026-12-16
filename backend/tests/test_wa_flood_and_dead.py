"""Row 12 on the WhatsApp door: a flood wait honoured, a dead number marked.

Measured on main 56fad617 by driving the channel: a platform answering
"429 Too Many Requests: retry after 3600" was retried 30 seconds later - the
generic backoff, inside the penalty window, which is what gets an account
flagged on this API - and "403 chat not found" spent six calls and left the
row pending with no dead mark, because the failure never reached the
classifier (12-17).
"""

import asyncio
import tempfile

from test_whatsapp import creds
from solus import whatsapp as W
from solus.store import Store

T0 = 1_000_000.0


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


def _ch(monkeypatch, error):
    clock = Clock()
    monkeypatch.setattr(W.time, "time", clock)
    ch = W.WhatsApp(creds(), Store(tempfile.mkdtemp()))
    ch.to = "REDACTED"
    calls = []

    async def post(payload):
        calls.append(payload)
        raise RuntimeError(error)
    ch._post = post
    return ch, calls, clock


def test_a_flood_wait_is_honoured_and_capped(monkeypatch):
    ch, calls, clock = _ch(monkeypatch, "RuntimeError: [130429] Rate limit hit")
    asyncio.run(ch.send("the answer"))
    asyncio.run(ch._flush_outbox(force=True))
    assert ch._outbox, "nothing was queued"
    wait = ch._outbox[0]["next_at"] - T0
    # the platform asked for an hour; we must not come back in 30 seconds,
    # and the wait is capped so the retry still lands inside our deadline
    assert wait >= W.FLOOD_FLOOR, ("retried inside the penalty window",
                                   wait)
    assert wait <= W.FLOOD_CAP + W.FLOOD_SLACK + 1, wait


def test_a_dead_number_is_marked_once_and_not_retried(monkeypatch):
    ch, calls, clock = _ch(monkeypatch, "[131026] Message undeliverable")
    asyncio.run(ch.send("the answer"))
    asyncio.run(ch._flush_outbox(force=True))
    assert ch.target_dead(), ("a 403 did not mark the number dead",
                              [r["state"] for r in ch.deliveries()])
    dead = [r for r in ch.deliveries() if r["state"] == "dead"]
    assert len(dead) == 1, ch.deliveries()
    calls.clear()
    asyncio.run(ch.send("the next message"))
    assert len(calls) <= 2, ("a known-dead number spent a retry budget",
                             len(calls))
