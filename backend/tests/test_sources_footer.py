"""Row 66: the Sources footer, built in code from the pages a turn read.

The three things this file holds the line on:

- an answer that read a page ends with that page's URL;
- an answer that read nothing carries no footer, and a Sources line it wrote
  itself is not kept;
- a fetch that gave nothing usable, or a page whose text never reached the
  model, is not cited.

The last one is the reason the ledger is a record of pages handed over rather
than a record of calls made: a footer that lists a page the answer did not use
is a false citation, and a false citation is worse than a missing one.
"""
import asyncio
from types import SimpleNamespace

from solus import sources, tools
from solus.config import Config


def cfg(**kw):
    base = dict(telegram_token_env="T", allowed_users=[1], providers=[])
    base.update(kw)
    return Config(**base)


class _Resp:
    def __init__(self, text="", status_code=200, url="https://a.test/one"):
        self.text, self.status_code, self.url = text, status_code, url

    def raise_for_status(self):
        pass


# --------------------------------------------------------------- the footer
def test_a_page_the_turn_read_is_in_the_footer():
    ctx = SimpleNamespace()
    sources.note(ctx, "https://a.test/prices", title="Prices", route="fetch")
    out = sources.apply("It costs 100 rupees a month.", ctx)
    assert out.startswith("It costs 100 rupees a month.")
    # the line names the page and the hour it was read (backlog 4): a URL on
    # its own dates nothing, and the same page can say another price later
    tail = out.rstrip().splitlines()[-1]
    assert tail.startswith("- https://a.test/prices (read "), out
    assert tail.endswith(")"), out
    assert "Sources:" in out


def test_an_answer_that_read_nothing_carries_no_footer():
    ctx = SimpleNamespace()
    out = sources.apply("Two and two is four.", ctx)
    assert out == "Two and two is four."


def test_a_sources_line_with_no_retrieval_behind_it_is_not_kept():
    """No page was read, so there is nothing to cite: a footer here would
    teach him to skip the footer."""
    ctx = SimpleNamespace()
    out = sources.apply("Two and two is four.\nSources: https://made.up/x", ctx)
    assert "Sources" not in out, out
    assert "made.up" not in out, out
    assert out.strip() == "Two and two is four."


def test_a_page_the_answer_did_not_use_is_not_cited():
    """The model's own Sources line narrows the list; the product only keeps
    the pages it actually read."""
    ctx = SimpleNamespace()
    sources.note(ctx, "https://a.test/one")
    sources.note(ctx, "https://b.test/two")
    out = sources.apply("One is the answer.\nSources: https://a.test/one", ctx)
    assert "a.test/one" in out, out
    assert "b.test/two" not in out, out


def test_a_declared_url_the_turn_never_read_is_dropped():
    ctx = SimpleNamespace()
    sources.note(ctx, "https://a.test/one")
    out = sources.apply(
        "Answer.\nSources: https://a.test/one https://ghost.test/x", ctx)
    assert "a.test/one" in out, out
    assert "ghost.test" not in out, out


def test_the_footer_is_written_once_however_often_it_is_applied():
    ctx = SimpleNamespace()
    sources.note(ctx, "https://a.test/one")
    once = sources.apply("Answer.", ctx)
    twice = sources.apply(once, ctx)
    assert twice == once, (once, twice)
    assert twice.count("Sources:") == 1, twice


def test_the_same_page_under_two_spellings_is_one_source():
    ctx = SimpleNamespace()
    sources.note(ctx, "https://a.test/one")
    sources.note(ctx, "https://a.test/one/")
    out = sources.apply("Answer.", ctx)
    assert out.count("a.test/one") == 1, out


# ---------------------------------------------------- what a fetch records
def test_a_fetch_that_gave_nothing_is_not_a_source(tmp_path, monkeypatch):
    good = ("<title>Prices</title><p>"
            + ("The plan costs 100 rupees a month. " * 8) + "</p>")
    empty = "<title>Shell</title><p>ok</p>"

    async def fake_get(url, timeout=40):
        return _Resp(good if "a.test" in url else empty, url=url)
    monkeypatch.setattr(tools, "_get_with_retry", fake_get)
    c = cfg(data_dir=str(tmp_path))
    ctx = SimpleNamespace(cfg=c, store=None, searches=0, fetches=0)
    app = SimpleNamespace(cfg=c)
    ok = asyncio.run(tools._web_fetch({"url": "https://a.test/one"}, ctx, app))
    bad = asyncio.run(tools._web_fetch({"url": "https://b.test/shell"},
                                       ctx, app))
    assert "Page title: Prices" in ok, ok
    assert bad.startswith("error"), bad
    assert [e.url for e in sources.ledger(ctx)] == ["https://a.test/one"]
    out = sources.apply("The plan costs 100 rupees a month.", ctx)
    assert "a.test/one" in out, out
    assert "b.test/shell" not in out, out


def test_a_research_page_the_budget_dropped_is_not_a_source(tmp_path,
                                                            monkeypatch):
    """A page the run opened and did not hand over is a result the answer
    never saw: in the evidence record, out of the footer."""
    ctx = SimpleNamespace()
    tools._fetched_add(ctx, "https://read.test/quoted", title="Quoted")
    tools._fetched_add(ctx, "https://read.test/dropped", title="Dropped",
                       quoted=False)
    assert [e.url for e in sources.ledger(ctx)] == ["https://read.test/quoted"]


# --------------------------------------------------------- through the turn
def test_the_chain_ends_the_turn_s_answer_with_the_footer(tmp_path):
    from test_fixes import make_app
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app._front_ctx = SimpleNamespace()
        sources.note(app._front_ctx, "https://a.test/prices", route="fetch")
        out = app._evidence_chain("It costs 100 rupees a month.", "the price",
                                  urls=[], searched=False,
                                  work_went_to_a_task=False, where="front")
        tail = out.rstrip().splitlines()[-1]
        assert tail.startswith("- https://a.test/prices (read "), out
    finally:
        srv.stop()


def test_a_front_turn_that_fetched_says_where_it_read_it(tmp_path,
                                                         monkeypatch):
    page = ("<title>Prices</title><p>"
            + ("The plan costs 100 rupees a month. " * 8) + "</p>")

    async def fake_get(url, timeout=40):
        return _Resp(page, url=url)
    monkeypatch.setattr(tools, "_get_with_retry", fake_get)
    script = {"front": [{"tool_calls": [("web_fetch",
                                        {"url": "https://a.test/plans"})]},
                        {"content": "The plan costs 100 rupees a month."}],
              "worker": []}
    from test_fixes import make_app
    app, srv = make_app(tmp_path, script)
    try:
        asyncio.run(app._front_turn("what does the plan cost", None, 11))
        texts = [v for k, v in app.tg.sent if k == "text"]
        assert texts, app.tg.sent
        last = texts[-1]
        assert "Sources:" in last, last
        assert "https://a.test/plans" in last, last
    finally:
        srv.stop()
