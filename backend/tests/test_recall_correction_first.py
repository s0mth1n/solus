"""A CONTRADICTED FACT NEVER COMES BACK AHEAD OF THE CORRECTION (live 12-16).

He states a fact, then changes it. What he must never see is the old value
served first with the new one under it and nothing saying which is current:
the answer would hand the model something he has since corrected, and he has
no way to tell.

Measured on the real path - written through remember(), asked through
recall() - the plain case was right and every correction that carried the
words of a correction was wrong:

  "the gate code is 4417" then "actually the gate code is 4418"
    -> ['the gate code is 4417 ...', 'actually the gate code is 4418 ...']

The discourse cue ("actually", "no", "sorry", "correction:", "now", "make
that") is a word about the correction, not about the fact, so the two rows
did not look like one subject with two values; neither was paired, nothing
was dropped, and the older row won the ranking on the shorter text. The cue
words are already listed in _CUE_WORDS for exactly this reason; the conflict
pass simply was not using them.
"""
import tempfile

import pytest

from stick.store import Store


def _store():
    return Store(tempfile.mkdtemp())


def _pair():
    st = _store()
    st.remember("fact", "the gate code is 4417", source="chat",
                trust="owner")
    return st


CORRECTIONS = [
    "actually the gate code is 4418",
    "sorry, the gate code is 4418",
    "no, the gate code is 4418",
    "correction: the gate code is 4418",
    "the gate code is 4418 now",
    "i meant the gate code is 4418",
    "make that the gate code is 4418",
    "scratch that, the gate code is 4418",
    "wait, the gate code is 4418",
]


@pytest.mark.parametrize("correction", CORRECTIONS)
def test_a_correction_that_says_it_is_a_correction_still_replaces(correction):
    st = _pair()
    st.remember("fact", correction, source="chat", trust="owner")
    served = st.recall("gate code", now=1e9)
    assert len(served) == 1, served
    assert "4418" in served[0], served
    assert "4417" not in served[0], served
    assert "this replaced the other value" in served[0], served


def test_the_answer_never_leads_with_the_value_he_corrected():
    st = _pair()
    st.remember("fact", "actually the gate code is 4418", source="chat",
                trust="owner")
    said = " ".join(st.recall_answer("gate code", now=1e9))
    assert "4418" in said, said
    assert "4417" not in said, said


def test_a_cue_word_does_not_merge_two_numbered_things():
    """Dropping the cue words is only safe where the last word sits in a
    value slot. Two milestones told apart by their number stay two facts."""
    st = _store()
    st.remember("fact", "milestone 3 ships the parser", source="chat",
                trust="owner")
    st.remember("fact", "actually milestone 4 ships the api", source="chat",
                trust="owner")
    served = st.recall("milestone", now=1e9)
    assert len(served) == 2, served
