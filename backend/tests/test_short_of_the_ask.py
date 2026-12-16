"""A page that could not be read must not read as a complete comparison.

_short_of_the_ask returns "" when the cited pages list no flight the table
leaves out, and the caller reads "" as "nothing to say". A page whose text
failed to load produced no rows, so it produced no shortfall, so the table was
delivered as if it had been checked against that page. Silence read as a
positive about completeness, which is the bgjob defect in the other direction.
"""
from types import SimpleNamespace

from solus import tools


def _ctx():
    return SimpleNamespace(task_id="", store=None)


def _row(url):
    return {"flight": "AI101", "fare": 4200, "source_url": url}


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
