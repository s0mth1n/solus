"""A merge that never landed is not a merge (main 12-17).

edit_message posted through _post with a bare try/except. It could not fail
loudly, so send() could not tell a merge that landed from a line that went
nowhere: it kept the old message id, counted a merge, returned it, and the
fragment was never sent as anything. The words were lost and every part of the
record said the turn had spoken.

Three things follow from the one change - the edit goes through _post_quiet
like every other line that leaves - and each has a test here:

1. an edit that provably never left returns False, and the merge sends the
   fragment as its own message instead of dropping it;
2. an edit that may have landed is never sent again (a duplicate to a real
   person is worse than a delay): the doubt is recorded against the same
   delivery row and spoken on the next send that works;
3. a merge that lands settles the row it opened, so the ledger says sent.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from solus import telegram as tgmod  # noqa: E402
from solus.store import Store  # noqa: E402
from solus.telegram import Telegram  # noqa: E402

FOLLOW_UP = "That is the one I meant."


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    """_post_quiet sleeps between attempts; the test is about the outcome."""
    async def _sleep(_s):
        return None
    monkeypatch.setattr(tgmod.asyncio, "sleep", _sleep)


def _tg(tmp_path, edit_error=None):
    """A real Telegram and a real store, with the transport stubbed.

    _post is the wire: raising from it is what a real failed call does, so
    _post_quiet's classification runs for real.
    """
    store = Store(str(tmp_path))
    tg = Telegram("tok", [1], store=store)
    tg.chat_id = 1
    tg.sent, tg.edited = [], []
    n = [100]

    async def post(method, json=None, **kw):
        if method == "editMessageText":
            if edit_error is not None:
                raise edit_error
            tg.edited.append((json.get("message_id"), json.get("text", "")))
            return {"ok": True}
        if method == "sendMessage":
            n[0] += 1
            tg.sent.append((json or {}).get("text", ""))
            return {"message_id": n[0]}
        return {"ok": True}

    tg._post = post
    tg._threaded = lambda payload: payload
    return tg, store


def _first_send(tg):
    """The message the merge would join: a real send, then a follow-up."""
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for.", reply_to=1))


def test_a_merge_that_never_left_is_sent_as_its_own_message(tmp_path):
    tg, store = _tg(tmp_path, edit_error=RuntimeError("connection refused"))
    _first_send(tg)
    asyncio.run(tg.send(FOLLOW_UP, reply_to=1))
    assert tg.edited == [], tg.edited
    assert len(tg.sent) == 2, (
        "the fragment must reach him as its own message: " + repr(tg.sent))
    assert tg.sent[-1] == FOLLOW_UP
    assert tg.merged_this_turn == 0, (
        "a merge that did not land is not a merge")


def test_a_merge_that_may_have_landed_is_never_sent_twice(tmp_path):
    tg, store = _tg(tmp_path, edit_error=RuntimeError("ReadTimeout"))
    _first_send(tg)
    asyncio.run(tg.send(FOLLOW_UP, reply_to=1))
    assert len(tg.sent) == 1, (
        "the words may be on screen: sending them again is a duplicate: "
        + repr(tg.sent))
    rows = [r for r in store.delivery_rows(limit=50)
            if r["state"] == "unconfirmed"]
    assert rows, "the doubt must be recorded, not swallowed"
    # the row is the edit's, and its summary is the line it was joining
    assert rows[0]["kind"] == "editMessageText", rows[0]
    assert rows[0]["summary"] == "Here is the log you asked for.", rows[0]
    # and the doubt is spoken on the next send that works, once
    asyncio.run(tg.send("Something else entirely.", reply_to=1))
    assert any(Telegram.UNCONFIRMED_LINE in t for t in tg.sent), tg.sent


def test_a_merge_that_lands_settles_its_row(tmp_path):
    tg, store = _tg(tmp_path)
    _first_send(tg)
    asyncio.run(tg.send(FOLLOW_UP, reply_to=1))
    assert tg.merged_this_turn == 1
    assert len(tg.sent) == 1, tg.sent
    assert tg.edited and FOLLOW_UP in tg.edited[0][1]
    rows = store.delivery_rows(limit=50)
    assert [r["state"] for r in rows] == ["sent", "sent"], rows


def test_a_failed_merge_and_its_fallback_are_one_row(tmp_path):
    """One failure is one row: the fragment the merge could not place is the
    same words the fallback send carries, so the row the edit opened is the
    row the send settles - not a second row for the same line."""
    tg, store = _tg(tmp_path, edit_error=RuntimeError("connection refused"))
    _first_send(tg)
    asyncio.run(tg.send(FOLLOW_UP, reply_to=1))
    rows = store.delivery_rows(limit=50)
    assert len(rows) == 2, rows
    assert [r["state"] for r in rows] == ["sent", "sent"], rows
