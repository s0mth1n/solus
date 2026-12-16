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


# ---- the two bounds that keep this from being a second recall -----------
#
# Counted, not asserted in prose: the loop that puts a superseded row back in
# front of the conflict pass runs a search of its own, and both limits on it -
# two rows, and only a row whose last word sits in a value slot - were
# invisible to every other test in this file. Removing either left all of
# them green.

def _sibling_searches(st, monkeypatch):
    """The searches _superseding_siblings runs itself (its own query asks for
    twelve candidates), as distinct from the one the question runs."""
    calls = []
    real = st.db.execute

    def spy(sql, *args):
        flat = " ".join(str(sql).split())
        if "vault_fts MATCH" in flat and "LIMIT 12" in flat:
            calls.append(flat[:60])
        return real(sql, *args)

    monkeypatch.setattr(st.db, "execute", spy)
    return calls


def test_only_the_top_two_rows_are_searched_for_a_sibling(monkeypatch):
    """Twelve values for one subject, one question: two sibling searches, one
    for each row the bound allows. Without the bound the loop searches once
    per retrieved row."""
    st = _store()
    for i in range(12):
        st.remember("fact", "the gate code is %d" % (1000 + i),
                    source="chat", trust="owner")
    calls = _sibling_searches(st, monkeypatch)
    st.recall("gate code", now=1e9)
    assert len(calls) == 2, calls


def test_a_row_with_no_value_slot_costs_no_extra_search(monkeypatch):
    """A subject whose last word names which one rather than what value is
    skipped before any search is run: no sibling search at all. This is a
    cost bound, not the guard that keeps milestone 3 and milestone 4 apart -
    that one is the conflict pass, which refuses to pair them even when they
    are handed to it."""
    st = _store()
    st.remember("fact", "milestone 3 ships the parser", source="chat",
                trust="owner")
    st.remember("fact", "milestone 4 ships the api", source="chat",
                trust="owner")
    calls = _sibling_searches(st, monkeypatch)
    st.recall("milestone 3", now=1e9)
    assert calls == [], calls
