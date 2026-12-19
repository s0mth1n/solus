"""One question, three answers: "is this the same figure?" (12-19).

Three places asked it, each in its own way, and each got a different answer:

  * lookup._figures reduced numbers to bare digits, so "1.5 million" and
    "15 million" were the same figure there, and "1,299" and "1299" were two.
  * agent._claims collected only figures of 3+ digits or with a decimal.
  * agent._absent_from compared digit strings, so "1299.00" in an answer
    against a document printing "1,299" was reported absent.

figures.py answers it properly - by value and unit, notation-insensitive - and
is what the documents check and the web check already use. The two comparisons
that could be wrong about a value are pointed at it here. The third (which
figures are worth checking at all) is a policy, and it is pinned below so it
reads as a decision rather than an oversight.
"""
import pytest

from solus import agent, figures, lookup


# ---- lookup: is this figure the user's own? --------------------------------

USER = [
    # the sentence, what he said, whether it is covered
    ("the budget is 1.5 million", "his budget is 15 million", False),
    ("the budget is 1.5 million", "his budget is 1.5 million", True),
    ("the deposit is 1,299", "put down 1299 on it", True),
    ("the fee is 12 percent", "the fee is 12%", True),
    ("the flight leaves at 412.50", "412.5 each way", True),
    ("the fee is 900", "the fee is 412.50", False),
]


@pytest.mark.parametrize("sentence,said,covered", USER)
def test_a_figure_is_the_users_figure_by_value(sentence, said, covered):
    assert lookup.from_user(sentence, said) is covered, (sentence, said)


def test_no_figure_at_all_is_not_covered():
    assert lookup.from_user("it will arrive tomorrow", "the fee is 900") is False
    assert lookup.from_user("the fee is 900", "") is False


# ---- agent: is this figure in what the worker read? ------------------------

def test_the_same_figure_in_another_notation_is_not_absent():
    """The defect: 1299.00 against a document printing 1,299."""
    assert agent._absent_from("the total was 1299.00",
                              "Invoice. Total: 1,299") == []
    assert agent._absent_from("the total was 1,299",
                              "Invoice. Total: 1299.00") == []


def test_a_figure_the_document_does_not_state_is_still_absent():
    assert agent._absent_from("the total was 1299.00",
                              "Invoice. Total: 1,500") == ["1299.00"]


def test_a_clock_time_is_not_a_figure_and_keeps_the_string_rules():
    src = "Departs 08:15, arrives 10:05."
    assert agent._absent_from("arrives 08:15", src) == []
    assert agent._absent_from("arrives 09:47", src) == ["9:47"]


# ---- the policy, pinned ----------------------------------------------------

def test_a_small_number_with_a_unit_is_a_figure_and_a_bare_one_is_not():
    """"9 users" against a source saying 5 was invisible before. A bare 1-2
    digit number stays out on purpose: "2 options" is the answer's own
    structure as often as it is a figure from the source."""
    assert agent._claims("there are 2 options") == []
    assert agent._claims("9 users") == ["9"]
    assert agent._claims("up 12%") == ["12"]
    assert agent._claims("it takes 3 days") == ["3"]
    assert agent._claims("the fare was 1299") == ["1299"]
    assert agent._claims("the rate was 12.5%") == ["12.5"]


# ---- it bites --------------------------------------------------------------

def test_the_lookup_comparison_is_what_separates_1_5_from_15(monkeypatch):
    """Take the value comparison out and the old digit-set answer comes back:
    1.5 million is covered by 15 million."""
    monkeypatch.setattr(figures, "missing", lambda claim, src: [])
    assert lookup.from_user("the budget is 1.5 million",
                            "his budget is 15 million") is True


def test_the_absent_comparison_is_what_clears_1299_00(monkeypatch):
    """Take it out and the string answer comes back: 1299.00 is absent from a
    document that says 1,500."""
    monkeypatch.setattr(figures, "missing", lambda claim, src: [])
    assert agent._absent_from("the total was 1299.00",
                              "Invoice. Total: 1,500") == []
