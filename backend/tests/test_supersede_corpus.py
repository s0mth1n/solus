"""The supersede decisions the suite actually makes, as data.

Harvested (main 12-17) by wrapping Store._remember while the suite ran and
keeping every pair the comparison loop retired: test_fact_dedupe,
test_supersede_candidates, test_superseded_recall,
test_recall_conflict_phrasing and the recall and correction slice of
test_fixes. The harvest itself is in the tree next to this file, as data -
tests/fixtures/supersede_decisions.json, all 41 decisions - so the reduction below
can be re-derived by anyone rather than taken on trust. Each pair is replayed here in a store that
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
import collections
import json
import pathlib

import pytest

from solus import store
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
    # THE ROW HOLDS THE FACT, NOT THE INSTRUCTION THAT INTRODUCED IT (12-19,
    # #51): the store strips the correction cue before storing, so this
    # compares against what the store stores rather than against the raw
    # sentence. For every pair with no cue the two are the same string.
    assert store.strip_imperative(new) in live, live
    st.db.close()


def test_the_corpus_is_the_whole_harvest_and_has_no_duplicates():
    """A corpus that quietly loses pairs stops being evidence."""
    assert len(DECISIONS) == 27, len(DECISIONS)
    assert len(set(DECISIONS)) == 27, "a pair appears twice"
    assert all(new != old for new, old in DECISIONS)


#: the harvest the 27 above were reduced from: 41 loop decisions, raw, in the
#: order the suite produced them. In the tree so the reduction is checkable.
HARVEST = (pathlib.Path(__file__).parent / "fixtures"
           / "supersede_decisions.json")


def _folded(pair):
    """Case and whitespace folded - the loosest key anyone would dedupe on."""
    return (" ".join(pair[0].split()).lower(),
            " ".join(pair[1].split()).lower())


def _harvested():
    return [tuple(p) for p in json.loads(HARVEST.read_text())["decisions"]]


def test_the_corpus_is_exactly_the_harvest_it_was_reduced_from():
    """41 decisions reduce to the 27 cases above, and nothing else."""
    got = _harvested()
    assert len(got) == 41, len(got)
    assert len(set(got)) == 27, len(set(got))
    assert set(got) == set(DECISIONS), (
        "the corpus and the harvest disagree: "
        f"{sorted(set(got) ^ set(DECISIONS))}")
    assert len(DECISIONS) == 27


def test_the_14_repeats_are_the_same_pair_twice_not_two_pairs_that_read_alike():
    """A corpus that lost a decision to deduping would show a tidier number.

    The 14 dropped entries have to be literal repeats. Checked on the raw
    text and again on the case-and-whitespace-folded text, so a pair that
    only collapsed because two DIFFERENT decisions normalised the same way
    fails here instead of quietly shrinking the corpus.
    """
    got = _harvested()
    assert sum(n - 1 for n in collections.Counter(got).values()) == 14
    folded = collections.Counter(_folded(p) for p in got)
    assert len(folded) == 27, [k for k, n in folded.items() if n > 1]
    for key, n in folded.items():
        same = {p for p in got if _folded(p) == key}
        assert len(same) == 1, (
            f"{n} harvested decisions fold onto one key but are not one pair: "
            f"{sorted(same)}")
