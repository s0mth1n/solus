"""A merged follow-up joins the message it is appended to, and only that one.

A one-line follow-up that points back ("That is the one I meant.") is edited
onto the message sent just before it, by id: send() keeps the id of the LAST
piece it sent. But the text it kept to rebuild that message was the whole
reply cut to 4000 characters - the FIRST piece's words. So after a reply long
enough to go as two messages, a follow-up rewrote the second message with the
first message's text: he read the first part twice, and the second part was
gone from the chat (12-19).

A reply just under the cap had the other half of the same fault: the old text
plus the follow-up was cut to 4000, so the follow-up's end was dropped from an
edit that "landed".

The transport is stubbed at _post, so the real split, merge and edit run.
"""
import asyncio

import pytest

from solus import telegram as tgmod
from solus.store import Store
from solus.telegram import Telegram

FOLLOW_UP = "That is the one I meant."


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(tgmod.asyncio, "sleep", _sleep)


def _tg(tmp_path):
    tg = Telegram("tok", [1], store=Store(str(tmp_path)))
    tg.chat_id = 1
    tg.screen = {}          # message id -> what he sees in it now
    n = [100]

    async def post(method, json=None, **kw):
        if method == "editMessageText":
            assert json["message_id"] in tg.screen, json["message_id"]
            assert len(json["text"]) <= 4096, len(json["text"])
            tg.screen[json["message_id"]] = json["text"]
            return {"ok": True}
        if method == "sendMessage":
            n[0] += 1
            tg.screen[n[0]] = json["text"]
            return {"message_id": n[0]}
        return {"ok": True}

    tg._post = post
    tg._threaded = lambda payload: payload
    return tg


def _paragraphs(tag, n):
    return "\n\n".join(f"{tag} paragraph {i} " + "word " * 60
                       for i in range(n))


def test_a_follow_up_after_a_two_piece_reply_keeps_both_pieces(tmp_path):
    tg = _tg(tmp_path)
    first, second = _paragraphs("alpha", 11), _paragraphs("omega", 4)
    reply = first + "\n\n" + second
    tg.begin_turn()
    asyncio.run(tg.send(reply, reply_to=7))
    ids = sorted(tg.screen)
    assert len(ids) == 2, "the reply must have gone as two messages"
    before = dict(tg.screen)
    asyncio.run(tg.send(FOLLOW_UP, reply_to=7))
    assert sorted(tg.screen) == ids, "a merge sends no new message"
    # the first message is untouched, and the second still holds its own
    # words, with the follow-up at its end
    assert tg.screen[ids[0]] == before[ids[0]]
    assert "omega paragraph 3" in tg.screen[ids[1]], tg.screen[ids[1]][:200]
    assert "alpha paragraph 0" not in tg.screen[ids[1]], \
        "the second message was rewritten with the first one's words"
    assert tg.screen[ids[1]].rstrip().endswith(FOLLOW_UP)


def test_a_follow_up_that_does_not_fit_is_sent_whole_not_cut(tmp_path):
    tg = _tg(tmp_path)
    reply = "x" * 3990
    tg.begin_turn()
    asyncio.run(tg.send(reply, reply_to=7))
    asyncio.run(tg.send(FOLLOW_UP, reply_to=7))
    # every word of the follow-up is on screen somewhere, whole
    assert any(t.rstrip().endswith(FOLLOW_UP) for t in tg.screen.values()), \
        [t[-60:] for t in tg.screen.values()]
