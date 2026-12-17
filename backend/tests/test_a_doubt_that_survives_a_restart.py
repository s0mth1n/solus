"""A doubt outlives the process that felt it (main 12-17).

The row is in the store and the sentence was in memory. So a box that
restarted after an ambiguous failure forgot to tell him at all: the ledger knew
a message may not have gone through, and he never heard. Recording the doubt
and then losing the telling is the same defect as recording an owed line and
never reading it, from the other side.

told_at on the row is what makes "said once" mean once across restarts. The
boot only loads the untold ones; the sentence is said by the next send that
works, because at boot the channel is exactly what is in doubt, and the words
themselves are never resent.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from solus import telegram as tgmod  # noqa: E402
from solus.store import Store  # noqa: E402
from solus.telegram import Telegram  # noqa: E402

WORDS = "the answer he waited for"
#: a failure that proves nothing about whether the words arrived. "network
#: down" is in the never-left list on current main, so it is the wrong error
#: for a doubt: a read timeout is a real one.
MAY_HAVE_LANDED = "ReadTimeout"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(tgmod.asyncio, "sleep", _sleep)


class _Wire:
    """One store, one wire, any number of processes over it."""

    def __init__(self, path):
        self.store = Store(str(path))
        self.sent = []
        self.fail = None            # an error string, or None for a good wire

    def boot(self):
        tg = Telegram("tok", [1], store=self.store)
        tg.chat_id = 1
        sent, fail = self.sent, self

        async def post(method, json=None, **kw):
            if fail.fail:
                raise RuntimeError(fail.fail)
            sent.append((json or {}).get("text", ""))
            return {"message_id": len(sent)}

        tg._post = post
        tg._threaded = lambda payload: payload
        return tg


def _doubt_row(wire):
    rows = [r for r in wire.store.delivery_rows(limit=20)
            if r["state"] == "unconfirmed"]
    assert len(rows) == 1, rows
    return rows[0]


def test_a_restart_after_a_doubt_still_tells_him(tmp_path):
    wire = _Wire(tmp_path)
    first = wire.boot()
    wire.fail = MAY_HAVE_LANDED
    asyncio.run(first.send(WORDS))
    assert _doubt_row(wire)["told_at"] is None

    # the process ends and a new one opens the same store
    second = wire.boot()
    assert len(second._unconfirmed) == 1, (
        "the restart forgot the doubt entirely: " + repr(second._unconfirmed))
    wire.fail = None
    asyncio.run(second.send("here is something else"))
    said = [t for t in wire.sent if Telegram.UNCONFIRMED_LINE in t]
    assert len(said) == 1, wire.sent
    assert _doubt_row(wire)["told_at"] is not None, (
        "the telling was not recorded, so the next start says it again")


def test_a_second_restart_does_not_say_it_again(tmp_path):
    wire = _Wire(tmp_path)
    wire.fail = MAY_HAVE_LANDED
    asyncio.run(wire.boot().send(WORDS))
    wire.fail = None
    asyncio.run(wire.boot().send("here is something else"))

    third = wire.boot()
    assert third._unconfirmed == [], third._unconfirmed
    asyncio.run(third.send("and another thing"))
    said = [t for t in wire.sent if Telegram.UNCONFIRMED_LINE in t]
    assert len(said) == 1, ("it said the doubt twice", wire.sent)


def test_the_doubt_is_not_said_while_the_channel_is_still_down(tmp_path):
    """At boot the channel is exactly what is in doubt, so the sentence waits
    for a send that works.

    The channel here refuses the connection, which proves the notice never
    left, so it is not counted as told and the next working send says it. (A
    failure that MAY have carried the notice is a different case and the
    product counts that one as told on purpose: a second copy of the sentence
    is worse than the doubt going unmentioned once.)"""
    wire = _Wire(tmp_path)
    wire.fail = MAY_HAVE_LANDED
    asyncio.run(wire.boot().send(WORDS))

    wire.fail = "ConnectError: connection refused"
    still_down = wire.boot()
    assert len(still_down._unconfirmed) == 1
    asyncio.run(still_down.send("this will fail too"))
    assert not [t for t in wire.sent if Telegram.UNCONFIRMED_LINE in t]
    assert _doubt_row(wire)["told_at"] is None, (
        "it counted a sentence the channel never carried")

    # and when the channel really is back, the sentence is said, once
    wire.fail = None
    asyncio.run(wire.boot().send("here is something else"))
    assert len([t for t in wire.sent if Telegram.UNCONFIRMED_LINE in t]) == 1


def test_the_words_are_never_resent_across_the_restart(tmp_path):
    wire = _Wire(tmp_path)
    wire.fail = MAY_HAVE_LANDED
    asyncio.run(wire.boot().send(WORDS))
    wire.fail = None
    second = wire.boot()
    asyncio.run(second.send("here is something else"))
    asyncio.run(second._flush_outbox(force=True))
    assert not [t for t in wire.sent if WORDS in t], (
        "a doubt is not a retry: " + repr(wire.sent))
    assert second.undelivered() == 0


def _plant(wire, n, age=0.0):
    """Rows as an older store would hold them: unconfirmed, nobody told."""
    import time as _time
    ids = []
    for i in range(n):
        did = wire.store.delivery_add("telegram", "text",
                                      f"message {i} he waited for")
        wire.store.delivery_unconfirmed(did, "network down")
        if age:
            wire.store.db.execute("UPDATE delivery SET ts=? WHERE id=?",
                                  (_time.time() - age, did))
            wire.store.db.commit()
        ids.append(did)
    return ids


def test_a_whole_load_of_doubts_is_one_sentence_naming_how_many(tmp_path):
    """An older store gains the column as NULL, so the first start can find a
    dozen doubts at once. A sweep is not a person: one sentence, once, and it
    says how many."""
    wire = _Wire(tmp_path)
    ids = _plant(wire, 3)
    tg = wire.boot()
    assert len(tg._unconfirmed) == 3, tg._unconfirmed

    asyncio.run(tg.send("here is something else"))
    doubts = [t for t in wire.sent
              if Telegram.UNCONFIRMED_LINE in t
              or "3 messages may not have gone through" in t]
    assert len(doubts) == 1, ("one sentence, not one per row", wire.sent)
    assert "3 messages" in doubts[0], doubts[0]

    rows = {r["id"]: r for r in wire.store.delivery_rows(limit=20)}
    assert all(rows[i]["told_at"] is not None for i in ids), (
        "the whole load is told at that moment", rows)
    assert wire.boot()._unconfirmed == []


def test_a_doubt_from_weeks_ago_is_a_gap_not_a_doubt(tmp_path):
    """The sentence offers to repeat a message he asked about minutes ago. A
    weeks-old row is a gap, and the gap has its own line."""
    wire = _Wire(tmp_path)
    ids = _plant(wire, 2, age=14 * 24 * 3600)
    tg = wire.boot()
    assert tg._unconfirmed == [], tg._unconfirmed
    rows = {r["id"]: r for r in wire.store.delivery_rows(limit=20)}
    assert all(rows[i]["state"] == "stale" for i in ids), rows
    assert all(rows[i]["told_at"] is not None for i in ids), rows
    asyncio.run(tg._announce_gap())
    assert any("went stale" in t for t in wire.sent), wire.sent
