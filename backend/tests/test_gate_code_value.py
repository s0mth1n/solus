"""A QUESTION THAT NAMES THE OLD VALUE IS TOLD IT WAS REPLACED (live 12-16).

A gate code change keeps two live rows on purpose (test_number_subject pins
that trade: a duplicate row he can see, rather than a real fact retired
silently). The answer is what says which value is current - and it only said
so when the question named the subject ("gate code"), not when it named the
old value ("gate code 4417"). The guard that keeps "the meeting room is 4"
and "the meeting room is 5" two facts is the same guard that dropped the
sibling row from the numbered fetch, so the pair never reached the conflict
pass and a stale code came back with no hint that it had been replaced.

The fix is at the surface that reads, not the write that stores: when the
question names a value, the row that superseded it is put back in front of
the conflict pass, which then serves the newer value with the note it already
knows how to write.
"""

import tempfile

from solus.store import Store


def _store():
    return Store(tempfile.mkdtemp())


def _write(st, *facts):
    for f in facts:
        st.remember("fact", f, source="chat", trust="owner")


# ---- the defect: the question names the value he replaced ----------------

def test_a_question_that_names_the_old_code_is_told_it_was_replaced():
    st = _store()
    _write(st, "the gate code is 4417", "the gate code is 4418")
    served = st.recall("gate code 4417", now=1e9)
    assert len(served) == 1, served
    assert "4418" in served[0], served
    assert "this replaced the other value" in served[0], served


def test_the_answer_surface_says_it_too():
    st = _store()
    _write(st, "the gate code is 4417", "the gate code is 4418")
    said = " ".join(st.recall_answer("gate code 4417", now=1e9))
    assert "4418" in said, said
    assert "this replaced the other value" in said, said


# ---- what already held, so the fix cannot claim it ----------------------

def test_a_question_that_names_the_subject_already_says_which_is_now():
    st = _store()
    _write(st, "the gate code is 4417", "the gate code is 4418")
    served = st.recall("gate code", now=1e9)
    assert len(served) == 1, served
    assert "4418" in served[0], served
    assert "this replaced the other value" in served[0], served


# ---- the guard: a numbered set is not a replacement --------------------

def test_a_numbered_set_is_not_a_replacement():
    """milestone 3 and milestone 4 are two things, not two values of one
    thing: nothing sits between the noun and the number that would make it a
    value, so neither row is offered as the other's replacement."""
    st = _store()
    _write(st, "milestone 3 ships the parser", "milestone 4 ships the api")
    served = st.recall("milestone 3", now=1e9)
    assert len(served) == 1, served
    assert "parser" in served[0], served
    assert "this replaced the other value" not in served[0], served


# ---- the same rule for a value with no digit in it ----------------------

def test_a_question_that_names_a_replaced_word_value_is_told_so():
    """The rule is about values, not about numbers: a code he changed to a
    word is the same case. "alpha" appears in the row he replaced and in no
    other, so the search reaches the retired row and the pair never meets."""
    st = _store()
    _write(st, "the gate code is alpha", "the gate code is beta")
    served = st.recall("alpha", now=1e9)
    assert len(served) == 1, served
    assert "beta" in served[0], served
    assert "this replaced the other value" in served[0], served


def test_the_answer_surface_says_it_for_a_word_value_too():
    st = _store()
    _write(st, "the gate code is alpha", "the gate code is beta")
    said = " ".join(st.recall_answer("alpha", now=1e9))
    assert "beta" in said, said
    assert "this replaced the other value" in said, said
