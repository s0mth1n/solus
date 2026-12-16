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

sys.path.insert(0, os.path.dirname(__file__))

from solus.agent import Solus  # noqa: E402
from solus.telegram import Telegram  # noqa: E402

# the box's line, verbatim in shape: it points back and it is an answer
HIS_LINE = ("That reminder change did not go through - your reminders are "
            "unchanged. The reminder you asked about is still set for "
            "tomorrow at 8:15 PM, and nothing else was touched.")


def _tg():
    tg = Telegram("tok", [1])
    tg.chat_id = 1
    tg.sent, tg.edited = [], []
    n = [100]

    async def post(method, json=None, **kw):
        if method == "sendMessage":
            n[0] += 1
            tg.sent.append((json or {}).get("text", ""))
            return {"message_id": n[0]}
        return {}

    async def edit(mid, text):
        tg.edited.append((mid, text))
        return True

    tg._post_quiet = post
    tg._threaded = lambda payload: payload
    tg.edit_message = edit
    return tg


def test_a_long_answer_that_points_back_is_sent_not_merged():
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for."))
    assert len(tg.sent) == 1
    asyncio.run(tg.send(HIS_LINE))
    assert len(tg.sent) == 2, (
        "a complete answer must reach him as its own message: " + repr(tg.sent))
    assert tg.edited == [], tg.edited
    assert tg.sent_this_turn == 2


def test_a_short_follow_up_in_the_same_turn_still_merges():
    """The merge still does its own job: a one-line follow-up does not arrive
    as its own bubble."""
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for."))
    asyncio.run(tg.send("That is the one I meant."))
    assert len(tg.sent) == 1, tg.sent
    assert tg.edited and "That is the one I meant." in tg.edited[0][1]
    assert tg.merged_this_turn == 1


def test_a_short_follow_up_in_a_later_turn_is_not_merged():
    """It belongs to a different turn, so the message it would join is not the
    one he is looking at."""
    tg = _tg()
    tg.begin_turn()
    asyncio.run(tg.send("Here is the log you asked for."))
    tg.begin_turn()
    asyncio.run(tg.send("That is the one I meant."))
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
        merged_this_turn = 0
    a.tg = TG()
    asyncio.run(a._ensure_the_turn_spoke("an answer", 7))
    assert said == []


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
