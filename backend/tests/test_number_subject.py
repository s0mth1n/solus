"""A number belongs to the subject unless the subject names a quantity.

docs/MEMORY-FACTS.md owns the rule and the two lists; this file pins what the
comparator does with them. The default is the whole point: an unknown noun
keeps the number in the subject, so two different parcels stay two facts,
because the other mistake - retiring a real fact - cannot be seen.

Found 12-16: "the parcel 137 arrived late" then "the parcel 138 arrived late"
left ONE live row, so asking about parcel 137 answered with 138. At scale the
same defect collapsed a 400 row corpus to 147 live rows.
"""

import tempfile

import pytest

from stick import store as S
from stick.store import Store


def _write(first, second):
    st = Store(tempfile.mkdtemp())
    st.remember("fact", first, source="chat", trust="owner")
    st.remember("fact", second, source="chat", trust="owner")
    rows = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
    live = [r[0] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    return st, rows, live


# ---- a number that names a thing stays in the subject ---------------------

@pytest.mark.parametrize("first,second", [
    ("the parcel 137 arrived late", "the parcel 138 arrived late"),
    ("table 4 is booked", "table 5 is booked"),
    ("file 40 is missing", "file 41 is missing"),
    ("the meeting room is 4", "the meeting room is 5"),
    ("invoice 1042 is due friday", "invoice 1043 is due friday"),
    ("milestone 3 is done", "milestone 4 is done"),
    ("order 7 shipped", "order 8 shipped"),
    ("ticket 2210 was closed", "ticket 2211 was closed"),
    ("chapter 3 is long", "chapter 4 is long"),
])
def test_two_things_with_different_numbers_stay_two_facts(first, second):
    _, rows, live = _write(first, second)
    assert (rows, len(live)) == (2, 2), live


def test_a_noun_in_neither_list_keeps_the_number_in_the_subject():
    # the flipped default: the safe side is the duplicate row, not the lost
    # fact, so a noun nobody has classified yet reads as a name
    _, rows, live = _write("the kiosk 12 is open", "the kiosk 13 is open")
    assert (rows, len(live)) == (2, 2), live


# ---- a number a quantity word owns is a value -----------------------------

def test_the_rent_is_still_a_correction():
    st, rows, live = _write("the rent is 40000", "the rent is 45000")
    assert (rows, live) == (2, ["the rent is 45000"]), live
    served = st.recall("what is my rent")
    assert len(served) == 1 and "45000" in served[0], served


def test_a_quantity_word_can_sit_away_from_its_number():
    # "the rent for the flat is 40000" puts the flat between the quantity and
    # the number, so adjacency alone would miss it
    _, rows, live = _write("the rent for the flat is 40000",
                           "the rent for the flat is 45000")
    assert (rows, len(live)) == (2, 1), live


@pytest.mark.parametrize("first,second", [
    ("the school fee is 64000", "the school fee is 72000"),
    ("the deposit is 20000", "the deposit is 25000"),
    ("the total is 1500", "the total is 1800"),
    ("my weight is 70", "my weight is 72"),
])
def test_quantity_nouns_make_a_correction(first, second):
    _, rows, live = _write(first, second)
    assert (rows, live) == (2, [second]), live


# ---- a value that says so by its shape needs no noun ----------------------

@pytest.mark.parametrize("first,second", [
    ("standup 6pm", "standup 7pm"),
    ("passport expires 22nd dec", "passport expires on 5 january"),
    ("the deposit is 20000 rupees", "the deposit is 30000 rupees"),
    ("the deposit is rs 20000", "the deposit is 30000 rupees"),
])
def test_a_time_a_date_and_an_amount_are_values_whatever_the_noun(first,
                                                                  second):
    _, rows, live = _write(first, second)
    assert (rows, len(live)) == (2, 1), live


# ---- the rule itself, on the helper --------------------------------------

def test_only_a_quantity_word_makes_a_plain_number_a_value():
    assert S._is_value_number(["parcel", "137"], 1) is False
    assert S._is_value_number(["the", "rent", "is", "40000"], 3) is True


def test_a_quantity_anywhere_before_the_number_makes_it_a_value():
    assert S._is_value_number(["rent", "for", "flat", "is", "40000"], 4) is True
    assert S._is_value_number(["parcel", "for", "me", "is", "137"], 4) is False


def test_a_word_in_both_lists_would_read_as_a_quantity(monkeypatch):
    # no word is in both lists today; if one ever is, the quantity side wins,
    # because the quantity list is the only one the plain-number test reads.
    # The identifier list is not a veto: it names the words that make a
    # number a name when no quantity word is there at all.
    monkeypatch.setattr(S, "_QUANTITY_NOUNS", S._QUANTITY_NOUNS | {"quota"})
    assert S._is_value_number(["quota", "7"], 1) is True


def test_the_lists_are_disjoint():
    # the doc says so, so the code is checked against it
    assert S._ID_NOUNS & S._QUANTITY_NOUNS == set(), \
        S._ID_NOUNS & S._QUANTITY_NOUNS


# ---- the cost, pinned: a code correction keeps two rows -------------------

def test_a_gate_code_change_keeps_two_rows_and_the_answer_says_which_is_now():
    """THE DOCUMENTED CONSEQUENCE, PINNED (gate, 12-16).

    "code" is an identifier noun and no quantity word is present, so the
    second code does not replace the first at write time: the store keeps two
    live rows. The gate read the answer instead of the table and saw one line,
    which is also true - recall recognises the pair and serves the newer value
    with "(this replaced the other value he has, from ...)". Both halves are
    asserted here so neither can be claimed alone.

    This is the trade docs/MEMORY-FACTS.md names: a duplicate row he can see,
    rather than a real fact retired silently. The lexical path has no route to
    correcting a code; the write-time model check does, and the answer already
    says which value is current.
    """
    st, rows, live = _write("the gate code is 4417", "the gate code is 4418")
    assert (rows, live) == (2, ["the gate code is 4417",
                                "the gate code is 4418"]), live
    served = st.recall("gate code")
    assert len(served) == 1, served
    assert "4418" in served[0], served
    assert "this replaced the other value" in served[0], served
