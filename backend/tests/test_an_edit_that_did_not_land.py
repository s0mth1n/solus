"""Every edit is a line he reads (main 12-17).

The merge in send() was the route where an edit's failure could lose words
outright, but it was never the only edit. A status line, a heartbeat, a
progress row and an approval card are all rewritten in place, and every one of
them posted through _post behind a bare try/except: a failed edit left no row,
no classification, no trace, and a caller that could not tell.

What is tested here:
- an edit that may have landed records the doubt on the row it opened, and the
  doubt is spoken once on the next send that works;
- an edit that provably never left records no doubt, because a caller may
  still get the words out another way;
- a card that could not be edited says its line as its own message instead of
  leaving buttons on screen that the next tap answers "Not waiting";
- a card that did land is not said twice;
- a worker's edit is never reported as a delivery, because a worker cannot
  know.
"""
import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from solus import telegram as tgmod  # noqa: E402
from solus.agent import Solus  # noqa: E402
from solus.store import Store  # noqa: E402
from solus.telegram import Telegram  # noqa: E402
from solus.workerd import LineTG  # noqa: E402


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(tgmod.asyncio, "sleep", _sleep)


def _tg(tmp_path, edit_error):
    store = Store(str(tmp_path))
    tg = Telegram("tok", [1], store=store)
    tg.chat_id = 1
    tg.sent = []
    n = [100]

    async def post(method, json=None, **kw):
        if method == "editMessageText":
            raise edit_error
        if method == "sendMessage":
            n[0] += 1
            tg.sent.append((json or {}).get("text", ""))
            return {"message_id": n[0]}
        return {"ok": True}

    tg._post = post
    tg._threaded = lambda payload: payload
    return tg, store


def test_an_edit_in_doubt_records_the_doubt_and_says_it_once(tmp_path):
    tg, store = _tg(tmp_path, RuntimeError("ReadTimeout"))
    landed = asyncio.run(tg.edit_message(41, "Researching the fare."))
    assert landed is False, "an edit that failed must not read as one"
    rows = store.delivery_rows(limit=10)
    assert [r["state"] for r in rows] == ["unconfirmed"], rows
    assert rows[0]["kind"] == "editMessageText", rows[0]
    asyncio.run(tg.send("Here is what I found.", reply_to=1))
    assert any(Telegram.UNCONFIRMED_LINE in t for t in tg.sent), tg.sent
    # once, not on every send after it
    asyncio.run(tg.send("And one more thing.", reply_to=1))
    said = [t for t in tg.sent if Telegram.UNCONFIRMED_LINE in t]
    assert len(said) == 1, tg.sent


def test_an_edit_that_provably_never_left_records_no_doubt(tmp_path):
    """A caller can still get these words out another way, so nothing is
    claimed about them being lost: the row stays pending and says owed."""
    tg, store = _tg(tmp_path, RuntimeError("ConnectError: connection refused"))
    landed = asyncio.run(tg.edit_message(41, "Researching the fare."))
    assert landed is False
    rows = store.delivery_rows(limit=10)
    assert [r["state"] for r in rows] == ["pending"], rows
    assert tg._unconfirmed == [], tg._unconfirmed


class _CardTg:
    """The card's transport: an edit that can fail, and say_raw to fall back
    to. Both are recorded so the test can see which one carried the line."""

    def __init__(self, landed):
        self.landed = landed
        self.edits, self.raw = [], []

    async def edit_message(self, mid, line, verbatim=False):
        self.edits.append((mid, line, verbatim))
        return self.landed

    async def say_raw(self, text, reply_to=None):
        self.raw.append((text, reply_to))
        return True


def _owner(tg):
    return SimpleNamespace(tg=tg, trace=lambda *a, **k: None)


CARD_LINE = "rm -rf /tmp/build: Approved."


def test_a_card_that_cannot_be_edited_is_said_as_its_own_message():
    tg = _CardTg(landed=False)
    asyncio.run(Solus._card_say(_owner(tg), 41, CARD_LINE, verbatim=True))
    assert tg.edits == [(41, CARD_LINE, True)], tg.edits
    assert tg.raw == [(CARD_LINE, 41)], (
        "the card must not be left looking live: " + repr(tg.raw))


def test_a_card_that_landed_is_not_said_twice():
    tg = _CardTg(landed=True)
    asyncio.run(Solus._card_say(_owner(tg), 41, CARD_LINE, verbatim=True))
    assert tg.raw == [], tg.raw


def test_a_worker_edit_is_not_a_delivery():
    """The parent does the edit; the child cannot see it land."""
    assert asyncio.run(LineTG().edit_message(41, "Done.")) is False


def test_a_card_on_a_transport_that_cannot_report_is_not_said_twice():
    """An app-only box and a worker cannot tell whether an edit landed. Their
    silence is not a failure, so the card is not said again - the same reading
    as a falsy message id that is not an error."""
    tg = _CardTg(landed=None)
    asyncio.run(Solus._card_say(_owner(tg), 41, CARD_LINE, verbatim=True))
    assert tg.edits == [(41, CARD_LINE, True)], tg.edits
    assert tg.raw == [], tg.raw


def _sweep_owner(tg, tids=(3, 5, 9)):
    a = object.__new__(Solus)
    a.traces = []
    a.trace = lambda *x, **k: a.traces.append((x, k))
    a.pending_approvals = {t: {"mid": 100 + t, "expires": 1} for t in tids}
    a._approval_expired = lambda pend: "This card expired at 10:00."
    a._approval_close = lambda tid: a.pending_approvals.pop(tid, None)
    a.tg = tg
    return a


class _SweepTg:
    def __init__(self, landed):
        self.landed = landed
        self.edits, self.raw = [], []

    async def edit_message(self, mid, line, verbatim=False):
        self.edits.append(mid)
        return self.landed

    async def say_raw(self, text, reply_to=None):
        self.raw.append(text)
        return True


def test_the_expiry_sweep_says_at_most_one_line():
    """Forty open cards on a dead channel is forty sends in a loop that is
    already failing. Every card records its own failure; one line is said."""
    tg = _SweepTg(landed=False)
    a = _sweep_owner(tg)
    closed = asyncio.run(a._expire_cards())
    assert closed == 3, closed
    assert len(tg.edits) == 3, "every card is still attempted once"
    assert len(tg.raw) == 1, tg.raw
    assert "3 cards in all" in tg.raw[0], tg.raw[0]
    unsaid = [t for t in a.traces if t[0] and t[0][0] == "approval_expired_unsaid"]
    assert len(unsaid) == 3, a.traces


def test_the_expiry_sweep_says_nothing_when_the_cards_close():
    tg = _SweepTg(landed=True)
    a = _sweep_owner(tg)
    assert asyncio.run(a._expire_cards()) == 3
    assert tg.raw == [], tg.raw
