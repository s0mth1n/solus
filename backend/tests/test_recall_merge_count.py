"""A joined line says how many facts it holds, and can be unfolded.

The combine path serves several facts about one person as one line. That
line used to give no sign of how much it had merged, so the answer could
hold four facts and read like one. Now it says the count, and "list them
one by one" (recall with all=true) gives them back as separate lines.
"""

import tempfile

from solus import tools
from solus.store import Store

NOW = 1_800_000_000.0


def _store(facts):
    st = Store(tempfile.mkdtemp())
    for t in facts:
        st.remember("fact", t, source="chat", trust="owner")
    return st


_FACTS = ["Owner likes filter coffee",
          "Owner's dentist is Dr. Rao in Pune",
          "Owner flies aisle",
          "Owner works at Crux"]


def test_the_joined_line_says_how_many_facts_it_holds():
    st = _store(_FACTS)
    got = st.recall_answer("Owner", now=NOW)
    assert len(got) == 1, got
    assert "one line holding 4 facts" in got[0], got
    assert "ask me to list them one by one" in got[0], got


def test_nothing_is_dropped_from_the_joined_line():
    st = _store(_FACTS)
    line = st.recall_answer("Owner", now=NOW)[0]
    for word in ("filter coffee", "dentist is Dr. Rao", "flies aisle",
                 "works at Crux"):
        assert word in line, (word, line)


def test_the_count_is_right_for_two_as_well():
    st = _store(_FACTS[:2])
    line = st.recall_answer("Owner", now=NOW)[0]
    assert "one line holding 2 facts" in line, line


def test_full_lists_them_one_by_one():
    st = _store(_FACTS)
    got = st.recall_answer("Owner", now=NOW, full=True)
    assert len(got) == 4, got
    assert not any("one line holding" in x for x in got), got
    assert any("filter coffee" in x for x in got), got


def test_the_recall_tool_can_unfold_it():
    st = _store(_FACTS)

    class Ctx:
        pass
    ctx = Ctx()
    ctx.store = st
    joined = tools._recall({"query": "Owner"}, ctx, None)
    assert "one line holding 4 facts" in joined, joined
    unfolded = tools._recall({"query": "Owner", "all": True}, ctx, None)
    assert unfolded.count("\n- ") == 3, unfolded
    assert "one line holding" not in unfolded, unfolded


def test_a_single_fact_is_not_labelled_as_joined():
    st = _store(["Owner likes filter coffee"])
    line = st.recall_answer("filter coffee", now=NOW)[0]
    assert "one line holding" not in line, line


def test_the_unfolded_answer_is_still_bounded():
    st = Store(tempfile.mkdtemp())
    # a numbered set the writer keeps apart, all about the same person
    words = ["boiler", "leak", "key", "meter", "bill", "paint", "lock",
             "window", "door", "tap", "wire", "roof"]
    for i, w in enumerate(words):
        st.remember("fact", f"Owner job {i}: the {w} needs attention",
                    source="chat", trust="owner")
    got = st.recall_answer("Owner job", now=NOW, full=True)
    assert len(got) == Store.RECALL_LINES + 1, got
    assert got[-1].startswith("and 4 more about this"), got
