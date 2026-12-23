"""The row that answers the question beats the row that merely mentions it.

Recall fuses relevance, recency and trust. Relevance is the share of the
best bm25 in the query, recency is a 30-day half-life. With recency added
flat, a fresh row that shares one word with the question could outrank the
row that answers it: asked "boiler service date", the row "the boiler makes
a noise sometimes" (one day old, one word) was served ABOVE "the boiler
service is booked for 12 march 2027" (six months old, two words).

Recency now scales the relevance it is helping rather than sitting beside it
as a flat bonus: it decides between rows that match comparably well, and it
cannot lift a row that matches half as well over one that matches fully.
"""

import time

from stick.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0


def _add(st, text, days, trust="owner"):
    rid = st.remember("fact", text, source="chat", trust=trust)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, rid))
    st.db.commit()
    return rid


def test_the_row_that_answers_the_question_is_served_first(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the boiler service is booked for 12 march 2027", 180)
    _add(st, "the boiler makes a noise sometimes", 1)
    got = st.recall("boiler service date", now=NOW)
    assert len(got) == 2, got
    assert got[0].startswith("the boiler service is booked"), got


def test_a_fresh_near_tie_still_wins(tmp_path):
    """The other side of the rule: recency still decides when the match is
    comparable, which is what it is for."""
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees", 120)
    _add(st, "the gym membership costs 1800 rupees", 2)
    got = st.recall("gym membership cost", now=NOW)
    assert got and "1800" in got[0], got
