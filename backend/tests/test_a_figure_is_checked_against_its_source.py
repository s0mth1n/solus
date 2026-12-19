"""A claim's figure is checked against the figure the page states (12-19).

THE DEFECT, measured on main 973f876a. research.check flags a claim that
rests on a single page, but the figure was never part of the check:
docanswer.words() keeps letters only, so

    claim:  "the Pixel 9 costs 1299 dollars"
    page:   "The Pixel 9 costs 799 dollars at launch."

reduce to the same word set {pixel, costs, dollars}. The claim came back
carried, flagged as resting on one page, and never refused - a price the page
does not state, passed through with a warning about how many pages said it.
tools._web_research prints that block to the model as the claim check.

THE FIX. A claim's figures are compared with the figures of the pages that
carry it, by value and unit rather than by spelling (solus/figures.py), and a
figure no cited page states refuses the claim with both numbers named.

SHAPES COVERED, each a case below: a currency by symbol ($) and by code
(USD, INR), thousands separators in the US (1,299), Indian (1,29,999) and
European (1.299,50) forms, a range ($1,299-$1,499, 799 to 899), a percentage
(12.5 percent / 12.5%), a date (December 19, 2026 / 2026-12-19 / 19 Dec
2026), and a magnitude (1.5 million / 1,500,000).

WHAT IT CANNOT SEE: a page that states the same value for a different thing.
"1299" in the claim is satisfied by 1299 anywhere in the page's excerpts, so
this is a check that the number is stated, not that it means the same.
"""
import asyncio
import types

import pytest

from solus import figures, research


def _brief(pages):
    """pages: [(sid, url, text), ...] as a Brief the check can read."""
    b = research.Brief(question="q")
    for sid, url, text in pages:
        b.sources.append(research.Source(sid=sid, url=url, ok=True))
        b.excerpts.append(research.Excerpt(sid=sid, url=url, text=text))
    return b


PAGE_799 = [("S1", "https://a.example/x",
             "The Pixel 9 costs 799 dollars at launch.")]
PAGE_1299 = [("S1", "https://a.example/x", "The Pixel 9 costs $1,299 today.")]


def test_a_price_the_page_does_not_state_is_refused_not_carried():
    """The defect. The page says 799; the claim says 1299 dollars."""
    got = research.check(_brief(PAGE_799), ["the Pixel 9 costs 1299 dollars"])
    assert not got["grounded"], got
    row = got["refused"][0]
    assert "1299 dollars" in row["why"], row
    assert "799 dollars" in row["why"], row
    said = research.render_claims(got)
    assert "not in the pages read" in said, said
    assert "carried" not in said, said


def test_a_bare_figure_claim_is_checked_too():
    """The claim need not be a sentence: "1299 dollars" on its own."""
    got = research.check(_brief(PAGE_799), ["1299 dollars"])
    assert not got["grounded"], got
    assert "799 dollars" in got["refused"][0]["why"], got
    ok = research.check(_brief(PAGE_1299), ["1299 dollars"])
    assert ok["grounded"], ok


def test_the_figure_is_read_as_a_value_and_a_unit():
    """The mechanism on its own: parse, compare, and name what is missing."""
    assert figures.same(figures.figures("USD 1,299")[0],
                        figures.figures("$1,299")[0])
    assert figures.same(figures.figures("1299 dollars")[0],
                        figures.figures("$1,299")[0])
    assert not figures.same(figures.figures("1299 dollars")[0],
                            figures.figures("799 dollars")[0])
    assert not figures.same(figures.figures("$1,299")[0],
                            figures.figures("EUR 1,299")[0])
    assert not figures.same(figures.figures("12%")[0],
                            figures.figures("12 dollars")[0])
    gone = figures.missing(figures.figures("1299 dollars"),
                           figures.figures("The Pixel 9 costs 799 dollars."))
    assert [f.text for f in gone] == ["1299 dollars"], gone


