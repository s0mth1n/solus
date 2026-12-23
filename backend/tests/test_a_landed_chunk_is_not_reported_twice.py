"""A doubt after a landed piece is recorded on the send's own row (#164).

_obligation_settled keeps the id of the row that landed so a later report in
the same send can reuse it, but nothing read it: _note_unconfirmed only asked
for the failed row, so a doubt recorded after a piece landed wrote a second
row for words the ledger already had. The tail of a part-sent message is a
different thing: it is owed, so it keeps its own pending row by design.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import stick.telegram as telegram  # noqa: E402


class _FakeStore:
    def __init__(self):
        self.added = []
        self.settled = []
        self.unconfirmed = []

    def delivery_add(self, *a, **k):
        self.added.append((a, k))
        return 999

    def delivery_unconfirmed(self, did, why):
        self.unconfirmed.append(did)

    def delivery_sent(self, did):
        self.settled.append(did)


def _tg():
    tg = object.__new__(telegram.Telegram)
    tg._store = _FakeStore()
    tg._unconfirmed = []
    tg._outbox = []
    tg._last_obligation = None
    tg._open_obligation = None
    return tg


def test_a_landed_chunk_is_not_reported_a_second_time():
    tg = _tg()
    tg._obligation_settled(7)
    did = tg._note_unconfirmed("the answer", "no answer from telegram")
    assert tg._store.added == [], (
        "a second row was written for words the ledger already has as sent")
    assert did == 7 and tg._store.unconfirmed == [7]


def test_the_settled_row_is_adopted_once():
    tg = _tg()
    tg._obligation_settled(7)
    tg._note_unconfirmed("the answer", "no answer")
    tg._note_unconfirmed("another send", "no answer")
    assert len(tg._store.added) == 1      # the second doubt is a new send
