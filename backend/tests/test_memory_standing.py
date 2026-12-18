"""A standing fact does not fade, and is not "kept for good" (12-19).

Decided in docs/MEMORY-FACTS.md: recency fading is right for conversation and
wrong for a debt. "I owe sam 500 rupees" must still be there in March, while
"the dentist is on Sunday 20 Dec 2026" is an arrangement that passes and
should fade like everything else.

The flag is deliberately NOT `pinned`, which means kept for good: a pinned row
is un-forgettable, skipped by dream curation and excluded from the supersede
query. A debt has to be both forgettable and correctable, so it is its own
column and only the recency term reads it.
"""
import tempfile
import time

from solus.store import Store, _standing_fact


def _store():
    return Store(tempfile.mkdtemp())


def test_money_and_obligations_are_standing_and_arrangements_are_not():
    assert _standing_fact("I owe sam 500 rupees")
    assert _standing_fact("the deposit is 1.5 lakh")
    assert _standing_fact("the plumber costs 1800 rupees")
    # a day or a clock makes it an arrangement, however much money is in it
    assert not _standing_fact("the dentist is on Sunday 20 Dec 2026")
    assert not _standing_fact("sam is coming at 6")
    assert not _standing_fact("we need 3 chairs for the shoot")


def test_a_debt_keeps_full_recency_and_a_dated_fact_fades():
    st = _store()
    old = time.time() - 730 * 86400
    st.remember("fact", "I owe sam 500 rupees", source="chat",
                trust="owner", ts=old)
    st.remember("fact", "the dentist is on Sunday 20 Dec 2026",
                source="chat", trust="owner", ts=old)
    explain = {}
    st.recall("sam rupees dentist", explain=explain)
    rec = {d["id"]: d["rec"] for d in explain["scored"]}
    assert rec[1] == 1.0, rec           # the debt: full recency, two years on
    assert rec[2] < 0.01, rec           # the arrangement: faded


def test_a_standing_fact_is_not_pinned():
    """The difference that makes the flag safe: a debt can still be
    corrected and still be forgotten."""
    st = _store()
    st.remember("fact", "I owe sam 500 rupees", source="chat", trust="owner")
    row = st.db.execute(
        "SELECT standing, pinned FROM memory").fetchone()
    assert (row["standing"], row["pinned"]) == (1, 0), dict(row)
    # correctable: the restatement replaces it
    st.remember("fact", "I owe sam 700 rupees", source="chat", trust="owner")
    live = [r[0] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    assert live == ["I owe sam 700 rupees"], live
    # and forgettable
    st2 = _store()
    st2.remember("fact", "I owe sam 500 rupees", source="chat", trust="owner")
    st2.forget("sam")
    left = [r[0] for r in st2.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    assert left == [], left
