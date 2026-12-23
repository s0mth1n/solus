"""The row that was opened for the crash, and had no reader (main 12-17).

The obligation row is written before a send so that a crash between "the
answer is ready" and the platform's ACK leaves a record instead of nothing.
Nothing at boot ever looked at a pending row. So the one case the row exists
for was the one case nobody was told about: the ledger said a line was owed,
it stayed owed for ever, and the box came up looking like nothing had happened.

At boot a pending row that the outbox does not owe is a send that was in
flight when the box stopped. It becomes unconfirmed - the same state as a send
that may have landed - so it is never resent, and the sentence he already
knows is said once on the next send that works.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from stick import telegram as tgmod  # noqa: E402
from stick.store import Store  # noqa: E402
from stick.telegram import OUTBOX_KEY, Telegram  # noqa: E402


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(tgmod.asyncio, "sleep", _sleep)


def _boot(tmp_path, *, in_outbox=False):
    """A store with one row that was open when the process died, then a boot."""
    store = Store(str(tmp_path))
    did = store.delivery_add("telegram", "text", "The fare is 7,219 rupees.")
    if in_outbox:
        # the queue still owes this one: it is not a crash, it is a retry
        import json
        store.kv_set(OUTBOX_KEY, json.dumps(
            [{"kind": "text", "text": "The fare is 7,219 rupees.",
              "id": did}]))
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
    return tg, store, did


def test_a_send_that_was_in_flight_is_recorded_as_doubt_at_boot(tmp_path):
    tg, store, did = _boot(tmp_path)
    row = [r for r in store.delivery_rows(limit=10) if r["id"] == did][0]
    assert row["state"] == "unconfirmed", (
        "a send in flight when the box stopped is a doubt, not an owed line "
        "that nothing will ever close: " + repr(row))
    assert "in flight" in row["error"], row
    assert len(tg._unconfirmed) == 1, tg._unconfirmed


def test_the_doubt_is_said_once_on_the_next_send_that_works(tmp_path):
    tg, store, did = _boot(tmp_path)
    asyncio.run(tg.send("Here is something else.", reply_to=1))
    assert any(Telegram.UNCONFIRMED_LINE in t for t in tg.sent), tg.sent
    asyncio.run(tg.send("And another thing.", reply_to=1))
    said = [t for t in tg.sent if Telegram.UNCONFIRMED_LINE in t]
    assert len(said) == 1, tg.sent


def test_a_row_the_outbox_still_owes_is_left_alone(tmp_path):
    """The queue will settle this one; calling it a doubt would tell him a
    message may be lost and then deliver it, which is worse than either."""
    tg, store, did = _boot(tmp_path, in_outbox=True)
    row = [r for r in store.delivery_rows(limit=10) if r["id"] == did][0]
    assert row["state"] == "pending", row
    assert tg._unconfirmed == [], tg._unconfirmed


def test_a_row_is_never_both_swept_and_resent(tmp_path):
    """The doubt is not a retry: the words are not sent again."""
    tg, store, did = _boot(tmp_path)
    asyncio.run(tg.send("Here is something else.", reply_to=1))
    assert not any("7,219" in t for t in tg.sent), tg.sent
