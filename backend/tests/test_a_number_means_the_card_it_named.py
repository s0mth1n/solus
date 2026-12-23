"""A number is an answer to the question that gave it, not to the list now.

Measured on `e34f973f` (issue #277): two cards open, "yes" asks which one and
numbers them 1 and 2, "yes 1" sends Priya's message, and then "yes 2" - the
number the app itself gave for the card still waiting - answers "There are
only 1 card open." Nothing was sent, so the refusal was safe, but the number
he was handed had stopped meaning anything and nothing said what to say
instead.

The same rebuild hides the worse case: after card 1 is answered, "yes 1"
names whatever moved into first place, so the number he is holding approves a
card he never numbered. Both are the same fault - the numbering was
positional over the live list - so the question now records which card each
number named, and a number is resolved against that.
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import agent as agent_mod


class _KV:
    def __init__(self):
        self.d = {}

    def kv_set(self, k, v):
        self.d[k] = v

    def kv_get(self, k, default=None):
        return self.d.get(k, default)


class _Fake:
    """Only what the typed-answer path and the numbering touch."""

    def __init__(self, cards):
        self.pending_approvals = {}
        for i, name in enumerate(cards, 1):
            self.pending_approvals[f"card{i}"] = {"summary": name}
        self.store = _KV()
        self.said = []
        self.resolved = []
        self._remember_ask = agent_mod.Stick._remember_ask.__get__(
            self, _Fake)
        self._live_ask = agent_mod.Stick._live_ask.__get__(self, _Fake)
        self._card_by_number = agent_mod.Stick._card_by_number.__get__(
            self, _Fake)
        self._renumber_line = agent_mod.Stick._renumber_line.__get__(
            self, _Fake)
        self._refusal_line = agent_mod.Stick._refusal_line.__get__(
            self, _Fake)
        self._card_name = agent_mod.Stick._card_name.__get__(self, _Fake)

    # -- the seams the path calls
    def _approval_expired(self, p):
        return False

    def _pending_offer(self):
        return ""

    async def _say(self, text, reply_to=None, **kw):
        self.said.append(text)

    def _remember_ask(self, kind, n, cards=0, ids=None):   # replaced below
        raise AssertionError("unbound")

    async def _resolve_card(self, tid, granted, mid, via="tap"):
        self.resolved.append((tid, granted))
        self.pending_approvals[tid]["answered"] = True
        return True

    def trace(self, event, **kw):
        pass

    def _two_waiting_line(self, live, kind):
        return "two waiting"


def _answer(f, text):
    return asyncio.run(
        agent_mod.Stick._typed_approval(f, text, {"message_id": 7}))


def test_the_number_handed_out_still_names_its_own_card(tmp_path=None):
    f = _Fake(["I'll be 10 minutes late", "the meeting moved to 4"])
    # a bare yes with two cards open asks which, and numbers them
    assert _answer(f, "yes") is True
    assert f.said and f.said[0].startswith("Which one? 1) I'll be 10")
    assert not f.resolved
    # the number he was given for the first card approves the first card
    assert _answer(f, "yes 1") is True
    assert f.resolved == [("card1", True)]
    # and the number he was given for the SECOND card still names it, even
    # though the list it was drawn from has moved under him
    assert _answer(f, "yes 2") is True
    assert f.resolved == [("card1", True), ("card2", True)], f.resolved


def test_the_number_never_approves_a_card_it_did_not_name():
    """The dangerous half: after card 1 is answered, "yes 1" must not fall
    through to whatever is now in first place."""
    f = _Fake(["Priya", "Arun"])
    assert _answer(f, "yes") is True          # asks, numbers 1 and 2
    assert _answer(f, "yes 1") is True        # Priya approved
    assert f.resolved == [("card1", True)]
    said_before = len(f.said)
    assert _answer(f, "yes 1") is True        # the same number, again
    assert f.resolved == [("card1", True)], f.resolved   # nothing new
    assert len(f.said) == said_before + 1
    line = f.said[-1]
    assert line.startswith("Card 1 is already answered."), line
    assert "Still waiting: 1) Arun" in line, line


def test_an_expired_number_is_not_an_answer_to_the_newest_card():
    f = _Fake(["Priya", "Arun"])
    assert _answer(f, "yes") is True
    assert _answer(f, "yes 1") is True
    assert _answer(f, "yes 2") is True        # the number the app gave
    assert f.resolved == [("card1", True), ("card2", True)]


def test_the_refusal_speaks_english_for_one_card():
    f = _Fake(["Priya"])
    before = len(f.said)
    assert _answer(f, "yes 3") is True
    assert f.said[-1] == "There is only 1 card open.", f.said[-1]
    # ONE SENTENCE, NOT TWO (12-20): the merge left main's line after this
    # branch's, so the same number got two messages and this test could not
    # see it because it only looked at the last one.
    assert len(f.said) == before + 1, f.said[before:]


def test_a_number_that_names_nothing_gets_one_sentence_naming_what_waits():
    """The case this branch exists for, through the double: a numbering is
    standing and the number names nothing. One message, and it names the
    numbers that are waiting - so following it cannot loop."""
    f = _Fake(["Priya", "Arun"])
    assert _answer(f, "yes") is True          # asks, numbers 1 and 2
    before = len(f.said)
    assert _answer(f, "yes 7") is True
    assert len(f.said) == before + 1, f.said[before:]
    line = f.said[-1]
    assert line.startswith("That number is not waiting any more"), line
    assert "1) Priya" in line and "2) Arun" in line, line
    assert "Say 'yes 1' or 'yes 2'" in line, line
    assert not f.resolved
