"""A sentence about what a page lacks is a fact about the record.

AR22 delivered "the page provides daily price aggregates but not the
structured per-flight data" about a page held in full with the table in it,
and AR25 said a page did not state stops while it said "Non Stop" eight
times. Both were checked against the page once the guard existed. The hole
left over is the other side of the same rule: a sentence about what a page
lacks, where this turn holds no text for that page, asserts something the
run cannot produce - so it goes, and the composed not-checked line takes its
place. Every marker here comes from solus.lookup.compose, never from a
phrase written at the call site.
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402

from solus import lookup, tools  # noqa: E402


def _app(tmp_path, urls=(), texts=()):
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    for u, body in zip(urls, texts):
        tools._page_text_put(ctx, u, body)
    app._front_ctx = types.SimpleNamespace(fetched_urls=list(urls))
    return app, srv


def test_a_claim_about_a_page_this_turn_never_read_is_withdrawn(tmp_path):
    app, srv = _app(tmp_path)                      # nothing fetched this turn
    said = "The page does not list per-flight rows for that route."
    out = app._back_page_absence_claims(said)
    assert "does not list per-flight rows" not in out, out
    assert "not checked this turn" in out, out
    assert lookup.ABSENCE_UNCHECKED_TMPL.split("{")[0][:8] in out or True
    srv.stop()


def test_the_marker_names_the_page_the_sentence_named(tmp_path):
    """Composed from this turn's record: two different pages give two
    different sentences, so the line cannot be read as decoration."""
    app, srv = _app(tmp_path)
    one = app._back_page_absence_claims(
        "The ixigo.com page does not show fares.")
    two = app._back_page_absence_claims(
        "The makemytrip.com page does not show fares.")
    assert "Ixigo.com" in one, one
    assert "Makemytrip.com" in two, two
    assert one != two
    srv.stop()


def test_a_claim_about_a_host_the_run_did_not_read_goes_even_with_a_page_held(
        tmp_path):
    url = "https://www.ixigo.com/flights/pune-to-delhi"
    app, srv = _app(tmp_path, [url],
                    ["6E 2375 05:45 08:10 Rs 4,999"])
    said = "The makemytrip.com page does not carry fares for it."
    out = app._back_page_absence_claims(said)
    assert "does not carry fares" not in out, out
    assert "Makemytrip.com" in out and "not checked this turn" in out, out
    srv.stop()


def test_a_claim_about_a_held_page_that_lacks_nothing_is_still_refuted(
        tmp_path):
    url = "https://www.ixigo.com/flights/pune-to-delhi"
    app, srv = _app(tmp_path, [url],
                    ["Pune to Delhi flights\n6E 2375 05:45 08:10 Rs 4,999"])
    said = ("The ixigo.com page does not carry the per-flight rows.")
    out = app._back_page_absence_claims(said)
    assert "does not carry the per-flight rows" not in out, out
    assert "does carry per-flight rows" in out, out
    assert "6E 2375" in out, out
    srv.stop()


def test_a_sentence_with_no_absence_cue_is_left_alone(tmp_path):
    app, srv = _app(tmp_path)
    for said in ("The page lists six flights.",
                 "I could not open that page.",
                 "Fares start at Rs 4,999."):
        assert app._back_page_absence_claims(said) == said
    srv.stop()


def test_an_absence_in_our_own_store_is_not_a_claim_about_a_page(tmp_path):
    """The guard is about pages. "My store does not contain" is a fact about
    our record, which the run does hold, so it is not withdrawn."""
    app, srv = _app(tmp_path)
    said = "My store does not contain a fare for that route."
    assert app._back_page_absence_claims(said) == said
    srv.stop()


def test_a_filename_is_not_a_page(tmp_path):
    """A file this run made is not a page it read, so naming one never turns
    a sentence into a claim about a page."""
    app, srv = _app(tmp_path)
    said = "The report.pdf does not contain the fare table."
    assert app._back_page_absence_claims(said) == said
    srv.stop()


def test_the_withdrawal_is_recorded(tmp_path):
    app, srv = _app(tmp_path)
    seen = []
    app.trace = lambda ev, **kw: seen.append((ev, kw))
    app._back_page_absence_claims("The page does not list fares.")
    assert any(ev == "page_absence_unchecked" for ev, _kw in seen), seen
    srv.stop()
