"""A word ending in "rs" before a number is not rupees (12-19).

THE DEFECT: `_BEFORE` carried the alternative `Rs\\.?` under `re.I`, so it
matched the tail of any word ending in "rs" - dollars, hours, years - and the
number after it became a rupee figure:

    figures.figures("for 4 hours 100")  ->  [('rs 100', 'cur', 100, {'inr'})]

The figure's own text came back as "rs 100", which was the tell. A wrong unit
attached silently is the failure the figure check exists to prevent: a true
sentence is then refused ("does not carry rs 100 (it says $100)"), and a rupee
figure can satisfy a dollar one when the digits happen to agree.

THE FIX: "Rs" has to stand alone - a boundary on both sides - so it is a
currency rather than the end of an ordinary word. "Rs 500", "Rs. 500", "₹500"
and "100 rupees" all still read as INR.
"""
import re

import pytest

from stick import docanswer, docindex, figures
from stick.store import Store

PAGE = "The boiler service record. The fee is $100."


def _indexed(tmp_path, text=PAGE, name="fee.txt"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    st = Store(str(tmp_path))
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    docindex.index_document(st, str(p), name)
    return st


# ---- the mechanism ---------------------------------------------------------

NOT_A_CURRENCY = [
    "US dollars 100",
    "for 4 hours 100",
    "over 2 years 500 units",
    "within 3 years 500 copies",
]


@pytest.mark.parametrize("text", NOT_A_CURRENCY)
def test_a_word_ending_in_rs_does_not_make_rupees(text):
    got = figures.figures(text)
    assert got, text
    assert not any(f.kind == "cur" for f in got), (text, got)


@pytest.mark.parametrize("text,code", [
    ("Rs 500", "inr"),
    ("Rs. 500", "inr"),
    ("₹500", "inr"),
    ("100 rupees", "inr"),
    ("$100", "usd"),
])
def test_a_currency_still_reads_as_one(text, code):
    got = figures.figures(text)
    assert got, text
    assert code in got[0].codes, (text, got)


# ---- through the documents check ------------------------------------------

def test_a_rupee_claim_against_a_dollar_page_is_refused(tmp_path):
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, "The fee is Rs 100", question="the fee")
        ok = docanswer.ground(st, "The fee is $100", question="the fee")
    finally:
        st.close()
    assert got["grounded"] is False, got
    assert ok["grounded"] is True, ok


def test_a_hour_claim_is_not_a_rupee_claim(tmp_path):
    """The defect end to end: "4 hours 100" used to make 100 rupees, so a
    sentence about dollars was refused for the wrong reason."""
    st = _indexed(tmp_path, "The fee is $100 and the wait is 4 hours 100 "
                            "minutes.")
    try:
        got = docanswer.ground(st, "The fee is $100", question="the fee")
    finally:
        st.close()
    assert got["grounded"] is True, got


def test_the_boundary_is_what_makes_it_a_currency(tmp_path, monkeypatch):
    """It bites: put the bare alternative back and "for 4 hours 100" makes
    100 rupees again."""
    loose = re.compile(
        r"(?:R\$|US\$|A\$|C\$|S\$|HK\$|NZ\$|Rs\.?|"
        r"[$€£₹¥₩₽₺₴฿]|"
        r"\b(usd|eur|gbp|inr|jpy|cny|rub|krw|try|brl|aud|cad|sgd|hkd|nzd|"
        r"chf|sek|nok|dkk|zar|aed|sar|mxn|php|idr|myr|thb|vnd|pln|czk|ils|"
        r"egp|ngn|kes|bdt|pkr|lkr|npr|uah))\s*$", re.I)
    monkeypatch.setattr(figures, "_BEFORE", loose)
    got = figures.figures("for 4 hours 100")
    assert any(f.kind == "cur" and "inr" in f.codes for f in got), got
