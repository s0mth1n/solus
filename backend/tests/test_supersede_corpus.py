"""The supersede decisions the suite actually makes, as data.

Harvested (main 12-17) by wrapping Store._remember while the suite ran - see
/workspace/solus-work/harvest_plugin.py - and keeping every pair the comparison
loop retired: test_fact_dedupe, test_supersede_candidates,
test_superseded_recall, test_recall_conflict_phrasing and the recall and
correction slice of test_fixes. Each pair is replayed here in a store that
holds only the older row, through the same chat path, so a change to
_value_swap or to any rule in the loop has to face all 27 of them rather than
the two or three a hand-written test happens to cover.

The harvest recorded 41 loop decisions and 27 DISTINCT pairs: the same pair
was harvested more than once when two tests both produced it. This is the 27.
Replayed in this minimal harness they all reproduce, which is why the corpus
carries no per-pair setup. The two no-shared-word decisions in the harvest are
NOT here: they come from explicit supersede() calls in
test_turn_order_decides_a_supersede_not_the_id, which name two rows by id and
never enter the loop this corpus protects.

WHAT IT BITES, measured rather than assumed (main 12-17): this is an OUTCOME
corpus and the rules that retire a pair are redundant on it. Disabling
_value_swap alone loses 0 of 27, event_same alone 0, _currency_only_diff alone
0; only _value_change has exclusive pairs, 3 of 27. Disabling all four at once
loses 18, and the 9 that survive go through an explicit supersede() the writer
makes. So a change that removes ONE rule can pass this corpus because another
rule covers the same pair - which is the right thing for a corpus of outcomes
to say, and the wrong thing to mistake for per-rule coverage.
"""
import pytest

from solus.store import Store

#: (the newer fact, the older fact it retires)
DECISIONS = [
    ('the gate code is 4417 for the main door',
     'the gate code is 4417'),
    ('meeting with Sam at 5pm was cancelled',
     'meeting with Sam at 5pm'),
    ('Sam lives in Pune near the college',
     'Sam lives in Pune'),
    ('flight leaves at 7:40 pm, moved to gate 9',
     'flight leaves at 7:40 pm'),
    ('plumber 1800',
     'the plumber costs 1800'),
    ('rajesh dentist appointment friday',
     'rajesh dentist'),
    ("mom's flight is at 8pm",
     "mom's flight lands at 6pm"),
    ('standup moved to 7',
     'standup is at 6'),
    ("mom's flight at 6pm friday",
     "mom's flight is at 8pm"),
    ("Mom's flight lands at 7pm on Sunday, Indigo",
     "Mom's flight lands at 6pm on Sunday, Indigo"),
    ("Mom's flight moved to 8pm on Sunday, Indigo",
     "Mom's flight lands at 7pm on Sunday, Indigo"),
    ('the plumber costs 1800',
     'plumber 1800'),
    ('the plumber costs 1800 for the bathroom',
     'the plumber costs 1800'),
    ('never put calls before 11am, i am useless in the morning',
     'never put calls before 11am'),
    ("mom's flight is 9pm",
     "mom's flight is at 6pm"),
    ('actually the plumber costs 2200',
     'the plumber costs 1800'),
    ("mom's flight is now 9pm",
     "mom's flight is at 6pm"),
    ("no, mom's flight is 9pm",
     "mom's flight is at 6pm"),
    ("actually mom's flight is 9pm",
     "mom's flight is at 6pm"),
    ("make that 9pm for mom's flight",
     "mom's flight is at 6pm"),
    ("sorry, mom's flight is 9pm instead",
     "mom's flight is at 6pm"),
    ("mom's flight moved to 9pm",
     "mom's flight is at 6pm"),
    ('I changed the gate code to 4418',
     'the gate code is 4417'),
    ('the electrician is coming at 5pm on Saturday 19 Dec 2026',
     'the electrician is coming at 4pm on Saturday 19 Dec 2026'),
    ('my delhi flight is on Tuesday 22 Dec 2026',
     'my delhi flight is on Tuesday 15 Dec 2026'),
    ('the electrician is coming is at 5pm',
     'the electrician is coming is at 4pm'),
    ("mom's flight lands 8pm",
     "mom's flight lands 6pm"),
]


@pytest.mark.parametrize("new,old", DECISIONS)
def test_the_loop_still_retires_the_older_fact(tmp_path, new, old):
    st = Store(str(tmp_path))
    st.remember("fact", old, source="chat", trust="owner")
    st.remember("fact", new, source="chat", trust="owner")
    row = st.db.execute(
        "SELECT superseded_by FROM memory WHERE text=?", (old,)).fetchone()
    assert row is not None, f"the older row vanished rather than retiring: {old!r}"
    assert row["superseded_by"] is not None, (
        f"the loop no longer retires {old!r} when {new!r} arrives")
    live = [r["text"] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    assert new in live, live
    st.db.close()


def test_the_corpus_is_the_whole_harvest_and_has_no_duplicates():
    """A corpus that quietly loses pairs stops being evidence."""
    assert len(DECISIONS) == 27, len(DECISIONS)
    assert len(set(DECISIONS)) == 27, "a pair appears twice"
    assert all(new != old for new, old in DECISIONS)
