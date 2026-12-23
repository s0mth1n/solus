"""Row 16's open item: the supersede filter's window is relative, not just
the top five.

The cell says it: "the filter is still the top five FTS rows, so where more
than five rows share a word the model is shown the best five and not
necessarily the right one; a relative bm25 [floor]". A write that shares one
common word with a long, unrelated row handed that row to the light model and
asked whether one replaces the other - a question with no true answer, and a
chance to retire a good row by mistake.

The window is now four times the limit and a row survives only if it is at
least half the best match in this query (bm25 is negative, so the test is
score <= best * floor).
"""

from stick.store import Store


def test_a_weak_match_is_not_a_candidate(tmp_path):
    st = Store(str(tmp_path))
    strong = st.remember("fact", "the gate code is 4417", source="chat")
    weak = st.remember(
        "fact",
        "the gate was painted last spring and the neighbour said the hinge "
        "sticks when it rains, which he mentioned while walking past with "
        "the dog on a long slow afternoon", source="chat")
    got = [r["id"] for r in st.supersede_candidates("the gate code is 8823")]
    assert strong in got, got
    assert weak not in got, got


def test_a_comparable_match_is_still_a_candidate(tmp_path):
    """The other direction: the floor must not throw away a real competitor,
    or a changed value stops being seen at all."""
    st = Store(str(tmp_path))
    a = st.remember("fact", "the boiler service is booked for 12 march 2027",
                    source="chat")
    b = st.remember("fact", "the boiler service costs 2400 rupees",
                    source="chat")
    got = [r["id"] for r in st.supersede_candidates(
        "the boiler service is booked for 3 april 2027")]
    assert a in got, got
    assert b in got, got


def test_the_limit_is_still_honoured(tmp_path):
    st = Store(str(tmp_path))
    for i in range(8):
        st.remember("fact", f"the gate code note {i} is {4400 + i}",
                    source="chat")
    got = st.supersede_candidates("the gate code note is 9999", limit=3)
    assert len(got) <= 3, got
