"""Recall finds the fact when he types the word differently from how he told it.

COMPARISON row 18 (12-19). Porter folds "expires" into "expire" and nothing
else: an irregular past tense ("lend" / "lent"), a word he split ("wi fi" /
"wifi", "e mail" / "email") and a misspelling ("dentst") all searched for a
token no fact holds, and recall came back SILENT with the answer in the store.
Measured on evals/recall_hard_queries.json before this: 13/21 at hit@1, six of
the misses silent. Each test below is one of those shapes, red on main.

The other half is what the respelling must not do: touch a word a fact already
holds, guess at a short stem with many neighbours, or count his own typo in a
message as a word "in memory".
"""
import json
import os
import sys

from stick.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _add(st, text, days=1, trust="owner"):
    rid = st.remember("fact", text, source="chat", trust=trust,
                      ts=NOW - days * DAY)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, rid))
    st.db.commit()
    return rid


def test_a_misspelt_subject_still_finds_the_fact(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "Dr Suresh is my dentist at Deenanath hospital", 10)
    _add(st, "the convocation is on 14 February in the main auditorium", 6)
    got = st.recall("who is my dentst", now=NOW)
    assert got and got[0].startswith("Dr Suresh is my dentist"), got
    got = st.recall("when is my convacation", now=NOW)
    assert got and got[0].startswith("the convocation is on"), got


def test_a_typo_he_also_typed_in_a_message_is_still_a_typo(tmp_path):
    """The porter index holds his messages too, and his messages carry his
    typos. A word counts as known only when a MEMORY row holds it, so the
    misspelling sitting in the message log does not stop the correction."""
    st = Store(str(tmp_path))
    _add(st, "Dr Suresh is my dentist at Deenanath hospital", 10)
    st.add_message("chat", "user", "who is my dentst again")
    st.db.commit()
    got = st.recall("who is my dentst", now=NOW)
    assert got and got[0].startswith("Dr Suresh is my dentist"), got


def test_the_plural_finds_the_adjective_porter_keeps_apart(tmp_path):
    """allergies -> allergi, allergic -> allerg: one edit, never equal."""
    st = Store(str(tmp_path))
    _add(st, "I am allergic to peanuts", 200)
    got = st.recall("what are my allergies", now=NOW)
    assert got and got[0].startswith("I am allergic to peanuts"), got


def test_an_irregular_past_tense_meets_its_present(tmp_path):
    """The answer is 160 days old and a fresh fact shares the person: with
    "lend" searched as typed only the fresh one matched a word, so the loan
    came second. With "lent" searched too it answers first."""
    st = Store(str(tmp_path))
    _add(st, "my roommate lent me 500 rupees for the Goa trip", 160)
    _add(st, "my roommate is in my DBMS lab group", 2)
    got = st.recall("how much did my roommate lend me", now=NOW)
    assert got and got[0].startswith("my roommate lent me 500"), got


