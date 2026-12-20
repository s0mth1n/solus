"""A refusal hints the figure it is actually about (12-19).

THE DEFECT, measured on main 72e472dc: a refused claim was explained with a
figure from somewhere else on the page, and the same token was listed twice.

    I cannot find this in your files: The boiler service is on 03/03
    (the closest passage (boiler.txt page 1) does not carry 03 (it says two
    days), 03 (it says two days))

Three faults in one parenthesis: "two days" is the engineer's visit, offered
as what the page says about the boiler's service date; the token is listed
twice; and the same wrong hint is repeated for both copies.

WHY IT MATTERS: the bare refusal is honest. A hint is only worth having when
it points at the page's version of THIS figure - a hint that names a different
one costs him a look at the wrong number and makes the check look confused.

WHAT IS DONE HERE: the hint is drawn only from a figure of the same kind and
the same unit (a date against the page's dates, "2 days" against its
durations), and each missing figure is named once.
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

def test_a_page_with_no_figure_of_that_kind_gives_no_hint():
    """A bare number has no page figure to point at: the page's numbers are a
    date, money and a duration, none of them the same kind of figure."""
    claim = figures.figures("the boiler service is on the 17th")[0]
    page = figures.figures(PAGE)
    assert figures.nearest(claim, page) is None


def test_a_figure_of_the_same_unit_still_gets_a_hint():
    claim = figures.figures("within 5 days")[0]
    page = figures.figures(PAGE)
    near = figures.nearest(claim, page)
    assert near is not None and near.unit == "day", near
    assert "two days" in near.text, near


def test_a_different_kind_is_not_a_hint():
    """A DATE is not answered with the page's duration, which is the defect
    this PR was written for: "does not carry 03 (it says two days)" sent him
    to check the engineer's visit for a claim about the boiler's service date.

    Two durations in different units are a different matter and they keep the
    hint: "within 2 weeks" against a page that says "two days" is a claim
    about the page's own span, and naming it is the useful sentence - see
    test_a_spelled_number_is_the_same_figure.py, which has held that contract
    since the check was written. The first version of this test refused the
    duration case too, and it was wrong: it generalised the fault from
    different KIND to different unit."""
    claim = figures.figures("the service is on 03/03")[0]
    page = figures.figures(PAGE)
    assert figures.nearest(claim, page) is None


# ---- through the documents check ------------------------------------------

def test_the_refusal_names_the_token_once_and_hints_nothing_wrong(tmp_path):
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, "The boiler service is on 03/03",
                               question="the boiler service")
    finally:
        st.close()
    assert got["grounded"] is False, got
    why = got["why"]
    assert "does not carry" in why, why
    assert "it says" not in why, why          # no hint at a different figure
    assert why.count("03") == 1, why          # named once, not twice


def test_the_money_hint_survives(tmp_path):
    """The case the issue calls correct: a money claim against the page's
    money names the right figure, and must keep doing so."""
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, "The invoice total was 900 pounds",
                               question="the invoice total")
    finally:
        st.close()
    assert got["grounded"] is False, got
    assert "900 pounds" in got["why"], got
    assert "412.50 pounds" in got["why"], got


def test_the_same_figure_twice_is_named_once(tmp_path):
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(
            st, "The invoice total was 900 pounds and the deposit was 900 "
                "pounds", question="the invoice total")
    finally:
        st.close()
    assert got["grounded"] is False, got
    assert got["why"].count("900 pounds") == 1, got["why"]


def test_the_unit_is_what_makes_the_hint_right(tmp_path, monkeypatch):
    """It bites: put the kind-only nearest back and the boiler claim is
    pointed at the engineer's two days again."""
    def kind_only(fig, src_figs):
        pool = [g for g in src_figs if g.kind == fig.kind]
        if not pool:
            return None
        if fig.kind == "date" or fig.value is None:
            return pool[0]
        return min(pool, key=lambda g: abs((g.value or 0) - fig.value))

    st = _indexed(tmp_path)
    try:
        monkeypatch.setattr(figures, "nearest", kind_only)
        got = docanswer.ground(st, "The boiler service is on the 17th",
                               question="the boiler service")
    finally:
        st.close()
    assert "it says" in got["why"], got
