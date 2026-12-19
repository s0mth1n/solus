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


# THE INPUT HAS TO BE ONE THIS DOOR RECEIVES. A first probe fed Telegram's
# "403 chat not found" to this channel and concluded the dead mark was
# broken; it is not, because WhatsApp never returns that string. The dead
# class is written against Meta's codes - 131026 (message undeliverable),
# "not a whatsapp user", "invalid whatsapp number" - so a test for it uses
# those and not another door's wording (12-17).


def _ch(monkeypatch, error):
    clock = Clock()
    monkeypatch.setattr(W.time, "time", clock)
    ch = W.WhatsApp(creds(), Store(tempfile.mkdtemp()))
    ch.to = "919000000001"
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


def test_a_window_longer_than_we_hold_a_message_drops_it_now(monkeypatch):
    """A refusal of an hour against a one-hour deadline is not a wait, it is
    a drop: parking it and dropping it silently later is the worse answer."""
    ch, calls, clock = _ch(
        monkeypatch, "[130429] Rate limit hit: retry after 3600")
    asyncio.run(ch.send("the answer"))
    asyncio.run(ch._flush_outbox(force=True))
    owed = [it for it in ch._outbox if not it.get("notice")]
    assert not owed, ("a message we can never send is still queued", owed)
    notice = [it for it in ch._outbox if it.get("notice")]
    assert notice and "longer than I hold" in notice[0]["text"], notice
    rows = ch.deliveries()
    dead = [r for r in rows if r["state"] in ("dead", "stale")]
    assert len(dead) == 1, rows
    assert "longer than we hold" in (dead[0]["error"] or ""), dead


def test_a_stated_window_is_never_undercut(monkeypatch):
    ch, calls, clock = _ch(
        monkeypatch, "[130429] Rate limit hit: retry after 120")
    asyncio.run(ch.send("the answer"))
    asyncio.run(ch._flush_outbox(force=True))
    wait = ch._outbox[0]["next_at"] - T0
    assert wait >= 120, ("came back before the window it was given", wait)
    assert wait <= 120 + W.FLOOD_SLACK + 1, wait


def test_telegram_drops_a_window_longer_than_it_holds(monkeypatch):
    """Same rule on the door he actually uses: a refusal of an hour against a
    one-hour deadline is a drop, not a wait at the cap."""
    from solus import telegram as T
    from solus.store import Store
    clock = Clock()
    monkeypatch.setattr(T.time, "time", clock)
    tg = T.Telegram(token="t", allowed_users=[1],
                    store=Store(str(tempfile.mkdtemp())))

    async def post(method, **kw):
        raise RuntimeError("429 Too Many Requests: retry after 3600")
    monkeypatch.setattr(tg, "_post", post)
    asyncio.run(tg.send("the answer"))
    asyncio.run(tg._flush_outbox(force=True))
    owed = [it for it in tg._outbox if not it.get("notice")]
    assert not owed, ("a message we can never send is still queued", owed)
    rows = tg.deliveries()
    assert [r for r in rows if r["state"] in ("dead", "stale")], rows
    notice = [it for it in tg._outbox if it.get("notice")]
    assert notice and "longer than I hold" in notice[0]["text"], notice
