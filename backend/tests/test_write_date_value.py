"""A date corrected on both the day and the month replaces the old date.

"passport expires 22nd dec" then "passport expires on 5 january" left BOTH
rows live (found 12-16 while pinning the reworded corrections, identical at
14e7955 and at ddb8f96). The month sat in the subject set in _value_swap, so
the two rows failed the subject-subset test while their day numbers, which
are values, differed: a correction that landed as a second fact, and recall
served the old date first.

A month now counts as part of a date value when the row also carries a
number. The negatives are here with it: a weekday is not a date value
(monday and sunday are two schedules, not one corrected date), and a number
that labels an item stays in the subject, so two invoices stay two.
"""

import tempfile

from solus.store import Store


def _write(first, second):
    st = Store(tempfile.mkdtemp())
    st.remember("fact", first, source="chat", trust="owner")
    st.remember("fact", second, source="chat", trust="owner")
    rows = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
    live = [r[0] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    return st, rows, live


def test_a_new_day_and_month_replaces_the_old_date():
    st, rows, live = _write("passport expires 22nd dec",
                            "passport expires on 5 january")
    assert (rows, live) == (2, ["passport expires on 5 january"]), live
    # and the answer is the new date, not the retired one
    served = st.recall("when does my passport expire")
    assert len(served) == 1 and "5 january" in served[0], served
    assert not any("22nd dec" in line for line in served), served


def test_a_new_month_alone_still_replaces_the_old_date():
    # already true before this row: the day number is the same, so the two
    # keys differ only by the month
    _, rows, live = _write("passport expires 22nd dec",
                           "passport expires 22nd january")
    assert (rows, live) == (2, ["passport expires 22nd january"]), live


def test_a_year_added_still_replaces_the_old_date():
    _, rows, live = _write("passport expires 22nd dec",
                           "passport expires 22nd december 2027")
    assert (rows, live) == (2, ["passport expires 22nd december 2027"]), live


def test_two_weekdays_are_two_schedules_not_one_corrected_date():
    # the case that must NOT collapse: a weekday names which day the flight
    # is, so monday is a second flight and both rows stay live
    _, rows, live = _write("mom's flight lands 6pm sunday",
                           "mom's flight lands 6pm monday")
    assert (rows, live) == (2, ["mom's flight lands 6pm sunday",
                                "mom's flight lands 6pm monday"]), live


def test_a_number_that_labels_an_item_keeps_two_things_apart():
    # 1042 and 1043 are two invoices whatever the dates say
    _, rows, live = _write("invoice 1042 is due 5 dec",
                           "invoice 1043 is due 5 jan")
    assert rows == 2 and len(live) == 2, live


def test_a_month_with_no_day_is_not_turned_into_a_value():
    # the guard on the rule: a month only counts when a number anchors it.
    # Whatever the store does with these two, it must not be the new date
    # rule doing it - _date_values must return no month for a dateless row
    from solus.store import _date_values
    assert _date_values(["trip", "goa", "december"]) == set()
    assert _date_values(["expires", "22", "december"]) == {"22", "december"}


def test_a_debt_restated_with_a_new_amount_replaces_the_old_one():
    """12-19: "I owe sam 500 rupees" then "700 rupees" left BOTH live.

    No List A noun is in that sentence, so the number stayed in the subject
    and the second statement was a new fact. A currency word follows the
    number and is the value's own unit, which is what makes it a value.
    """
    st, rows, live = _write("I owe sam 500 rupees", "I owe sam 700 rupees")
    assert (rows, live) == (2, ["I owe sam 700 rupees"]), live


def test_a_ticket_number_is_not_an_amount():
    """The negative that matters more: an identifier merged into a value
    retires a real fact, so two tickets must stay two."""
    _, _, live = _write("the ticket 137", "the ticket 138")
    assert len(live) == 2, live


def test_an_order_number_that_looks_like_money_stays_two():
    """A number with no unit word is still part of the subject, however much
    it looks like an amount."""
    _, _, live = _write("order 500", "order 700")
    assert len(live) == 2, live
