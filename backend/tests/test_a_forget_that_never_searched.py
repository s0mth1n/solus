"""A forget that never searched is not a forget that found nothing.

Measured on `72e472dc` (issue #239). Two calls, one sentence:

    forget({"what": ...})          -> "There was nothing in memory on that to delete."
    forget with the store raising  -> the same line, and the row survived

`agent.py`'s claim guard keys both lines on `claim["ok"]`, and the forget
claim recorded ok for a call that could not be used: `_forget_from_text`
returned early on a missing topic and swallowed a store error without
recording either, so `ok` stayed at its initial True. The pin side of the
same guard answers the same two failures honestly, which is the shape this
test holds the forget side to.

Nothing here needs a model or a database: the prestep is the local half and
the guard is a pure function of the claim it recorded.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import agent as agent_mod
from solus import tools as tools_mod

HONEST = "That did not delete on my side - it is still in memory."
NOTHING = "There was nothing in memory on that to delete."


class _BoomStore:
    """The store the malformed-database run had: every read raises."""

    def forget_now(self, topic, **kw):
        raise RuntimeError("database disk image is malformed")

    def pin_subject(self, topic, **kw):
        raise RuntimeError("database disk image is malformed")


class _EmptyStore:
    """A store that answered: it read, and nothing matched."""

    def forget_now(self, topic, **kw):
        return {"ok": True, "removed": {}, "remaining": {}}

    def pin_subject(self, topic, **kw):
        return {"ok": True, "count": 0, "pinned": []}


class _Fake:
    """Only what the prestep and the guard touch."""

    def __init__(self, store):
        self.store = store
        self.traced = []
        self._last_forget = None
        self._last_pin = None
        self._forget_line = None
        self._keep_line = None
        self._claim_by_msg = {}
        self._mem_before = None
        # the prestep calls these on the instance; bind the real ones so the
        # test exercises the code under test and not a stub of it
        self._forget_from_text = agent_mod.Solus._forget_from_text.__get__(
            self, _Fake)
        self._pin_from_text = agent_mod.Solus._pin_from_text.__get__(
            self, _Fake)

    def trace(self, event, **kw):
        self.traced.append((event, kw))

    def _action_claim_guard(self, text, reply_to):
        return text


def _claim(store, text, reply_to=7):
    """The claim the turn records, through the real prestep."""
    f = _Fake(store)
    claim = asyncio.run(agent_mod.Solus._memory_prestep(f, text, reply_to))
    f._claim_by_msg[reply_to] = claim
    return f, claim


def _line(f, reply_to=7):
    """What he is actually told, through the real guard."""
    return agent_mod.Solus._claim_guard(f, "", reply_to)


def test_a_store_that_raised_is_not_a_search_that_found_nothing():
    f, claim = _claim(_BoomStore(), "forget that my bike service is due on 3 Jan")
    assert claim["kind"] == "forget"
    assert claim["ok"] is False, claim
    assert _line(f) == HONEST


def test_a_forget_with_no_words_does_not_raise_and_does_not_search():
    # the model sent {"what": ...}: the tool refuses by name instead of
    # raising KeyError, which is what memory_pin already does
    out = tools_mod._forget({"what": "my bike service"}, None, None)
    assert out == "error: forget needs the words to match", out
    # and a forget message that names no topic records the same not-ok
    f, claim = _claim(_EmptyStore(), "forget")
    assert claim.get("kind") in (None, "forget")
    if claim.get("kind") == "forget":
        assert claim["ok"] is False, claim
        assert _line(f) == HONEST


def test_a_search_that_ran_and_matched_nothing_still_says_so():
    # the fix must not take this sentence away: here the store answered
    f, claim = _claim(_EmptyStore(), "forget that my bike service is due on 3 Jan")
    assert claim["ok"] is True and claim["gone"] == 0, claim
    assert _line(f) == NOTHING


def test_a_pin_that_could_not_run_records_the_same_shape():
    f, claim = _claim(_BoomStore(), "keep the flat deposit forever")
    assert claim["kind"] == "pin"
    assert claim["ok"] is False, claim
    assert _line(f) == "That did not pin on my side."
