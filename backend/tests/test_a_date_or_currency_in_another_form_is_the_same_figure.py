"""A date with no year, and a currency named in a longer form (12-19).

THE DEFECT, from live testing's table on #118 - true sentences refused against
a page that says the same thing:

    page "3 March"   claim "03/03"            -> refused
    page "pounds"    claim "pounds sterling"  -> refused

Both are the same question the figure check asks everywhere else - is this the
same figure - in two shapes figures.py did not read:

  * the slash date form required a year, so "03/03" was no figure at all and
    the only thing left was the word "march", which a page writing 03/03 does
    not carry;
  * the currency word was read only up to its first word, so "pounds sterling"
    became the figure "pounds" plus a leftover word "sterling" the page had to
    carry.

Both are read now, in both directions, and both keep their guards: "1/2 cup"
is a fraction and not a date, and "pounds sterling" against "euros" is still a
mismatch.
"""
import re

import pytest

from solus import docanswer, docindex, figures
from solus.store import Store

PAGE = ("Boiler service record. The boiler service is on 3 March. "
        "The invoice total was 412.50 pounds. The engineer is called Dev.")


def _indexed(tmp_path, text=PAGE, name="boiler.txt"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    st = Store(str(tmp_path))
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    docindex.index_document(st, str(p), name)
    return st


# ---- the mechanism ---------------------------------------------------------

DATES = [
    # the short form, the page's form, and one it must not equal
    ("03/03", "3 March", "04/03"),
    ("3/3", "3 March", "4/3"),
    ("03/03", "3 March 2026", "03/04"),
    ("19/12", "19 December", "12/11"),
]


@pytest.mark.parametrize("short,long,other", DATES)
def test_a_date_with_no_year_is_the_same_date(short, long, other):
    a, b = figures.figures(short), figures.figures(long)
    assert a and b, (short, long)
    assert figures.same(a[0], b[0]), (short, long)
    assert figures.same(b[0], a[0]), (long, short)
    c = figures.figures(other)
    assert c, other
    assert not figures.same(a[0], c[0]), (short, other)


def test_a_fraction_is_not_a_date():
    """1/2 cup is a fraction. Without the guard every fraction in a recipe
    becomes the second of March."""
    assert all(f.kind != "date" for f in figures.figures("1/2 cup of sugar"))
    assert all(f.kind != "date" for f in figures.figures("3/4 mile to the shop"))


def test_a_currency_named_in_a_longer_form_is_the_same_currency():
    a = figures.figures("412.50 pounds sterling")[0]
    assert figures.same(a, figures.figures("412.50 pounds")[0])
    assert figures.same(a, figures.figures("£412.50")[0])
    assert not figures.same(a, figures.figures("412.50 euros")[0])


# ---- through the documents check ------------------------------------------

CLAIMS = [
    ("The boiler service is on 03/03", True, ""),
    ("The invoice total was 412.50 pounds sterling", True, ""),
    ("The boiler service is on 04/03", False, "3 March"),
    ("The invoice total was 412.50 euros", False, "412.50 pounds"),
]


@pytest.mark.parametrize("claim,carried,wrong", CLAIMS)
def test_the_documents_check_reads_both_forms(tmp_path, claim, carried, wrong):
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, claim, question="boiler service invoice "
                                                   "total")
    finally:
        st.close()
    assert got["grounded"] is carried, got
    if not carried:
        assert wrong in got["why"], got


def test_the_two_readers_are_what_ground_the_claims(tmp_path, monkeypatch):
    """It bites: with the no-year date form and the currency qualifier taken
    out, both true sentences are refused again."""
    st = _indexed(tmp_path)
    try:
        ok_date = docanswer.ground(st, "The boiler service is on 03/03",
                                   question="boiler service")
        ok_cur = docanswer.ground(
            st, "The invoice total was 412.50 pounds sterling",
            question="invoice total")
        assert ok_date["grounded"] is True, ok_date
        assert ok_cur["grounded"] is True, ok_cur
        monkeypatch.setattr(figures, "_DATE_PATS",
                            tuple(p for p in figures._DATE_PATS
                                  if p[0] != "dm"))
        monkeypatch.setattr(figures, "_AFTER_CUR", re.compile(
            r"^\s*(?:(us|canadian|australian|singapore|hong\s+kong|"
            r"new\s+zealand|indian|british)\s+)?"
            r"(dollars?|rupees?|euros?|pounds?|yen|yuan|won|rubles?|roubles?|"
            r"francs?|dirhams?|riyals?|pesos?|ringgit|baht|dong|zloty|"
            r"shekels?)\b", re.I))
        gone_date = docanswer.ground(st, "The boiler service is on 03/03",
                                     question="boiler service")
        gone_cur = docanswer.ground(
            st, "The invoice total was 412.50 pounds sterling",
            question="invoice total")
    finally:
        st.close()
    assert gone_date["grounded"] is False, gone_date
    assert gone_cur["grounded"] is False, gone_cur
