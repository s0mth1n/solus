"""A dropped line's row stops being true when it is dropped (main 12-17).

The outbox is bounded, and past the cap the oldest item is dropped. Its
delivery row stayed 'pending': the record saying a line was still owed by a
queue that no longer held it. The next boot found it and called it a doubt,
which is the right answer arriving a restart too late - between the drop and
the boot the ledger said something was owed and nothing was going to send it.

Stale is the state the recovery line already counts, so marking the row at the
moment of dropping puts those lines into the announcement he already gets.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from stick import telegram as tgmod  # noqa: E402
from stick.store import Store  # noqa: E402
from stick.telegram import Telegram  # noqa: E402


def _tg(tmp_path, cap):
    store = Store(str(tmp_path))
    tg = Telegram("tok", [1], store=store)
    tg.chat_id = 1
    tg.sent = []

    async def post(method, json=None, **kw):
        if method == "sendMessage":
            tg.sent.append((json or {}).get("text", ""))
            return {"message_id": 1}
        return {"ok": True}

    tg._post = post
    tg._threaded = lambda payload: payload
    return tg, store


def test_a_line_pushed_off_the_outbox_is_stale_not_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(tgmod, "OUTBOX_CAP", 2)
    tg, store = _tg(tmp_path, 2)
    first = tg._queue("The first answer.")
    tg._queue("The second answer.")
    tg._queue("The third answer.")      # pushes the first one off the end

    assert first["text"] not in [it["text"] for it in tg._outbox], tg._outbox
    row = [r for r in store.delivery_rows(limit=20)
           if r["id"] == first["id"]][0]
    assert row["state"] == "stale", (
        "the record must stop saying a line is owed the moment the queue "
        "stops holding it: " + repr(row))
    assert "outbox was full" in row["error"], row
    # the two still queued are still owed
    queued = [r for r in store.delivery_rows(limit=20) if r["state"] == "pending"]
    assert len(queued) == 2, queued


def test_the_dropped_line_is_in_the_recovery_announcement(tmp_path, monkeypatch):
    """The line he already gets about an outage now counts the ones the
    outage pushed off the end."""
    monkeypatch.setattr(tgmod, "OUTBOX_CAP", 1)
    tg, store = _tg(tmp_path, 1)
    tg._queue("The answer he never got.")
    tg._queue("Another answer.")        # drops the first
    said = asyncio.run(tg._announce_gap())
    assert said is True
    assert any("went stale and were not sent" in t for t in tg.sent), tg.sent
    assert any("never got" in t for t in tg.sent), tg.sent


def test_the_next_boot_finds_nothing_to_guess(tmp_path, monkeypatch):
    """After the drop the row is stale, so the boot sweep that turns in-flight
    rows into doubts has nothing left to reinterpret."""
    monkeypatch.setattr(tgmod, "OUTBOX_CAP", 1)
    tg, store = _tg(tmp_path, 1)
    tg._queue("The answer he never got.")
    tg._queue("Another answer.")
    reborn = Telegram("tok", [1], store=store)
    assert reborn._unconfirmed == [], reborn._unconfirmed
