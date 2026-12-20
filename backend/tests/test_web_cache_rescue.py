"""Rows 65/66 (12-19): what the search chain and web_fetch do when a page or
a query repeats, when every engine comes back empty, and when a page is long
or built by a script. No network: every engine, client and GET is a fake."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from solus import search, tools
from solus.config import Config


@pytest.fixture(autouse=True)
def _fresh_run():
    """A store-less context gets its own run state (12-20), so a neighbour's
    fetches and searches cannot count here; the pops stay as a belt for the
    pre-12-20 key that a stale process might still hold."""
    from solus import runstate
    runstate._SHARED.pop(("addr", id(None)), None)
    yield
    runstate._SHARED.pop(("addr", id(None)), None)


def cfg(**kw):
    base = dict(telegram_token_env="T", allowed_users=[1], providers=[],
                web_search_chain=["keenable"])
    base.update(kw)
    return Config(**base)


def _ctx(c):
    return SimpleNamespace(cfg=c, store=None, searches=0, fetches=0)


# ------------------------------------------------------- empty != failure
class _KResp:
    status_code = 200

    def __init__(self, rows):
        self.rows = rows

    def raise_for_status(self):
        pass

    def json(self):
        return {"results": self.rows}


def _keenable_client(answers, calls):
    class FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def post(self, url, headers=None, json=None):
            calls.append(json["query"])
            return _KResp(answers.get(json["query"], []))
    return FakeClient


def test_an_empty_answer_does_not_put_the_provider_on_cooldown(monkeypatch):
    """A query nobody has written about is not a broken provider: the next,
    unrelated query must still go to it rather than skip it for 5 minutes."""
    calls = []
    monkeypatch.setattr(search.httpx, "AsyncClient", _keenable_client(
        {"pune weather": [{"title": "Pune weather", "url": "http://w",
                           "snippet": "sunny"}]}, calls))
    search._COOLDOWN.clear()
    c = cfg()
    try:
        asyncio.run(search.chain_search("zzqx obscure nothing", c))
    except search.SearchDown:
        pass
    lines, who = asyncio.run(search.chain_search("pune weather", c))
    assert who == "keenable" and lines
    assert calls == ["zzqx obscure nothing", "pune weather"]


def test_a_failing_provider_is_still_cooled(monkeypatch):
    class Boom:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def post(self, *a, **k):
            raise search.httpx.ConnectError("down")
    monkeypatch.setattr(search.httpx, "AsyncClient", Boom)
    search._COOLDOWN.clear()
    try:
        asyncio.run(search.chain_search("q", cfg()))
    except search.SearchDown:
        pass
    assert search._cool("keenable")
    search._COOLDOWN.clear()


# ------------------------------------------------- the empty-chain rescue
class _EResp:
    status_code = 200

    def __init__(self, text):
        self.text = text


def _engines(monkeypatch, answers, calls):
    """One fake HTML engine whose 'page' is the query; parse looks it up."""
    from solus import egress

    async def fake_guarded_get(url, **kw):
        q = url.split("q=", 1)[1]
        calls.append(q)
        return _EResp(q)

    def parse(text):
        import urllib.parse as up
        return list(answers.get(up.unquote_plus(text), []))
    monkeypatch.setattr(egress, "guarded_get", fake_guarded_get)
    monkeypatch.setattr(tools, "_ENGINES", [("fake", "http://e/?q={q}", parse)])
    monkeypatch.setattr(tools, "_ENGINE_DOWN", {})


def _empty_chain(monkeypatch):
    async def none(query, c):
        raise search.NoResults("keenable: empty")
    monkeypatch.setattr(search, "chain_search", none)


def _search(query, ctx):
    tools._SEARCH_CACHE.clear()
    tools._SEARCH_INFLIGHT.clear()
    return asyncio.run(tools._web_search({"query": query}, ctx, None))


def test_nothing_anywhere_is_a_weak_search_not_a_clean_one(monkeypatch):
    """Every engine answered with nothing. That search backs no answer, so it
    must count as weak for the not-found gate; a bare 'no results' was
    counted as an ok search, which left the model free to answer from
    memory with nothing marked."""
    calls = []
    _empty_chain(monkeypatch)
    _engines(monkeypatch, {}, calls)
    ctx = _ctx(cfg())
    out = _search("zzqx frobnicator 9000 launch date", ctx)
    assert tools.search_is_weak(out)
    assert ctx.search_marks == ["weak"]
    assert tools.weak_only(ctx)


def test_empty_chain_retries_once_with_a_broader_query(monkeypatch):
    calls = []
    _empty_chain(monkeypatch)
    broad = "frobnicator launch"
    _engines(monkeypatch, {broad: [
        "- Frobnicator launch event: http://f/launch - the launch is in May"]},
        calls)
    ctx = _ctx(cfg())
    out = _search('"frobnicator" launch site:example.org', ctx)
    assert "http://f/launch" in out
    # honest about which query these results answer
    assert broad in out and "no results" in out.lower()
    # one rescue, not a loop
    assert len(calls) == 2
    # judged against the original ask: these hits carry it
    assert not tools.search_is_weak(out)


def test_rescued_hits_that_miss_the_ask_are_still_weak(monkeypatch):
    calls = []
    _empty_chain(monkeypatch)
    _engines(monkeypatch, {"frobnicator launch": [
        "- Rocket launch schedule: http://r/ - next launch Friday"]}, calls)
    out = _search('"frobnicator" launch', _ctx(cfg()))
    assert tools.search_is_weak(out)


def test_the_rescue_is_not_tried_when_there_is_nothing_to_broaden(monkeypatch):
    calls = []
    _empty_chain(monkeypatch)
    _engines(monkeypatch, {}, calls)
    _search("frobnicator", _ctx(cfg()))
    assert len(calls) == 1


def test_rescue_variants():
    v = tools._rescue_query
    assert v('"frobnicator" launch site:example.org') == "frobnicator launch"
    assert v("what is the launch date of the zx9 frobnicator in india") \
        != "what is the launch date of the zx9 frobnicator in india"
    assert v("frobnicator") == ""


# ------------------------------------------------------- the fetch cache
class _FResp:
    def __init__(self, text, status=200, url=""):
        self.text, self.status_code, self.url = text, status, url


PAGE = "<title>Doc</title><p>" + ("The frobnicator ships in May. " * 20) + "</p>"


def _fetcher(monkeypatch, body=PAGE, status=200):
    calls = []

    async def fake_get(url, timeout=40):
        calls.append(url)
        await asyncio.sleep(0.01)
        return _FResp(body, status, url)
    monkeypatch.setattr(tools, "_get_with_retry", fake_get)
    tools._FETCH_CACHE.clear()
    tools._FETCH_INFLIGHT.clear()
    return calls


def test_a_page_fetched_twice_within_minutes_is_fetched_once(monkeypatch,
                                                              tmp_path):
    calls = _fetcher(monkeypatch)
    c = cfg(data_dir=str(tmp_path))
    ctx = _ctx(c)
    tools.new_untrusted_boundary()            # one turn
    a = asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    b = asyncio.run(tools._web_fetch({"url": "https://www.ex.com/doc/"},
                                     ctx, None))
    assert a == b and "frobnicator" in a
    assert calls == ["https://ex.com/doc"]
    # the repeat still counts as a read of the page for this turn
    assert ctx.fetches == 2


def test_his_next_ask_reads_the_page_fresh(monkeypatch, tmp_path):
    """'Check it again' is a new read: the cache serves repeats inside one
    ask, never a live score or fare to his next message."""
    calls = _fetcher(monkeypatch)
    c = cfg(data_dir=str(tmp_path))
    first, second = _ctx(c), _ctx(c)
    first.owner_ask, second.owner_ask = "score?", "check the score again"
    tools.new_untrusted_boundary()
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, first, None))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, first, None))
    tools.new_untrusted_boundary()            # his next message
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, second, None))
    assert len(calls) == 2


def test_the_same_words_sent_again_read_the_page_fresh(monkeypatch, tmp_path):
    """'score?' typed again three minutes later is a new message: keyed on
    the ask alone, the second answer was the first page (merge review
    12-19). The turn's id is in the key, so only the turn that read a page
    is served it."""
    calls = _fetcher(monkeypatch)
    ctx = _ctx(cfg(data_dir=str(tmp_path)))
    ctx.owner_ask = "score?"
    tools.new_untrusted_boundary()
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    assert len(calls) == 1                     # a repeat inside the turn
    tools.new_untrusted_boundary()             # the same words, a new turn
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    assert len(calls) == 2


def test_a_read_outside_any_turn_is_never_served_from_the_cache(
        monkeypatch, tmp_path):
    """An MCP or A2A client's call has no ask and no turn id: without the id
    every such caller shared one key per URL for five minutes."""
    calls = _fetcher(monkeypatch)
    ctx = _ctx(cfg(data_dir=str(tmp_path)))
    tools._BOUNDARY.set("")
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    assert len(calls) == 2


def test_concurrent_fetches_of_one_page_share_one_request(monkeypatch,
                                                         tmp_path):
    calls = _fetcher(monkeypatch)
    ctx = _ctx(cfg(data_dir=str(tmp_path)))

    async def go():
        return await asyncio.gather(
            tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None),
            tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    a, b = asyncio.run(go())
    assert a == b and len(calls) == 1


def test_the_fetch_cache_expires_and_can_be_switched_off(monkeypatch,
                                                         tmp_path):
    calls = _fetcher(monkeypatch)
    ctx = _ctx(cfg(data_dir=str(tmp_path), fetch_cache_ttl_s=0))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    assert len(calls) == 2


def test_a_failed_page_is_not_cached(monkeypatch, tmp_path):
    calls = _fetcher(monkeypatch, body="<title>x</title>", status=503)
    ctx = _ctx(cfg(data_dir=str(tmp_path)))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    asyncio.run(tools._web_fetch({"url": "https://ex.com/doc"}, ctx, None))
    assert len(calls) == 2


# ---------------------------------------------- query-aware truncation
def _long_page(answer):
    filler = "<p>" + ("Nothing to see in this paragraph at all. " * 8) + "</p>"
    return ("<title>Manual</title>" + filler * 120 + f"<p>{answer}</p>"
            + filler * 120)


def test_a_long_page_keeps_the_passage_the_question_is_about(monkeypatch,
                                                             tmp_path):
    ans = "The warranty period for the ZX9 is 24 months from purchase."
    _fetcher(monkeypatch, body=_long_page(ans))
    c = cfg(data_dir=str(tmp_path), fetch_extract_chars=6000)
    out = asyncio.run(tools._web_fetch(
        {"url": "https://ex.com/m", "focus": "ZX9 warranty period"},
        _ctx(c), SimpleNamespace(cfg=c)))
    assert ans in out
    assert len(out) < 6000 + 1500
    from solus import elide
    assert elide.MARKER_PREFIX in out          # the cut is still marked


def test_without_a_focus_the_turns_last_search_is_the_focus(monkeypatch,
                                                            tmp_path):
    ans = "The warranty period for the ZX9 is 24 months from purchase."
    _fetcher(monkeypatch, body=_long_page(ans))
    c = cfg(data_dir=str(tmp_path), fetch_extract_chars=6000)
    ctx = _ctx(c)
    ctx.search_tried = ["zx9 warranty period"]
    out = asyncio.run(tools._web_fetch({"url": "https://ex.com/m"}, ctx,
                                       SimpleNamespace(cfg=c)))
    assert ans in out


def test_focus_that_matches_nothing_keeps_head_and_tail(monkeypatch,
                                                        tmp_path):
    _fetcher(monkeypatch, body=_long_page("plain middle"))
    c = cfg(data_dir=str(tmp_path), fetch_extract_chars=6000)
    out = asyncio.run(tools._web_fetch(
        {"url": "https://ex.com/m", "focus": "qqqzzz"}, _ctx(c),
        SimpleNamespace(cfg=c)))
    assert "plain middle" not in out and "Nothing to see" in out


def test_focus_found_only_in_the_head_keeps_the_plain_cut(tmp_path):
    """A focus word that sits only in what the head keeps anyway must not
    shrink the cut to a fifth of the page."""
    from solus import elide
    text = "ZX9 manual\n" + "\n".join(f"filler line {i} " * 6
                                       for i in range(2000))
    app = SimpleNamespace(cfg=cfg(data_dir=str(tmp_path)))
    out = tools._focused_preview(text, 6000, "ZX9", app, "page")
    assert out.count(elide.MARKER_PREFIX) == 1
    assert len(out.split(elide.MARKER_PREFIX)[0]) > 4000


# ------------------------------------- a page built by a script
_ARTICLE = ("Pune's new metro line opens to the public on Monday, the "
            "operator said, with trains every eight minutes between Swargate "
            "and the civil court, and fares from ten rupees.")


def _shell(ld=None, desc=""):
    head = "<title>Metro opens</title>"
    if desc:
        head += f'<meta property="og:description" content="{desc}">'
    if ld is not None:
        head += ('<script type="application/ld+json">' + json.dumps(ld)
                 + "</script>")
    return f"<html><head>{head}</head><body><div id=root></div></body></html>"


def test_a_script_built_page_is_read_from_its_structured_data(monkeypatch,
                                                              tmp_path):
    _fetcher(monkeypatch, body=_shell(ld={"@type": "NewsArticle",
                                          "headline": "Metro opens",
                                          "articleBody": _ARTICLE}))
    out = asyncio.run(tools._web_fetch({"url": "https://news.ex/metro"},
                                       _ctx(cfg(data_dir=str(tmp_path))),
                                       None))
    assert not out.startswith("error")
    assert "trains every eight minutes" in out
    assert "structured data" in out          # it says where the text came from


def test_structured_data_inside_a_graph_list_is_found():
    from solus import webread
    html = _shell(ld={"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage"}, {"@type": "Article", "articleBody": _ARTICLE}]})
    text, kind = webread.structured_text(html)
    assert "civil court" in text and kind == "structured_data"


def test_a_shell_with_only_a_short_description_is_still_unreadable(
        monkeypatch, tmp_path):
    _fetcher(monkeypatch, body=_shell(desc="Metro opens Monday."))
    out = asyncio.run(tools._web_fetch({"url": "https://news.ex/metro"},
                                       _ctx(cfg(data_dir=str(tmp_path))),
                                       None))
    assert out.startswith("error") and "no readable text" in out


def test_research_reader_falls_back_to_structured_data_too(monkeypatch):
    """trafilatura reads JSON-LD itself; the stdlib path (a box without the
    package, which webread promises to serve) did not."""
    import sys
    from solus import webread
    monkeypatch.setitem(sys.modules, "trafilatura", None)
    title, text, how = webread.extract_readable(
        _shell(ld={"@type": "NewsArticle", "articleBody": _ARTICLE}),
        "https://news.ex/metro")
    assert "civil court" in text and how == "structured_data"
