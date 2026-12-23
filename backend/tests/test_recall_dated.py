"""dated=False drops the date and keeps where the fact came from.

THE RULE THIS CERTIFIES (decided 12-16, gate conflict on the memory chain):
a recall line carries two parenthetical things - the date stamp
"[YYYY-MM-DD]" and the provenance "(you told me)". `dated=False` removes the
date and nothing else. Provenance is not a date: a line that says where a
fact came from is more honest than one that does not, and stripping the whole
parenthetical to remove a date is too blunt.

Both shapes were in dispute as if they were two spellings of one line, so
this test exists to say which one is the rule and why, rather than leaving
the next reader to infer it from two assertions in different files.
"""

import tempfile

from stick.store import Store


def _store():
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "the dentist is Dr Rao on Monday", source="chat",
                trust="owner")
    return st


def test_dated_true_carries_the_date_and_the_source():
    got = _store().recall("dentist", dated=True)
    assert len(got) == 1, got
    assert "[" in got[0] and "]" in got[0], got[0]
    assert got[0].endswith("(you told me)"), got[0]


def test_dated_false_drops_the_date_and_keeps_the_source():
    got = _store().recall("dentist", dated=False)
    assert len(got) == 1, got
    assert "[" not in got[0] and "]" not in got[0], got[0]
    assert got[0].startswith("the dentist is Dr Rao on Monday"), got[0]
    assert got[0].endswith("(you told me)"), got[0]


def test_the_two_shapes_differ_only_by_the_date():
    st = _store()
    dated = st.recall("dentist", dated=True)[0]
    undated = st.recall("dentist", dated=False)[0]
    # strip the stamp and the two are the same line: dated=False is not a
    # second wording of the fact
    assert dated.replace(" " + dated[dated.index("["):dated.index("]") + 1],
                         "") == undated, (dated, undated)
