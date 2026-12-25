"""A question that points at something without naming it (register C10).

"when is that thing again" carries no word that any fact contains, so recall
returned nothing and the answer had nothing to work from. A reference
question now falls back to the newest live facts - two of them - and only
when nothing matched.
"""

import time

from stick.store import Store

NOW = 1_800_000_000.0


def _add(st, text, days):
    i = st.remember("fact", text, source="chat", trust="owner")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?",
                  (NOW - days * 86400, i))
    st.db.commit()
    return i


def test_a_reference_with_no_content_words_reaches_the_last_thing(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", 1)
    got = st.recall("when is that thing again", now=NOW)
    assert got and "shoot is on 14 december" in got[0], got


def test_the_register_case_still_finds_it_by_its_noun(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", 1)
    assert "shoot" in st.recall("when is that thing about the shoot again?",
                                now=NOW)[0]


def test_at_most_two_and_newest_first(tmp_path):
    st = Store(str(tmp_path))
    for i, d in enumerate([9, 7, 5, 3, 1]):
        _add(st, f"note number {i} about the flat", d)
    got = st.recall("what was that thing again", now=NOW)
    assert len(got) == 2, got
    # the store keeps "number 4 about the flat": the writer drops the leading
    # "note", which is not part of the fact
    assert "number 4" in got[0] and "number 3" in got[1]
    # stick/recall-nothing: the answer surface offers the same two as a
    # question, newest first, instead of answering with them
    asked = st.recall_answer("what was that thing again", now=NOW)
    assert len(asked) == 1 and asked[0].endswith("?"), asked
    assert asked[0].index("number 4") < asked[0].index("number 3"), asked


def test_a_question_that_is_not_a_reference_gets_nothing(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "shoot is on 14 december", 1)
    assert st.recall("quantum flux capacitor", now=NOW) == []


def test_the_fallback_never_returns_a_retired_row(tmp_path):
    st = Store(str(tmp_path))
    a = _add(st, "the old address was 12 Hill Road", 6)
    b = _add(st, "the address is 4 Marine Drive", 2)
    st.db.execute("UPDATE memory SET superseded_by=?, valid_to=? WHERE id=?",
                  (b, NOW - 2 * 86400, a))
    st.db.commit()
    got = " ".join(st.recall("what was that thing again", now=NOW))
    assert "Marine Drive" in got and "Hill Road" not in got


def test_an_empty_store_says_nothing_rather_than_inventing(tmp_path):
    st = Store(str(tmp_path))
    # recall() still hands back no rows; the answer surface is what says so
    # plainly (stick/recall-nothing, see test_recall_nothing.py)
    assert st.recall("what was that thing again", now=NOW) == []
    assert st.recall_answer("what was that thing again", now=NOW) \
        == [Store.NOTHING]
