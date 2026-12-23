"""One fact written two ways is one row, whichever way he wrote it.

COMPARISON row 15: the store already joined a restatement in his other
words, but only when the wording differed by words. A restatement usually
differs by SPELLING - "22nd of dec" against "december 22", "rs 40000"
against "40000 rupees", "64k" against "64000", "2 pm" against "2pm" - and
each of those made a second row for one fact, so recall then served the
same thing twice and called one copy a replacement of the other.

Every case below is a row count, and the negatives are here with them: a
spelling rule that forgives a digit is a rule that swallows a correction
(the 6pm appointment moved to 7pm) or two different things (invoice 1042
and 1043, friday and monday).
"""

import tempfile

from stick.store import Store


def _rows(st):
    return st.db.execute("SELECT count(*) FROM memory").fetchone()[0]


def _live(st):
    return st.db.execute(
        "SELECT count(*) FROM memory WHERE superseded_by IS NULL"
    ).fetchone()[0]


def _add(st, text, source="chat", trust="owner"):
    return st.remember("fact", text, source=source, trust=trust)


def _pair(first, second):
    st = Store(tempfile.mkdtemp())
    _add(st, first)
    _add(st, second)
    return st


# ---- the spelling of a value is not a second fact -------------------------

def test_an_ordinal_and_a_month_spelling_are_one_fact():
    st = _pair("passport expires 22nd dec", "passport expires on 22nd December")
    assert (_rows(st), _live(st)) == (1, 1)


def test_the_month_first_is_the_same_date():
    st = _pair("passport expires 22nd of dec", "passport expires december 22")
    assert (_rows(st), _live(st)) == (1, 1)


def test_a_rupee_sign_and_the_word_are_one_amount():
    st = _pair("rent is \u20b940000", "rent is 40000 rupees")
    assert (_rows(st), _live(st)) == (1, 1)


def test_rs_and_rupees_are_one_amount():
    st = _pair("rent is rs 40000", "rent is 40000 rupees")
    assert (_rows(st), _live(st)) == (1, 1)


def test_a_currency_word_left_out_is_one_amount():
    # the case that stayed two rows after the first pass: "per" is filler
    # and dropped, "rs" is a currency word and kept, so the two keys
    # differed by one token that names the unit of a number both sides
    # already carry
    st = _pair("rent is 40000 per month", "rent is rs 40000 a month")
    assert (_rows(st), _live(st)) == (1, 1)


def test_a_short_scale_word_is_the_number():
    st = _pair("school fee is 64k", "school fee is 64000")
    assert (_rows(st), _live(st)) == (1, 1)


def test_lakh_and_crore_are_the_number():
    st = _pair("flat costs 1.5 lakh", "flat costs 150000")
    assert (_rows(st), _live(st)) == (1, 1)
    st2 = _pair("plot costs 2 cr", "plot costs 20000000")
    assert (_rows(st2), _live(st2)) == (1, 1)


def test_a_space_in_the_time_is_one_appointment():
    st = _pair("meeting at 2 pm", "meeting at 2pm")
    assert (_rows(st), _live(st)) == (1, 1)


def test_a_standup_written_either_way_is_one_standup():
    st = _pair("standup 6pm", "standup 6 pm")
    assert (_rows(st), _live(st)) == (1, 1)


# ---- the negatives: a digit is never forgiven -----------------------------

def test_a_reworded_correction_still_replaces_the_old_value():
    """The spelling rule must not cost the supersede path. A correction is
    rarely a bare number change: he says how it changed. Each pair below is
    one fact, two rows kept as history, one live, and the live one is the
    new value."""
    for before, after in (
            ("standup 6pm", "standup is now 7pm"),
            ("standup 6pm", "the standup has moved to 7pm"),
            ("standup 6pm", "the standup now happens at 7pm"),
            ("rent is 40000 per month", "rent is rs 45000 a month"),
            ("rent is 40000 per month",
             "the rent went up to rs 45000 a month"),
            ("mom's flight lands 6pm sunday",
             "mom's flight now lands 7pm sunday"),
            ("gym fee is 1500", "the gym fee is 1800 now"),
            ("school fee is 64k", "the school fee is now 72k")):
        st = _pair(before, after)
        live = [r[0] for r in st.db.execute(
            "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
        assert (_rows(st), live) == (2, [after]), (before, after, live)


def test_a_moved_time_is_a_correction_not_a_spelling():
    st = _pair("standup 6pm", "standup 7pm")
    assert (_rows(st), _live(st)) == (2, 1)


def test_a_different_unit_is_a_different_amount():
    # only an ABSENT currency word is forgiven; two stated units stay two
    # facts, and the key turns every rupee spelling into one token, so a
    # dollar row keeps a word the rupee row does not have
    st = _pair("deposit is 20000 rupees", "deposit is 20000 dollars")
    assert (_rows(st), _live(st)) == (2, 2)


def test_two_identifiers_are_two_things():
    st = _pair("invoice 1042 is due friday", "invoice 1043 is due friday")
    assert (_rows(st), _live(st)) == (2, 2)


def test_two_weekdays_are_two_appointments():
    st = _pair("call with rahul on friday", "call with rahul on monday")
    assert (_rows(st), _live(st)) == (2, 2)


def test_a_restatement_still_confirms_a_tentative_row():
    # the spelling rule must not turn a confirmation into a silent drop
    st = Store(tempfile.mkdtemp())
    st.remember("fact", "wifi password is hunter2", source="chat", trust="web")
    st.remember("fact", "wifi password is hunter2", source="chat",
                trust="owner")
    assert (_rows(st), _live(st)) == (1, 1)
    assert st.db.execute(
        "SELECT status FROM memory").fetchone()[0] == "confirmed"
