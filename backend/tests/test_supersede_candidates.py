"""The write-time supersede check only runs when there is something to compare.

COMPARISON row 16. The agent asks a light model whether a new fact replaces
any remembered one, and _rank_recall's neighbour supersede_candidates decides
which rows the model is shown. That pre-filter existed, but it put the first
six words over two letters into the FTS query as they came, filler included,
and FTS5 matches "the" in every row that contains "the". So on a two-row
store, three of four unrelated writes produced a candidate and the model was
asked whether a wifi password replaces a gate code.

Filler is now dropped with the same list recall uses, and the six slots go to
words that can name the fact. A write with nothing in common with what is
stored makes no candidate, and the agent's supersede check returns before it
calls the model (agent.py: "if not cands: return").

The risk this must not create is the other direction: the row that needs
replacing still has to be shown to the model, so the near-match and the
correction cases are here beside the empty ones.
"""

import tempfile

from solus.store import Store


def _store():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the gate code is 4417", source="chat", trust="owner")
    st.remember("fact", "my sister is called Meera", source="chat",
                trust="owner")
    st.remember("fact", "standup 6pm", source="chat", trust="owner")
    return st


def _texts(st, text):
    return [c["text"] for c in st.supersede_candidates(text)]


def test_a_write_with_nothing_in_common_makes_no_candidate():
    # each of these shares only filler with what is stored, and each of them
    # used to come back with the gate-code row as a candidate
    st = _store()
    for text in ("the wifi password is hunter2",
                 "the plumber is coming friday",
                 "the rent is 40000 per month"):
        assert _texts(st, text) == [], (text, _texts(st, text))


def test_a_real_near_match_still_makes_its_candidate():
    st = _store()
    assert _texts(st, "my sister's name is Meera") == [
        "my sister is called Meera"]


def test_the_row_a_correction_replaces_is_still_shown():
    # the model can only replace what it is shown: a correction's own target
    # has to survive the filter
    st = _store()
    assert _texts(st, "the standup has moved to 7pm") == ["standup 6pm"]


def test_filler_does_not_crowd_out_the_word_that_names_the_fact():
    # before the filter the first six slots were taken by filler and the
    # words that name the fact never reached the query
    st = _store()
    assert _texts(st, "what which where when why how the gate code is 4417") \
        == ["the gate code is 4417"]


def test_a_write_of_only_filler_makes_no_candidate():
    st = _store()
    assert _texts(st, "it is what it is") == []


def test_the_candidate_set_still_excludes_pinned_and_superseded_rows():
    st = _store()
    gate = st.db.execute(
        "SELECT id FROM memory WHERE text LIKE '%gate code%'").fetchone()[0]
    st.memory_pin(gate, True)
    assert _texts(st, "gate code 4417 changed") == []