def test_a_split_word_meets_the_word_the_fact_holds(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the hostel wifi network is called AIT-Boys-5G", 30)
    _add(st, "my college email id is 22cs104 at the institute domain", 40)
    _add(st, "my leetcode username is ironsprout", 25)
    got = st.recall("send me the wi fi details", now=NOW)
    assert got and got[0].startswith("the hostel wifi network"), got
    # the "e" is one letter and the tokenizer drops it: the join reads the
    # raw text, not the searched words
    got = st.recall("what is my e mail", now=NOW)
    assert got and got[0].startswith("my college email id"), got
    got = st.recall("which user name did i pick", now=NOW)
    assert got and got[0].startswith("my leetcode username"), got


def test_a_word_a_fact_holds_is_searched_as_typed_and_nothing_more(tmp_path):
    """Additive and conditional: a question that already matches as typed
    asks exactly what it asked before, so no ranking that was right moves."""
    st = Store(str(tmp_path))
    _add(st, "Dr Suresh is my dentist at Deenanath hospital", 10)
    _add(st, "the dentists association meets on sunday", 3)
    ex: dict = {}
    st.recall("who is my dentist", now=NOW, explain=ex)
    assert "respelled" not in ex, ex
    assert ex["words"] == ["dentist"], ex["words"]


def test_a_short_stem_is_not_guessed_at(tmp_path):
    """"blod" is one edit from bold, blog and blot: four letters is too few
    to know which he meant, so a question about something never recorded
    stays empty instead of inventing a match. Lowering the floor to four
    reddens this test, which is what it is for."""
    st = Store(str(tmp_path))
    _add(st, "the poster headline is in bold capitals", 5)
    assert st.recall("whats my blod type", now=NOW) == []
    st.RESPELL_MIN_STEM = 4
    assert st.recall("whats my blod type", now=NOW) != []


def test_a_different_word_is_not_respelled_into_a_stored_one(tmp_path):
    """"dental" is three edits from "dentist": a question about a dental camp
    is not a question about the dentist."""
    st = Store(str(tmp_path))
    _add(st, "Dr Suresh is my dentist at Deenanath hospital", 10)
    assert st.recall("when is the dental camp", now=NOW) == []


def test_the_switch_off_searches_only_what_he_typed(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "Dr Suresh is my dentist at Deenanath hospital", 10)
    st.RECALL_RESPELL = False
    assert st.recall("who is my dentst", now=NOW) == []


def test_the_respelling_is_named_in_the_explanation(tmp_path):
    """recall_why and the eval read what was searched in place of what he
    typed; a silent substitution would read as a match on his own word."""
    st = Store(str(tmp_path))
    _add(st, "Dr Suresh is my dentist at Deenanath hospital", 10)
    ex: dict = {}
    st.recall("who is my dentst", now=NOW, explain=ex)
    assert ex.get("respelled") == {"dentst": ["dentist"]}, ex


def test_hinglish_filler_is_not_searched(tmp_path):
    """"mess kab band hota hai" asks about the mess. "kab" and "hai" matched
    every Hinglish fact he has told, so the canteen debt came back beside the
    answer to a question about closing time."""
    st = Store(str(tmp_path))
    _add(st, "the mess closes at 9:30 pm on weekdays", 9)
    _add(st, "canteen wale bhaiya ka paisa dena hai, kab tak pata nahi", 1)
    got = st.recall("mess kab band hota hai", now=NOW)
    assert got and got[0].startswith("the mess closes"), got
    assert not any("canteen" in g for g in got), got


def test_the_edit_distance_counts_a_transposition_as_one_slip():
    from stick.store import _edits
    assert _edits("recieve", "receive", 1) == 1
    assert _edits("dentst", "dentist", 1) == 1
    assert _edits("dental", "dentist", 1) == 2      # gave up past the bound
    assert _edits("allergi", "allerg", 1) == 1
    assert _edits("abc", "abc", 1) == 0


def test_the_hard_recall_set_is_well_formed():
    """The second eval set (evals/recall_hard_queries.json) is the ruler for
    this change: every question points at a fact that is there, every fact is
    an answer or marked as context, and the shapes the respelling exists for
    are all still in it."""
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from evals import recall as ev
    spec = ev.load_set(os.path.join(_ROOT, "evals",
                                    "recall_hard_queries.json"))
    facts = {f["id"] for f in spec["facts"]}
    assert [c["id"] for c in spec["cases"]
            if not ev._expected(c) <= facts] == []
    used = {e for c in spec["cases"] for e in ev._expected(c)}
    context = {f["id"] for f in spec["facts"] if f.get("context")}
    assert facts <= used | context, facts - used - context
    shapes = {c["shape"] for c in spec["cases"] + spec["controls"]}
    assert {"typo", "split word", "irregular verb", "hinglish", "old answer",
            "correction", "stem gap", "control"} <= shapes, shapes
    assert len(spec["cases"]) >= 21 and len(spec["controls"]) >= 5
    json.dumps(spec)
