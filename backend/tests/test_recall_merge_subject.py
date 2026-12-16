"""A joined line is headed by a person or a thing, never by a date.

The combine path falls back to "a capitalised word two rows share" when no
known person links them. That made five appointment notes read as
"February: the arjun appointment ...; the priya appointment ...", which
says nothing about what they are about. A month or a weekday names no
subject: when it is all the rows share, they are served as they are.
"""

import tempfile

from solus.store import Store

NOW = 1_800_000_000.0


def _store(facts):
    st = Store(tempfile.mkdtemp())
    for t in facts:
        st.remember("fact", t, source="chat", trust="owner")
    return st


def test_a_month_never_heads_a_joined_line():
    st = _store([f"the {n} appointment is on {k + 1} February at 10am"
                 for k, n in enumerate(["asha", "ravi", "meera", "priya"])])
    got = st.recall_answer("appointment", now=NOW)
    assert not any(x.lower().startswith("february:") for x in got), got
    # each note is served as the fact it is
    for n in ("asha", "ravi", "meera", "priya"):
        assert any(n in x for x in got), (n, got)


def test_a_weekday_never_heads_a_joined_line():
    st = _store(["the boiler is serviced on Monday",
                 "the plumber comes on Monday"])
    got = st.recall_answer("Monday", now=NOW)
    assert not any(x.lower().startswith("monday:") for x in got), got
    assert len(got) == 2, got


def test_a_person_still_heads_a_joined_line():
    st = _store(["Owner likes filter coffee", "Owner flies aisle"])
    got = st.recall_answer("Owner", now=NOW)
    assert len(got) == 1 and got[0].startswith("Owner: "), got
    assert "one line holding 2 facts" in got[0], got


def test_a_thing_still_heads_a_joined_line():
    st = _store(["the Crux deploy is on Friday", "the Crux budget is 5000"])
    got = st.recall_answer("Crux", now=NOW)
    assert len(got) == 1 and got[0].startswith("Crux: "), got


def test_no_join_when_the_only_shared_word_is_a_date():
    st = _store(["the dentist is on 3 March", "the dentist costs 4000"])
    joined = [x for x in st.recall_answer("dentist", now=NOW)
              if "one line holding" in x]
    assert not joined, joined
