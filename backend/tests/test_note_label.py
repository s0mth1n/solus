import pytest
"""A note called "a" and a note called "b" are two notes.

"note a is filed" then "note b is filed" is one live row on main, and the
surviving row reads "b is filed". Two separate mechanisms took the fact
apart, and both of them treated a word that can be the subject as filler:

1. _IMPERATIVE_CUE_S strips a leading cue word from the text he reads back,
   so "note a is filed" is stored as "a is filed" - the subject of the
   sentence is gone before any comparator sees it.
2. the key then drops the "a" as an article, leaving "filed", which is a
   substring of the second note's "b filed". The write-side dedupe reads a
   shorter key inside a longer one as the same fact worded with more
   detail, so his second note retired the first.

An article is only an article when a noun follows it. In "note a is filed"
nothing follows the "a" but a copula: it is the label of the note. And a
single letter right after a cue word is a label, not the start of a fact.
Where the shape does not say, both rules leave the word alone: a duplicate
row he can read is worth more than a fact he cannot get back.
"""

import time

from stick.store import Store, _fact_key

NOW = 1_800_000_000.0
DAY = 86400.0


pytestmark = pytest.mark.greencheck_targets('stick/store.py')

def _add(st, text, days):
    rid = st.remember("fact", text, source="chat", trust="owner")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, rid))
    st.db.commit()
    return rid


def test_two_notes_with_letter_labels_stay_two_facts(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "note a is filed", 3)
    _add(st, "note b is filed", 2)
    rows = st.db.execute(
        "SELECT id, text, superseded_by FROM memory ORDER BY id").fetchall()
    live = [r for r in rows if r["superseded_by"] is None]
    assert len(live) == 2, [(r["text"], r["superseded_by"]) for r in rows]
    # neither row loses the word that names it
    assert all("note" in r["text"] for r in live), [r["text"] for r in live]

    got = st.recall("note filed", now=NOW)
    assert len(got) == 2, got
    assert not any("replaced" in g for g in got), got


def test_the_key_keeps_a_label_that_nothing_noun_shaped_follows():
    # the "a" labels the note: nothing noun-shaped follows it, so it is not
    # an article and the two notes cannot key the same
    assert "a" in _fact_key("note a is filed").split(), _fact_key(
        "note a is filed")
    assert _fact_key("note a is filed") != _fact_key("note b is filed")


def test_a_real_cue_word_is_still_stripped(tmp_path):
    """The fix must not turn the cue stripping off: "note" in front of a
    sentence is his request to remember, not part of the fact."""
    st = Store(str(tmp_path))
    _add(st, "note the plumber comes monday", 2)
    _add(st, "remember the electrician comes tuesday", 1)
    texts = [r["text"] for r in st.db.execute(
        "SELECT text FROM memory ORDER BY id").fetchall()]
    assert texts[0].startswith("the plumber comes monday"), texts
    assert texts[1].startswith("the electrician comes tuesday"), texts
