"""A page the run cannot read must not read as a page with nothing to add.

Both notes below return "" when the pages add nothing the table leaves out, and
"" is what the document prints as silence. _page_text_get answers ("", "")
rather than raising when the run does not hold a page's text, so the check did
not happen and nothing said so: silence read as a positive about completeness.
Each note keeps its quiet direction pinned too - a page that was read and holds
nothing extra must stay quiet, or the sentence would print on every table.
"""
from types import SimpleNamespace

from stick import tools


def _ctx():
    return SimpleNamespace(task_id="", store=None)


class Row(dict):
    __getattr__ = dict.get


def _row(url):
    return {"flight": "AI101", "fare": 4200, "source_url": url}


# ---- _short_of_the_ask ----------------------------------------------------

def test_an_unreadable_page_is_reported_not_silent(monkeypatch):
    def _boom(ctx, url):
        raise OSError("page fetch failed")
    monkeypatch.setattr(tools, "_page_text_get", _boom)
    out = tools._short_of_the_ask([_row("https://example.test/a")], _ctx(),
                                  ["morning flights"])
    assert out.startswith("error:")
    assert "couldn't read" in out
    assert "https://example.test/a" in out
    assert "not the same as a complete comparison" in out


def test_a_page_with_nothing_missing_stays_quiet(monkeypatch):
    monkeypatch.setattr(tools, "_page_text_get",
                        lambda ctx, url: ("sha", "no flights on this page"))
    out = tools._short_of_the_ask([_row("https://example.test/a")], _ctx(),
                                  ["morning flights"])
    assert out == ""


# ---- _missing_flights_note ------------------------------------------------

def test_missing_flights_note_says_when_it_could_not_look():
    acc = [Row(flight="AI101", fare=4200, source_url="https://example.test/a")]
    note = tools._missing_flights_note(acc, _ctx())
    assert "could not check" in note
    assert "https://example.test/a" in note
    assert "not known to carry everything" in note


def test_missing_flights_note_stays_quiet_when_the_page_was_read(monkeypatch):
    """The quiet direction: a page that was read and lists only the flight the
    table already carries must produce no sentence. Without this the loud one
    could print on every table and nothing would notice."""
    monkeypatch.setattr(tools, "_page_text_get",
                        lambda ctx, url: ("sha", "AI101 dep 07:10 fare Rs 4200"))
    acc = [Row(flight="AI101", fare=4200, source_url="https://example.test/a")]
    assert tools._missing_flights_note(acc, _ctx()) == ""
