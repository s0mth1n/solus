"""A number spelled as a word is the same figure as its digits (12-19).

THE DEFECT, measured on af3b3c04 by the live-testing lane, in both directions:

    page:  "The engineer will come within two days."
    claim: "The engineer will come within 2 days"
        -> REFUSED: "does not carry 2"          (a true sentence refused)

    page:  "Payment is due within thirty days of the invoice date."
    claim: "Payment is due within two days of the invoice date"
        -> GROUNDED                             (a false one carried)

Both come from the same place: a number was only a number if it was written in
digits. The word rule caught sixty against ninety by accident (neither is a
stop word) and missed one/two/three entirely (they are), and figures.py read
digits only - so a spelled number was in neither comparison.

THE FIX. A spelled number with a unit beside it is read as the figure it
spells, with the value and the unit a digit gets: "two days" is 2 in days, so
it is the same figure as "2 days" and a different figure from "two weeks" or
"thirty days". The unit is what makes it a quantity; a spelled number with no
unit beside it ("one of the files") is not a figure and is left to the word
rule.
"""
import pytest

from solus import docanswer, docindex, figures
from solus.store import Store

PAGE = ("Boiler service record. The boiler service is on 3 March. "
        "The invoice total was 412.50 pounds. The engineer is called Dev. "
        "The engineer will come within two days.")


def _indexed(tmp_path, text=PAGE, name="boiler.txt"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    st = Store(str(tmp_path))
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    docindex.index_document(st, str(p), name)
    return st


# ---- the mechanism ---------------------------------------------------------

SPELLED = [
    # the spelled form, the digits, and one thing it must not equal
    ("two days", "2 days", "thirty days"),
    ("thirty days", "30 days", "two days"),
    ("twenty-five percent", "25%", "20%"),
    ("one hundred and twenty days", "120 days", "twenty days"),
    ("two million users", "2,000,000 users", "two thousand users"),
]


@pytest.mark.parametrize("spelled,digits,other", SPELLED)
def test_a_spelled_number_and_its_digits_are_one_figure(spelled, digits, other):
    """Both directions: the spelled form and the digit form are the same
    figure, and a different number stays different."""
    a, b = figures.figures(spelled), figures.figures(digits)
    assert a and b, (spelled, digits)
    assert figures.same(a[0], b[0]), (spelled, digits)
    assert figures.same(b[0], a[0]), (digits, spelled)
    c = figures.figures(other)
    assert c, other
    assert not figures.same(a[0], c[0]), (spelled, other)


def test_a_unit_is_part_of_the_figure():
    """2 days is not 2 weeks: the unit is compared, not just the value."""
    days = figures.figures("2 days")[0]
    weeks = figures.figures("two weeks")[0]
    assert days.value == weeks.value == 2
    assert days.unit == "day" and weeks.unit == "week"
    assert not figures.same(days, weeks)
    assert figures.same(days, figures.figures("two days")[0])


def test_a_spelled_number_with_no_unit_is_not_a_figure():
    """"one of the files" is not a quantity anyone is asserting, so the word
    rule keeps it rather than a figure check inventing one."""
    assert figures.figures("one of the files") == []
    assert figures.figures("two of them") == []
    assert figures.figures("the second page") == []


# ---- through the documents check ------------------------------------------

CLAIMS = [
    # the claim, whether the page carries it, what a refusal must name
    ("The engineer will come within two days", True, ""),
    ("The engineer will come within 2 days", True, ""),
    ("The engineer will come within thirty days", False, "two days"),
    ("The engineer will come within 2 weeks", False, "two days"),
]


@pytest.mark.parametrize("claim,carried,wrong", CLAIMS)
def test_the_documents_check_reads_a_spelled_number(tmp_path, claim, carried,
                                                    wrong):
    """The live-testing reproduction: the page says "two days", and both the
    sentence that writes 2 and the sentence that spells two are grounded,
    while thirty days and 2 weeks are refused with the figure the page does
    state."""
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, claim, question="when will the engineer "
                                                   "come")
    finally:
        st.close()
    assert got["grounded"] is carried, got
    if carried:
        assert got["document"] == "boiler.txt", got
    else:
        assert wrong in got["why"], got


def test_the_spelled_reader_is_what_grounds_the_digits(tmp_path, monkeypatch):
    """It bites both ways, one page each so a figure cannot be borrowed from
    another sentence: with the spelled reader taken out, "within 2 days" is
    refused again (the false refusal) and "within two days" is grounded
    against a page saying thirty (the false pass)."""
    digits_st = _indexed(tmp_path / "a", "The engineer will come within two "
                                           "days.")
    spelled_st = _indexed(tmp_path / "b", "Payment is due within thirty days "
                                           "of the invoice date.")
    digits_claim = "The engineer will come within 2 days"
    spelled_claim = "Payment is due within two days of the invoice date"
    try:
        # with the reader in place: the digits are carried, the spelled one is
        # refused against a page that says thirty
        ok = docanswer.ground(digits_st, digits_claim,
                              question="when will the engineer come")
        no = docanswer.ground(spelled_st, spelled_claim,
                              question="when is payment due")
        assert ok["grounded"] is True, ok
        assert no["grounded"] is False, no
        # take the reader out and both verdicts flip: that is the bite
        monkeypatch.setattr(figures, "_spelled_value", lambda phrase: None)
        digits = docanswer.ground(digits_st, digits_claim,
                                  question="when will the engineer come")
        spelled = docanswer.ground(spelled_st, spelled_claim,
                                   question="when is payment due")
    finally:
        digits_st.close()
        spelled_st.close()
    assert digits["grounded"] is False, digits
    assert spelled["grounded"] is True, spelled


def test_a_spelled_number_in_the_wrong_place_is_still_refused(tmp_path):
    """The page says the engineer comes within two days, not the invoice."""
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(
            st, "The invoice is due within two days of the boiler service",
            question="when is the invoice due")
    finally:
        st.close()
    assert got["grounded"] is False, got
