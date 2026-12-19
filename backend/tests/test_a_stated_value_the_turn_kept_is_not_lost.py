"""A value the turn kept is not reported as lost (#27, 12-19).

THE DEFECT, measured on main 72e472dc. `store.stated_not_stored` collects the
numbers and dates in his message and then reads its haystack from one place:

    rows = [str(r[0] or "") for r in self.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]

So "research the best standing desks under 300 dollars and write it up" - a
figure that landed in the task row the turn started and went to the worker -
came back as a value the store does not hold, and he was told "I did not keep
what you told me about ...". A dropped fact he can restate; a fact that is
there and called lost teaches him the store cannot be trusted, and he restates
it into a duplicate. The mirror-image case for dates is already written down in
store.py's own note; this is the same false line arriving by a different route,
so it is fixed as the class: a value counts as held when any row the turn can
still read back carries it.

THE QUOTE, measured on the same reproduction. `_stated_phrase` clips to eight
words around the value and returns the fragment with no mark, so a cut clause
("...and write") is indistinguishable from a whole sentence he wrote.
"""
from solus.store import Store


def _stored_elsewhere(tmp_path):
    """A task row carrying the figure, and nothing in memory."""
    st = Store(str(tmp_path))
    st.add_message("chat", "user",
                   "research the best standing desks under 300 dollars and "
                   "write it up")
    st.task_create("Best standing desks under 300 dollar", "brief",
                   origin_msg=1)
    return st


def test_a_figure_that_landed_in_the_task_is_not_reported_missing(tmp_path):
    st = _stored_elsewhere(tmp_path)
    try:
        got = st.stated_not_stored(
            "research the best standing desks under 300 dollars and write "
            "it up")
    finally:
        st.close()
    assert got["stated"], got
    assert got["missing"] == [], got


def test_a_figure_nothing_holds_is_still_reported(tmp_path):
    """The guard: the check still says something when the value really is in
    none of the rows."""
    st = Store(str(tmp_path))
    try:
        got = st.stated_not_stored("the deposit is 4500 rupees")
    finally:
        st.close()
    assert got["missing"] == ["4500"], got


def test_the_quote_says_it_was_cut():
    """A fragment must not read as a whole sentence he wrote."""
    from solus.agent import _stated_phrase
    said = _stated_phrase(
        "research the best standing desks under 300 dollars and write it up",
        "300")
    assert said.startswith("...") or said.endswith("..."), said
    assert "300" in said, said


def test_a_whole_clause_is_quoted_whole():
    """The other direction: nothing was cut, so nothing is marked."""
    from solus.agent import _stated_phrase
    said = _stated_phrase("the deposit is 4500 rupees", "4500")
    assert "..." not in said, said
    assert "4500" in said, said
