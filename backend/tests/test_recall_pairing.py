"""A word that tells two facts apart is not a value that changed.

The conflict path exists so that two rows about ONE thing come back as one
value: "the wifi password is hunter2" and "the wifi password is swordfish"
are one subject with two values, and the newer one is the answer. It found
those rows by pairing any two that differ by exactly one token on each side,
which was written for a password or a name changing - and that rule cannot
tell a changing value from a distinguishing noun.

Fifteen notes about fifteen different plants differ by exactly one token
each ("asha", "rahul", ...), so the whole set paired into one subject, one
line was served, and it said the other fourteen were a value he replaced.
They were not: asha's plant is not rahul's plant. The cap below was doing
its job the whole time - it keeps the right end of the history and says how
many it left out - and this rule threw the facts away one layer above it
without a word.

So the rule is narrower now: two rows pair only when the one word they
differ by sits in a fact's VALUE slot, the word before it being a copula
("the password IS hunter2", "my manager IS asha"). A word in front of a
verb names a thing ("plant asha NEEDS water") and tells two facts apart.
Where the shape is ambiguous the rule declines to pair: a missed pairing
shows him two rows and he can see the history, a wrong pairing shows him
one row and tells him a fact he does not have.
"""

import time

from stick.store import Store

NOW = 1_800_000_000.0
DAY = 86400.0
NAMES = "asha ravi meera priya arjun kavya rohan sneha vikram anita deepak " \
        "nisha sanjay pooja rahul".split()


def _add(st, text, days, trust="owner", source="chat"):
    rid = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW - days * DAY, rid))
    st.db.commit()
    return rid


def test_fifteen_plants_are_fifteen_facts_not_one_replaced_value(tmp_path):
    st = Store(str(tmp_path))
    for i, n in enumerate(NAMES):
        _add(st, f"the balcony plant {n} needs water", len(NAMES) - i)
    live = st.db.execute(
        "SELECT count(*) FROM memory WHERE superseded_by IS NULL").fetchone()[0]
    assert live == len(NAMES), live

    got = st.recall("balcony plant water", now=NOW)
    # the cap keeps the right end of the history and says so; what it must
    # never do is serve one line and call the other fourteen a replaced value
    assert len(got) == st.RECALL_LIMIT, got
    assert not any("replaced" in g for g in got), got
    assert len({g.split(" [")[0] for g in got}) == len(got), got

    ans = st.recall_answer("balcony plant water", now=NOW)
    assert len(ans) == st.RECALL_LIMIT + 1, ans
    left_out = len(NAMES) - st.RECALL_LIMIT
    assert f"and {left_out} more about this" in ans[-1], ans


def test_two_people_s_plants_stay_two_facts_at_the_unit_level(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the balcony plant asha needs water", 3)
    _add(st, "the balcony plant rahul needs water", 2)
    got = st.recall("balcony plant water", now=NOW)
    assert len(got) == 2, got
    assert st.recall_why("balcony plant water", now=NOW)["conflicts"] == []


def test_a_password_change_is_still_one_subject_with_the_newer_value(tmp_path):
    """The reverse case, and the behaviour that must not be collateral
    damage: a word value in the value slot still pairs."""
    st = Store(str(tmp_path))
    _add(st, "the wifi password is hunter2", 20, trust="agent", source="tool")
    _add(st, "the wifi password is swordfish", 3, trust="agent",
         source="tool")
    why = st.recall_why("wifi password", now=NOW)
    assert len(why["lines"]) == 1, why["lines"]
    assert "swordfish" in why["lines"][0] and "hunter2" not in why["lines"][0]
    assert "replaced the other value" in why["lines"][0], why["lines"]
    assert why["conflicts"][0]["why"] == "the newer of the two"


def test_a_short_sentence_is_left_as_two_rows_on_purpose(tmp_path):
    """A LIMIT, not a goal: pairing needs three keyed tokens on each side, so
    a name that changed inside a two-word fact ("my manager is asha") stays
    two rows. That is the direction the rule fails in on purpose - two rows
    he can see the history in, rather than one row asserting a replacement -
    and it is pinned here so that changing it is a decision, not a slip."""
    st = Store(str(tmp_path))
    _add(st, "my manager is asha", 30)
    _add(st, "my manager is ravi", 4)
    got = st.recall("my manager", now=NOW)
    assert len(got) == 2, got
    assert not any("replaced" in g for g in got), got
