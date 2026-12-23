"""Recall must not return a line that shares no word with the question.

THE DEFECT (row 22's harness, main 12-18): with a people row for Ravi in the
store, recall("dentist") returned "Ravi is my landlord and he fixes the water
pump" beside the dentist fact. The model cannot tell padding from a match, so
it answers about the water pump - the same shape as any false claim, one layer
lower.

Where it comes from: _expand_people, the one-hop expansion for a question that
needs two facts about one person. It is meant for a person the QUESTION
reached, but it seeded its candidate names with every person in the store
(people_names()), so any known name pulled that person's facts into every
answer. A suggestion belongs in a labelled suggestion, never merged into the
matches.
"""
import re
import time

from stick.store import Store
from test_core import make_cfg


def _store(tmp_path):
    cfg = make_cfg(tmp_path, [])
    st = Store(cfg.data_dir)
    now = time.time()
    st.remember("fact", "Suresh is my dentist and he is in Kalyani Nagar",
                source="chat", trust="owner")
    st.remember("fact", "Ravi is my landlord and he fixes the water pump",
                source="chat", trust="owner")
    st.remember("fact", "my flight to Delhi is on the 18th at 6am",
                source="chat", trust="owner")
    # a people row for Ravi, which is what made the expansion reach him
    st.db.execute(
        "INSERT INTO people(name, relation, notes, created, updated) VALUES "
        "(?,?,?,?,?)", ("Ravi", "landlord", "fixes the water pump", now, now))
    st.db.commit()
    return st


def _words(text: str) -> set:
    return {w for w in re.findall(r"\w+", str(text).lower()) if len(w) > 2}


def test_a_question_about_the_dentist_does_not_return_the_landlord(tmp_path):
    st = _store(tmp_path)
    try:
        rows = st.recall("dentist")
        texts = [str(r) for r in rows]
        assert any("dentist" in t.lower() for t in texts), texts
        for t in texts:
            assert _words(t) & {"dentist"}, (t, texts)
    finally:
        st.close()


def test_the_expansion_still_reaches_the_person_the_question_names(tmp_path):
    """The feature it exists for must survive the fix: a question naming the
    person still gets their other facts."""
    st = _store(tmp_path)
    try:
        st.remember("fact", "Ravi is away until the 20th", source="chat",
                    trust="owner")
        rows = st.recall("what do I know about Ravi")
        texts = [str(r) for r in rows]
        assert any("water pump" in t for t in texts), texts
        assert any("away until" in t for t in texts), texts
    finally:
        st.close()


def test_a_named_person_mentioned_in_the_matched_fact_still_expands(tmp_path):
    """The other route: the question did not name the person, but the fact it
    matched did. "who is my dentist" reaches the Suresh fact; his other facts
    come with it."""
    st = _store(tmp_path)
    try:
        st.remember("fact", "Suresh moved to Baner last month", source="chat",
                    trust="owner")
        rows = st.recall("who is my dentist")
        texts = [str(r) for r in rows]
        assert any("Baner" in t for t in texts), texts
    finally:
        st.close()
