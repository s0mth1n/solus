"""The lexical bridge must not turn a question into a match for everything.

THE DEFECT (main 12-18): _QUERY_BRIDGE["eat"] listed "ate" as a word a fact
might be told in, and vault_fts is built with tokenize='porter', where "ate"
and "at" are the same token. So "where did i eat" bridged to
'"dinner" OR "lunch" OR ... OR "ate" OR ...', which matched every fact stating
a time or a place - "my dentist is Dr Suresh at Deenanath" came back for it.
Measured: of the 73 bridge words across the 24 entries, "ate" was the only one
that matched a fact whose only words were prepositions and articles.

FOUR TESTS, because the fix is one word but the defect is a shape, and it has
a second door:
- nothing in the bridge may match a fact that says nothing but a preposition,
  which is the user-visible form;
- and no bridge word may porter-stem onto a preposition or article it is not,
  which is the rule to look for when the next word is added;
- a QUESTION that says "ate" must not match every fact saying "at" either -
  the query words go through the same tokenizer, so the same rule applies to
  them and "ate" is dropped from the words searched while still bridging;
- and dropping it must not lose the bridge, or the fix would answer nothing.
"""
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from solus.store import Store, _QUERY_BRIDGE  # noqa: E402
from test_core import make_cfg  # noqa: E402

BRIDGE_WORDS = sorted({w for words in _QUERY_BRIDGE.values() for w in words})

# the words that make a sentence say nothing in particular: a fact whose only
# content is one of these is not an answer to anything
PREPOSITIONS = ("the a an at on in of to is it and or for with by as be that "
                "this from into over under after before my i was were").split()

# A FACT THAT SAYS ONLY WHERE AND WHEN: every word in it is a preposition, an
# article or a number, so no bridge word has a reason to match it.
ONLY_AT = "the exam is at 10am on the 12th in the hall"


@pytest.fixture()
def store(tmp_path):
    st = Store(make_cfg(tmp_path, []).data_dir)
    yield st
    st.close()


def _matches(store, word: str) -> list:
    rows = store.db.execute(
        "SELECT m.id, m.text FROM vault_fts f JOIN memory m ON "
        "m.id=CAST(f.ref AS INTEGER) WHERE vault_fts MATCH ? AND "
        "f.source='memory'", ('"%s"' % word.replace('"', ""),)).fetchall()
    return [str(r["text"]) for r in rows]


def test_no_bridge_word_matches_a_fact_that_only_says_where_and_when(store):
    store.remember("fact", ONLY_AT, source="chat", trust="owner")
    store.db.commit()
    offenders = {w: _matches(store, w) for w in BRIDGE_WORDS}
    offenders = {w: hits for w, hits in offenders.items() if hits}
    assert offenders == {}, (
        f"{len(BRIDGE_WORDS)} bridge words checked against a fact whose only "
        f"words are prepositions and numbers; these matched it: {offenders}")


def _stem(word: str) -> set:
    """What porter turns this word into, read out of a table holding only it.
    One table per word on purpose: fts5vocab's doc column does not line up
    with the rowid when several words go into one table, and a mapping that
    silently points at the wrong word makes this test pass for the wrong
    reason - which is how the first version of it missed "ate"."""
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE t USING fts5(w, tokenize='porter')")
        db.execute("INSERT INTO t(w) VALUES (?)", (word,))
        db.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'row')")
        return {r[0] for r in db.execute("SELECT term FROM v")}
    finally:
        db.close()


def test_no_bridge_word_stems_onto_a_preposition_it_is_not():
    """The rule behind the defect: porter folds "ate" onto "at", so a bridge
    word that is a stem away from a preposition or article is a match for
    every fact that uses that preposition. Checked by stemming every bridge
    word with the same tokenizer the index uses and comparing it with the
    stems of the prepositions themselves."""
    stems = {w: _stem(w) for w in BRIDGE_WORDS + PREPOSITIONS}
    owner = {}
    for w in PREPOSITIONS:
        for stem in stems[w]:
            owner.setdefault(stem, w)
    offenders = []
    for w in BRIDGE_WORDS:
        for stem in stems[w]:
            if stem in owner and stem != w and owner[stem] != w:
                offenders.append((w, stem, owner[stem]))
    assert offenders == [], (
        f"{len(BRIDGE_WORDS)} bridge words stemmed with porter and compared "
        f"with {len(PREPOSITIONS)} prepositions and articles; these fold onto "
        f"one they are not: {offenders}")


