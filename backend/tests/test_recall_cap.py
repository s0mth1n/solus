"""A recall is bounded, and it says what it left out.

An unbounded recall is how a context window gets eaten; a silently shortened
one leaves him unable to tell what he is missing. So the answer surface
returns at most RECALL_LINES facts, and when there are more it ends with one
line that says how many and how to see them.
"""

from solus.store import Store

NOW = 1_800_000_000.0
_WORDS = ["boiler", "leak", "key", "meter", "bill", "paint", "lock",
          "window", "door", "tap", "wire", "roof", "drain", "fuse", "gate",
          "fence", "alarm", "chimney", "gutter", "step"]


def _flat(st, n):
    # a number in identifier position keeps these separate facts: without it
    # the writer reads them as one fact with a changing value
    for i in range(n):
        st.remember("fact",
                    f"flat job {i}: the {_WORDS[i]} needs attention",
                    source="chat", trust="owner")


def test_a_long_answer_is_capped_and_says_how_many_are_left(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, 12)
    got = st.recall_answer("flat job", now=NOW)
    assert len(got) == Store.RECALL_LINES + 1, got
    assert all("needs attention" in x for x in got[:-1]), got
    last = got[-1]
    assert last.startswith("and 4 more about this"), last
    assert "ask me to show the rest" in last


def test_the_number_left_out_is_the_real_one(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, 20)
    last = st.recall_answer("flat job", now=NOW)[-1]
    # 20 rows matched, eight were served
    assert last.startswith("and 12 more about this"), last


def test_an_answer_that_fits_is_untouched(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, 3)
    got = st.recall_answer("flat job", now=NOW)
    assert len(got) == 3
    assert not any("more about this" in x for x in got), got


def test_exactly_the_cap_gets_no_extra_line(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, Store.RECALL_LINES)
    got = st.recall_answer("flat job", now=NOW)
    assert len(got) == Store.RECALL_LINES, got
    assert not any("more about this" in x for x in got), got


def test_a_caller_can_ask_for_a_smaller_cap(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, 6)
    got = st.recall_answer("flat job", limit=2, now=NOW)
    assert len(got) == 3, got
    assert got[-1].startswith("and 4 more about this"), got


def test_recall_itself_is_unchanged(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, 12)
    # the rows a caller asks for are the rows it gets: the cap is the answer
    # surface's, not the store's
    assert len(st.recall("flat job", now=NOW)) == 8
    assert not any("more about this" in x
                   for x in st.recall("flat job", now=NOW))


def test_the_cap_line_is_not_a_fact(tmp_path):
    st = Store(str(tmp_path))
    _flat(st, 12)
    last = st.recall_answer("flat job", now=NOW)[-1]
    # no date, no provenance note, nothing a later reader could mistake for
    # something he said
    assert "[" not in last and "(you told me)" not in last
