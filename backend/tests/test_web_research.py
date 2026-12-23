"""Web research: a fetch that reads, a failure that says so, a result that
carries the URLs it actually used.

Ported loop: gpt-researcher (Apache-2.0). Extraction: trafilatura
(Apache-2.0), with the stdlib Readability port (mozilla/readability,
Apache-2.0) behind it. Nothing here touches the network: every response is
handed in, so a test states exactly what the page said.
"""

import asyncio
import json

import httpx
import pytest

from stick import research, tools, webread
from stick.config import Config
from stick.store import Store


def run(c):
    return asyncio.run(c)


def cfg(**kw):
    base = dict(telegram_token_env="T", allowed_users=[1], providers=[])
    base.update(kw)
    return Config(**base)


ARTICLE = """<html><head><title>NIM free tier limits</title></head><body>
<nav><a href="/">Home</a> <a href="/pricing">Pricing</a>
<a href="/docs">Docs</a></nav>
<div class="cookie-banner">This site keeps small files on your device to
remember your settings. Accept all to continue.</div>
<article>
<h1>NIM free tier limits</h1>
<p>The NIM free tier allows 40 requests per minute per account. The window
resets every sixty seconds, and a caller that exceeds it gets HTTP 429 until
the next window opens. Nothing else is throttled on the free plan.</p>
<p>Requests per day are not capped on the free tier. Only the per-minute
window is enforced, and each API key is metered separately from the others,
so a second key is a second budget. That is why a second account is worth
having: the two keys never share a window.</p>
</article>
<footer>Copyright 2026 Example Corp. All rights reserved. Privacy notice.</footer>
</body></html>"""


def _public_dns(monkeypatch):
    """Every invented .test name answers one public address. The fetch path
    resolves once, judges that answer and pins it, so a name that does not
    resolve is refused before a mocked client is ever reached."""
    import socket
    real = socket.getaddrinfo

    def fake_dns(host, port=None, *a, **kw):
        if (host or "").endswith(".test"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     ("93.184.216.34", port or 0))]
        return real(host, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)


def _mock_get(monkeypatch, table):
    """table: url-substring -> (status, body) | Exception

    The names in the table are invented, so the resolver is stubbed too: the
    fetch path resolves once and pins the answer it judged (stick/egress.py),
    and a name that does not resolve is refused before the mocked client is
    ever reached. A public address for every invented name keeps the test on
    the thing it is about - what the page is turned into.
    """
    _public_dns(monkeypatch)
    seen = []

    async def get(self, url, **kw):
        seen.append(url)
        for key, val in table.items():
            if key in url:
                if isinstance(val, Exception):
                    raise val
                return httpx.Response(val[0], text=val[1])
        raise httpx.ConnectTimeout("no route")

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return seen


# ------------------------------------------------------------ the fetch

def test_fetch_that_succeeds_returns_the_article_not_the_chrome(monkeypatch):
    _mock_get(monkeypatch, {"limits.test": (200, ARTICLE)})
    page = run(webread.read_page("https://limits.test/nim"))
    assert page.ok and page.status == 200
    assert page.title == "NIM free tier limits"
    assert page.extractor in ("trafilatura", "readability")
    assert "40 requests per minute" in page.text
    assert "second key is a second budget" in page.text
    # the chrome the page wrapped it in is gone
    assert "Accept all" not in page.text
    assert "Copyright 2026 Example Corp" not in page.text
    assert "Pricing" not in page.text
    assert page.chars == len(page.text)


def test_fetch_that_404s_says_so_and_carries_no_text(monkeypatch):
    _mock_get(monkeypatch, {"gone.test": (404, "<html><body>Not Found"
                                               "</body></html>")})
    page = run(webread.read_page("https://gone.test/missing"))
    assert not page.ok and page.status == 404
    assert page.text == ""
    assert "HTTP 404" in page.reason and "not there" in page.reason


def test_blocked_page_is_a_wall_not_content(monkeypatch):
    wall = ("<html><head><title>Just a moment...</title></head><body>"
            "<p>Checking your browser before accessing the site.</p>"
            "</body></html>")
    _mock_get(monkeypatch, {"wall.test": (200, wall)})
    page = run(webread.read_page("https://wall.test/article"))
    assert not page.ok
    assert page.text == ""
    assert "wall" in page.reason


def test_refused_request_is_reported_with_its_status(monkeypatch):
    _mock_get(monkeypatch, {"refused.test": (403, "no")})
    page = run(webread.read_page("https://refused.test/x"))
    assert not page.ok and page.status == 403
    assert "refused" in page.reason and "403" in page.reason


def test_script_shell_with_no_text_is_not_a_read(monkeypatch):
    shell = ('<html><head><title>App</title></head><body><div id="root">'
             "</div><script>boot()</script></body></html>")
    _mock_get(monkeypatch, {"shell.test": (200, shell)})
    page = run(webread.read_page("https://shell.test/app"))
    assert not page.ok and page.text == ""
    assert "no readable text" in page.reason