NOTATIONS = [
    # (claim, the page, what the page wrote)
    ("the phone costs USD 1,299", "The phone costs $1,299 today.", "$1,299"),
    ("the phone costs $1299", "The phone costs $1,299 today.", "$1,299"),
    ("the phone costs 1299 dollars", "The phone costs USD 1299 today.",
     "USD 1299"),
    ("the phone costs ₹1,29,999", "The phone costs INR 129999 in India.",
     "INR 129999"),
    ("the phone costs €1.299,50", "The phone costs EUR 1299.50 in Europe.",
     "EUR 1299.50"),
    ("the phone costs between $1,299 and $1,499",
     "The phone costs between $1,299 to $1,499 today.", "$1,299"),
    ("it sells for 799 to 899", "It sells for 799-899 today.", "799"),
    ("about 12.5 percent of users upgrade",
     "About 12.5% of users upgrade yearly.", "12.5%"),
    ("it ships on December 19, 2026", "It ships on 2026-12-19.", "2026-12-19"),
    ("it ships on 19 December 2026", "It ships on Dec 19, 2026.", "Dec 19, 2026"),
    ("it has 1.5 million users", "It has 1,500,000 users.", "1,500,000"),
    ("it has 1.5m users", "It has 1.5 million users.", "1.5 million"),
]


@pytest.mark.parametrize("claim,page,wrote", NOTATIONS)
def test_the_same_figure_in_another_notation_is_not_refused(claim, page, wrote):
    """The check must not fire when the page states the same number written
    its own way: a symbol for a code, a separator, a range, a percent sign,
    an ISO date, a magnitude."""
    got = research.check(_brief([("S1", "https://a.example/x", page)]),
                         [claim])
    assert got["grounded"], (claim, page, got["refused"])
    pairs = got["grounded"][0]["figures"]
    assert pairs, got["grounded"][0]
    assert any(wrote in p["source"] for p in pairs), pairs
    assert "figures:" in research.render_claims(got)


MISMATCHES = [
    ("the Pixel 9 costs 1299 dollars",
     "The Pixel 9 costs 799 dollars at launch.", "799 dollars"),
    ("about 12.5 percent of users upgrade",
     "About 15% of users upgrade yearly.", "15%"),
    ("it ships on December 19, 2026", "It ships on 2026-12-20.", "2026-12-20"),
    ("the phone costs between $1,299 and $1,499",
     "The phone costs between $1,299 and $1,599 today.", "$1,599"),
    ("the phone costs €1,299", "The phone costs $1,299 today.", "$1,299"),
    ("it has 1.5 million users", "It has 150,000 users.", "150,000"),
]


@pytest.mark.parametrize("claim,page,wrote", MISMATCHES)
def test_a_figure_the_page_states_differently_refuses_the_claim(claim, page,
                                                                wrote):
    got = research.check(_brief([("S1", "https://a.example/x", page)]),
                         [claim])
    assert not got["grounded"], got
    row = got["refused"][0]
    assert row["mismatched"], row
    assert wrote in row["why"], row


def test_the_tool_hands_the_refusal_to_the_model(tmp_path, monkeypatch):
    """The path, not the function: tools._web_research must print the refusal
    where it used to print a carried claim."""
    from solus import tools
    from test_core import make_app

    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    canned = _brief(PAGE_799)
    canned.question = "what does the Pixel 9 cost"

    async def fake_research(question, cfg, **kw):
        return canned

    monkeypatch.setattr(research, "research", fake_research)
    ctx = types.SimpleNamespace(cfg=app.cfg, is_worker=False, task_id=None,
                                store=app.store)
    body = asyncio.run(asyncio.wait_for(tools._web_research(
        {"question": "what does the Pixel 9 cost",
         "claims": ["the Pixel 9 costs 1299 dollars"]}, ctx, app),
        timeout=30))
    assert "CLAIM CHECK" in body, body
    assert "not in the pages read" in body, body
    assert "1299 dollars" in body and "799 dollars" in body, body
    assert "carried" not in body, body
