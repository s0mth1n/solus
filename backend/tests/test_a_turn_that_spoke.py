"""A turn that produced words must put them in front of him (main 12-17).

Live, one turn: the reminder-claim guard rewrote a 505-character transcription
into its own 143-character line. That line opened "That reminder change did not
go through - your reminders are unchanged", which is the shape the channel
merges onto the message before it, so send() EDITED an older message and
returned its id. No new message was sent, no "[telegram] send chars=" line was
printed, no messages row was written, and the phone showed nothing after the
previous message: the answer sat in a message he had already read.

Two locks, and neither alone closes it. The merge rule refuses anything that is
not a short fragment sent in the same turn, so a complete reply can no longer be
folded into an older message. And if the channel ever reports a merge with no
real send in the turn, the words go out as their own message and the trace says
so.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from solus import telegram as tgmod  # noqa: E402
from solus.agent import Solus  # noqa: E402
from solus.telegram import Telegram  # noqa: E402


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    """_post_quiet sleeps between attempts; the tests are about the outcome."""
    async def _sleep(_s):
        return None
    monkeypatch.setattr(tgmod.asyncio, "sleep", _sleep)

# the box's line, verbatim in shape: it points back and it is an answer
HIS_LINE = ("I did not change your reminders: nothing was written, so "
            "nothing changed. The reminder you asked about is still set for "
            "tomorrow at 8:15 PM, and nothing else was touched.")


def _tg():
    tg = Telegram("tok", [1])
    tg.chat_id = 1
    tg.sent, tg.edited = [], []
    tg.edit_fails = None        # set to an error string to make the edit fail
    n = [100]

    async def post(method, json=None, **kw):
        if method == "sendMessage":
            n[0] += 1
            tg.sent.append((json or {}).get("text", ""))
            return {"message_id": n[0]}
        if method == "editMessageText":
            if tg.edit_fails:
                raise RuntimeError(tg.edit_fails)
            tg.edited.append((json.get("message_id"), json.get("text", "")))
            return {"ok": True}
        return {}

    async def edit(mid, text, verbatim=False):
        # THE FAKE ANSWERS WITH WHAT THE PRODUCT COMPUTES, NOT WHAT WE WISH IT
        # DID (main 12-17). It returned True unconditionally, so it went on
        # saying a merge had landed while the real edit_message swallowed its
        # failure and said nothing: the whole suite was green over a lost line.
        # It drives the stubbed transport now, so it can fail the way the real
        # one does.
        res = await post("editMessageText",
                         json={"message_id": mid, "text": text})
        return res is not None

    tg._post_quiet = post
    tg._threaded = lambda payload: payload
    tg.edit_message = edit
    return tg


def test_a_long_answer_that_points_back_is_sent_not_merged():
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for.", reply_to=1))
    assert len(tg.sent) == 1
    asyncio.run(tg.send(HIS_LINE, reply_to=1))
    assert len(tg.sent) == 2, (
        "a complete answer must reach him as its own message: " + repr(tg.sent))
    assert tg.edited == [], tg.edited
    assert tg.sent_this_turn == 2


def test_a_short_follow_up_in_the_same_turn_still_merges():
    """The merge still does its own job: a one-line follow-up does not arrive
    as its own bubble."""
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for.", reply_to=1))
    asyncio.run(tg.send("That is the one I meant.", reply_to=1))
    assert len(tg.sent) == 1, tg.sent
    assert tg.edited and "That is the one I meant." in tg.edited[0][1]
    assert tg.merged_this_turn == 1


def test_a_follow_up_to_a_different_message_is_not_merged():
    """THE TURN IS THE MESSAGE, NOT A COUNTER (gate 12-17). Two questions he
    sent are two turns, whatever a counter says: the second answer must not
    edit the first message he is still reading."""
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("It is 02:49.", reply_to=1))
    asyncio.run(tg.send("That is 02:50 now.", reply_to=2))
    assert len(tg.sent) == 2, tg.sent
    assert tg.edited == []


def test_two_clock_questions_are_two_messages_with_no_turn_started():
    """The gate's case, driven on the real class: nothing calls begin_turn, he
    asks the time twice, and the second answer must arrive as its own message
    rather than silently rewriting the first."""
    tg = _tg()
    asyncio.run(tg.send("It is 02:49.", reply_to=1))
    asyncio.run(tg.send("That is the same time I gave you.", reply_to=2))
    assert len(tg.sent) == 2, tg.sent
    assert tg.edited == []


def test_the_turn_resends_words_the_merge_stranded():
    """The second lock: a channel that reports a merge and no real send in the
    turn has left the words in an older message, so they are sent again."""
    a = object.__new__(Solus)
    traces = []
    a.trace = lambda *x, **k: traces.append((x, k))
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)
        return 1

    a._say = say

    class TG:
        sent_this_turn = 0
        merged_this_turn = 1
    a.tg = TG()
    asyncio.run(a._ensure_the_turn_spoke("an answer", 7))
    assert said == ["an answer"], said
    assert any(t[0] and t[0][0] == "turn_text_never_sent" for t in traces), traces


def test_a_turn_that_really_sent_says_nothing_twice():
    a = object.__new__(Solus)
    a.trace = lambda *x, **k: None
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)

    a._say = say

    class TG:
        sent_this_turn = 1
        merged_this_turn = 1     # a merge AND a real send: he has the words
    a.tg = TG()
    asyncio.run(a._ensure_the_turn_spoke("an answer", 7))
    assert said == [], "a turn that also really sent must not send twice"


def test_a_channel_that_does_not_count_is_left_alone():
    """The app socket and WhatsApp do not count sends, so neither lock fires
    there and nothing is ever sent twice."""
    a = object.__new__(Solus)
    a.trace = lambda *x, **k: None
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)

    a._say = say

    class TG:
        pass
    a.tg = TG()
    asyncio.run(a._ensure_the_turn_spoke("an answer", 7))
    assert said == []


def test_two_chats_with_the_same_message_id_never_merge():
    """A follow-up meant for one audience must not edit the message another
    audience is reading. Keyed on the message id alone, the second chat got
    SILENCE while the first chat's message was rewritten with text meant for
    someone else (gate 12-17)."""
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the summary for this group.", reply_to=7,
                        chat_id=111))
    asyncio.run(tg.send("That is the whole list.", reply_to=7, chat_id=222))
    assert len(tg.sent) == 2, tg.sent
    assert tg.edited == [], (
        "a merge crossed chats and left one audience with nothing: "
        + repr(tg.edited))


def test_two_chats_still_do_not_merge_after_a_real_merge():
    """And once a merge has happened in one chat, the other chat is untouched."""
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the summary for this group.", reply_to=7,
                        chat_id=111))
    asyncio.run(tg.send("That is the whole list.", reply_to=7, chat_id=111))
    assert len(tg.sent) == 1 and tg.merged_this_turn == 1
    asyncio.run(tg.send("That is the whole list.", reply_to=7, chat_id=222))
    assert len(tg.sent) == 2, tg.sent


def test_a_merge_whose_edit_fails_sends_the_fragment_instead():
    """The fake can fail now, and this is what the product does when it does:
    the follow-up reaches him as its own message rather than sitting in a
    message that was never changed."""
    tg = _tg()
    tg.edit_fails = "connection refused"
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for.", reply_to=1))
    asyncio.run(tg.send("That is the one I meant.", reply_to=1))
    assert tg.edited == [], tg.edited
    assert tg.sent[-1] == "That is the one I meant.", tg.sent
    assert tg.merged_this_turn == 0, tg.merged_this_turn