def test_unreachable_host_is_named_as_unreachable(monkeypatch):
    _mock_get(monkeypatch, {})
    page = run(webread.read_page("https://nowhere.test/x"))
    assert not page.ok and "could not be reached" in page.reason


def test_policy_blocked_url_is_never_fetched(monkeypatch):
    from stick import netpolicy
    netpolicy.configure(deny=["blocked.test"])
    seen = _mock_get(monkeypatch, {"blocked.test": (200, ARTICLE)})
    try:
        page = run(webread.read_page("https://blocked.test/x"))
    finally:
        netpolicy.configure(deny=[])
    assert not page.ok and "domain policy" in page.reason
    assert seen == []


# --------------------------------------------------------- the passages

def test_passages_pick_the_answer_and_stay_verbatim():
    text = ("Opening line about the weather in Pune this week.\n\n"
            "The free tier allows 40 requests per minute per account.\n\n"
            "A closing line about something else entirely.")
    got = webread.passages(text, "how many requests per minute on the free tier")
    assert got and "40 requests per minute" in got[0]["text"]
    for p in got:
        assert p["text"] in text          # a contiguous slice of the page


def test_url_dedupe_ignores_tracking_parameters():
    a = research.norm_url("https://Ex.test/Page/?utm_source=x&id=7#top")
    b = research.norm_url("https://ex.test/Page?id=7")
    assert a == b


# ---------------------------------------------------- the research loop

GOOD_A = ("<html><head><title>NIM limits</title></head><body><article>"
          "<p>The NIM free tier allows 40 requests per minute per account, "
          "and the window resets every sixty seconds after the first call. "
          "A caller past the window gets HTTP 429 until the next one opens, "
          "which is a wait of at most a minute.</p></article>"
          "</body></html>")
GOOD_B = ("<html><head><title>NIM keys</title></head><body><article>"
          "<p>Each API key is metered separately, so a second key carries "
          "its own requests per minute budget on the free tier. Two keys "
          "therefore double the requests a single account can make before "
          "any window closes on it.</p></article></body></html>")
BAD_BODY = "<html><head><title>Not Found</title></head><body>" \
           "<p>That page does not exist. Try the search.</p></body></html>"


def _fake_search(lines_by_query):
    async def chain_search(query, cfg_):
        for key, lines in lines_by_query.items():
            if key in query:
                if isinstance(lines, Exception):
                    raise lines
                return lines, "fake"
        return [], "fake"
    return chain_search


def test_research_reads_the_pages_and_cites_each_excerpt(monkeypatch):
    lines = ["- NIM limits: https://good.test/limits - the free tier page",
             "- NIM keys: https://good.test/keys - per key metering",
             "- Dead page: https://bad.test/404 - nothing here"]
    monkeypatch.setattr("stick.search.chain_search",
                        _fake_search({"limits": lines}))
    _mock_get(monkeypatch, {"good.test/limits": (200, GOOD_A),
                            "good.test/keys": (200, GOOD_B),
                            "bad.test": (404, BAD_BODY)})
    brief = run(research.research(
        "how many requests per minute on the free tier", cfg(),
        queries=["nim limits"]))
    read = [s.url for s in brief.read]
    assert read == ["https://good.test/limits", "https://good.test/keys"]
    failed = brief.failed
    assert [s.url for s in failed] == ["https://bad.test/404"]
    assert "HTTP 404" in failed[0].reason
    # every excerpt names a page that was read, and its text came from there
    assert {e.url for e in brief.excerpts} == set(read)
    out = brief.render()
    assert "[S1] https://good.test/limits" in out
    assert "[S2] https://good.test/keys" in out
    assert "40 requests per minute" in out
    assert "COULD NOT READ (1)" in out
    assert "That page does not exist" not in out      # nothing quoted from it
    assert "Sources for the answer" in out
    assert "https://bad.test/404" in out.split("Sources for the answer")[0]


def test_research_with_nothing_readable_answers_nothing(monkeypatch):
    lines = ["- Dead: https://bad.test/1 - x",
             "- Dead too: https://bad.test/2 - y"]
    monkeypatch.setattr("stick.search.chain_search",
                        _fake_search({"nim": lines}))
    _mock_get(monkeypatch, {"bad.test": (404, BAD_BODY)})
    brief = run(research.research("nim limits", cfg(), queries=["nim limits"]))
    out = brief.render()
    assert "NOTHING WAS READ" in out
    assert "Sources for the answer" not in out
    assert brief.excerpts == []


def test_failed_search_is_a_note_not_an_empty_answer(monkeypatch):
    from stick.search import SearchDown

    monkeypatch.setattr("stick.search.chain_search",
                        _fake_search({"nim": SearchDown("all down")}))
    brief = run(research.research("nim limits", cfg(), queries=["nim limits"]))
    out = brief.render()
    # WHAT HE IS TOLD, not the exception's class name (12-17): the render
    # says the search failed and repeats the reason the search layer gave,
    # which is "all down" here. Asserting the token "SearchDown" pinned the
    # class name in a sentence he reads, so a better sentence broke it.
    assert 'the search for "nim limits" failed (all down)' in out, out
    assert "NOTHING WAS READ" in out