def _three_facts(store):
    now = time.time()
    for text in ("dinner at Malaka Spice on Tuesday",
                 "my dentist is Dr Suresh at Deenanath",
                 "the exam is at 10am on the 12th"):
        store.remember("fact", text, source="chat", trust="owner",
                       ts=now - 60)
    store.db.commit()
    return now


def test_a_question_that_says_ate_does_not_match_every_at(store):
    """THE SAME DEFECT THROUGH ANOTHER DOOR (gate 12-18). Removing "ate" as a
    bridge target does not stop a question that SAYS it: the query words go
    through the same porter tokenizer, so "where did i ate" - a plausible typo
    of "eat" - matched every fact saying "at", dentist included. The rule is
    the one the stem test above states, applied to the question's own words."""
    now = _three_facts(store)
    explain: dict = {}
    lines = [str(x) for x in store.recall("where did i ate", now=now,
                                          explain=explain)]
    # the behaviour first: the answer comes back, the "at" facts do not
    assert any("dinner" in line.lower() for line in lines), lines
    assert not [line for line in lines if "dentist" in line.lower()], lines
    assert not [line for line in lines if "exam" in line.lower()], lines
    # and the mechanism, so a future change that gets here another way is seen
    assert "ate" in explain.get("dropped", []), explain
    assert "ate" not in explain.get("words", []), explain


def test_dropping_the_word_still_lets_the_bridge_find_the_fact(store):
    """The drop is from the search, not from the question: "ate" is the one
    place the word is worth something, because the bridge maps it to dinner,
    lunch and the rest. A fix that threw the word away entirely would answer
    nothing at all."""
    now = time.time()
    store.remember("fact", "dinner at Malaka Spice on Tuesday", source="chat",
                   trust="owner", ts=now - 60)
    store.db.commit()
    lines = [str(x) for x in store.recall("where did i ate", now=now)]
    assert any("dinner" in line.lower() for line in lines), lines


def test_where_did_i_eat_finds_dinner_and_not_the_dentist(store):
    """The user-visible form: the answer comes back, the fact that only says
    "at" does not."""
    now = time.time()
    for text in ("dinner at Malaka Spice on Tuesday",
                 "my dentist is Dr Suresh at Deenanath",
                 "the exam is at 10am on the 12th"):
        store.remember("fact", text, source="chat", trust="owner", ts=now - 60)
    store.db.commit()
    lines = [str(x) for x in store.recall("where did i eat", now=now)]
    assert any("dinner" in line.lower() for line in lines), lines
    assert not [line for line in lines if "dentist" in line.lower()], lines
    assert not [line for line in lines if "exam" in line.lower()], lines


def test_the_stemmer_works_from_more_than_one_thread():
    """A sqlite connection belongs to the thread that made it (12-19).

    THE STEM TABLE WAS ONE CONNECTION FOR THE WHOLE PROCESS, created by
    whichever thread asked first. The second thread to reach recall therefore
    raised "SQLite objects created in a thread can only be used in that same
    thread", and the turn that hit it answered "Something broke on my side."
    Measured on two tests in one process: an app-only run started in a
    background thread after a turn in the main thread failed every turn at
    _porter_stem -> _STEM_DB.execute("DELETE FROM stems").

    The table holds one word for the length of one call, so nothing in it is
    worth sharing; the stems worth sharing are in _STEM_CACHE. A fresh word per
    thread is used on purpose - a cached one would never touch the table and
    the test would pass on the broken code.
    """
    import threading
    from solus.store import _porter_stem

    main_stem = _porter_stem("sternutation")
    out = {}

    def other_thread():
        try:
            out["stem"] = _porter_stem("quizzicalness")
        except Exception as e:          # noqa: BLE001 - that is the finding
            out["error"] = e

    t = threading.Thread(target=other_thread)
    t.start()
    t.join(30)
    assert not t.is_alive(), "the second thread never finished"
    assert "error" not in out, out.get("error")
    assert out["stem"] == _porter_stem("quizzicalness")   # same answer both ways
    assert _porter_stem("sternutation") == main_stem      # and the first stands