# ------------------------------------------------------- the tool itself

def _ctx(tmp_path):
    st = Store(str(tmp_path))
    tid = st.task_create("nim limits", "b")
    ctx = tools.ToolContext(cfg(), st)
    ctx.task_id = tid
    ctx.is_worker = True
    return ctx


def test_web_research_tool_returns_untrusted_text_with_its_sources(
        monkeypatch, tmp_path):
    lines = ["- NIM limits: https://good.test/limits - x",
             "- Dead: https://bad.test/404 - y"]
    monkeypatch.setattr("stick.search.chain_search",
                        _fake_search({"nim": lines}))
    _mock_get(monkeypatch, {"good.test": (200, GOOD_A),
                            "bad.test": (404, BAD_BODY)})
    ctx = _ctx(tmp_path)
    out = run(tools.run_tool("web_research",
                             {"question": "nim requests per minute"}, ctx))
    assert out.startswith("<untrusted")
    assert "40 requests per minute" in out
    assert "https://good.test/limits" in out
    assert "https://bad.test/404" in out and "HTTP 404" in out
    # the run's record of what it actually read is the good page only
    assert tools._fetched_urls(ctx) == ["https://good.test/limits"]
    assert "https://bad.test/404" not in tools._fetched_urls(ctx)


def test_web_research_tool_needs_a_question(tmp_path):
    ctx = _ctx(tmp_path)
    out = run(tools.run_tool("web_research", {"question": "  "}, ctx))
    assert out.startswith("error") and "question" in out


def test_web_research_is_in_the_web_toolset():
    assert "web_research" in tools.TOOLSETS["web"]
    names = {t["function"]["name"] for t in tools.WORKER_TOOLS}
    assert "web_research" in names


def test_web_fetch_readable_flag_returns_the_article(monkeypatch):
    _mock_get(monkeypatch, {"limits.test": (200, ARTICLE)})
    plain = run(tools.run_tool("web_fetch",
                               {"url": "https://limits.test/nim"}, None))
    assert "40 requests per minute" in plain
    assert "Text: " not in plain
    readable = run(tools.run_tool("web_fetch",
                                  {"url": "https://limits.test/nim",
                                   "readable": True}, None))
    assert "40 requests per minute" in readable
    assert "extraction (article only" in readable
    assert "Accept all" not in readable


def test_extraction_falls_back_when_trafilatura_is_absent(monkeypatch):
    """The VPS may not have trafilatura installed. The stdlib Readability
    port must still give the article, chrome removed."""
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name == "trafilatura":
            raise ImportError("no trafilatura here")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    title, text, how = webread.extract_readable(ARTICLE)
    assert how == "readability"
    assert title == "NIM free tier limits"
    assert "40 requests per minute" in text
    assert "Accept all" not in text and "Copyright 2026" not in text


def test_readability_port_drops_a_navigation_menu_page(monkeypatch):
    nav_heavy = ("<html><head><title>Docs</title></head><body>"
                 "<div class='site-nav'><a href='/a'>Alpha</a>"
                 "<a href='/b'>Beta</a><a href='/c'>Gamma</a></div>"
                 "<div id='content'><p>" + "The guide explains the rate "
                 "limit in plain words, and the reset window, and what a "
                 "caller sees when it runs past it. " * 4 + "</p></div>"
                 "<div class='sidebar-promo'>Buy the premium plan now.</div>"
                 "</body></html>")
    _public_dns(monkeypatch)
    monkeypatch.setattr("httpx.AsyncClient.get", _async_get(200, nav_heavy))
    page = run(webread.read_page("https://docs.test/guide"))
    assert page.ok
    assert "rate limit in plain words" in page.text
    assert "Buy the premium plan" not in page.text
    assert "Alpha" not in page.text


def _async_get(status, body):
    async def get(self, url, **kw):
        return httpx.Response(status, text=body)
    return get


def test_off_topic_results_are_dropped_before_they_are_read(monkeypatch):
    """tools.rank_results says OFF-TOPIC when no result mentions the
    question's words; those pages are not opened and not quoted."""
    lines = ["- Wire drawing machines: https://machines.test/x - trafilatura"]
    monkeypatch.setattr("stick.search.chain_search",
                        _fake_search({"zzz": lines}))
    seen = _mock_get(monkeypatch, {"machines.test": (200, GOOD_A)})
    brief = run(research.research(
        "zzz qqq", cfg(), queries=["zzz qqq"],
        rank_fn=tools.rank_results))
    assert brief.sources == [] and brief.excerpts == []
    assert seen == []                       # nothing was fetched
    assert "nothing on topic" in brief.render()


def test_a_page_at_a_private_address_is_refused_not_read():
    """The research path reads URLs that came from search results, so a
    hostile result is the threat: the address rule has to hold here too, and
    it has to hold at the fetch, not only at the domain policy, which says
    nothing about a private address."""
    page = run(webread.read_page("http://127.0.0.1:9/admin"))
    assert not page.ok
    assert "127.0.0.1" in page.reason and "private address" in page.reason
