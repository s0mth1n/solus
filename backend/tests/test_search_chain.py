"""Search chain: config-driven order, cooldown failover, soft-fail,
ddgs pacing knobs, cache layers + coalescing, fetch extract budget."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from stick import search, tools
from stick.config import Config
from stick.search import SearchDown, chain_providers, chain_search
from stick.store import Store


def cfg(**kw):
    base = dict(telegram_token_env="T", allowed_users=[1], providers=[])
    base.update(kw)
    return Config(**base)


class FakeProvider:
    def __init__(self, name, lines=None, exc=None):
        self.name, self.lines, self.exc = name, lines, exc
        self.calls = 0

    def available(self, c):
        return True

    async def search(self, query, c):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.lines


def test_chain_order_is_config():
    c = cfg(web_search_chain=["keenable", "ddgs", "nonsense"])
    assert chain_providers(c) == ["keenable", "ddgs"]
    assert chain_providers(cfg()) == ["ddgs", "keenable"]  # default


def test_failover_order_and_cooldown(monkeypatch):
    a = FakeProvider("ddgs", exc=TimeoutError("boom"))
    b = FakeProvider("keenable", lines=["- t: http://x - s"])
    monkeypatch.setitem(search._PROVIDERS, "ddgs", a)
    monkeypatch.setitem(search._PROVIDERS, "keenable", b)
    search._COOLDOWN.clear()
    lines, who = asyncio.run(chain_search("q", cfg()))
    assert who == "keenable" and lines == ["- t: http://x - s"]
    assert a.calls == 1 and b.calls == 1
    # ddgs is now on cooldown: a second search goes straight to keenable
    lines, who = asyncio.run(chain_search("q", cfg()))
    assert a.calls == 1 and b.calls == 2


def test_soft_fail_raises_SearchDown_only_internally(monkeypatch):
    monkeypatch.setitem(search._PROVIDERS, "ddgs",
                        FakeProvider("ddgs", exc=ValueError("x")))
    monkeypatch.setitem(search._PROVIDERS, "keenable",
                        FakeProvider("keenable", exc=ValueError("y")))
    search._COOLDOWN.clear()
    with pytest.raises(SearchDown):
        asyncio.run(chain_search("q", cfg()))


def test_unavailable_providers_skipped(monkeypatch):
    p = FakeProvider("ddgs")
    p.available = lambda c: False          # e.g. ddgs pkg missing
    monkeypatch.setitem(search._PROVIDERS, "ddgs", p)
    search._COOLDOWN.clear()
    with pytest.raises(SearchDown):
        asyncio.run(chain_search("q",
                    cfg(web_search_chain=["ddgs"])))
    assert p.calls == 0


def test_ddgs_variants_and_lines():
    c = cfg()
    vs = search._ddgs_variants("best budget phone under twenty thousand", c)
    assert vs[0] == "best budget phone under twenty thousand"
    assert len(vs) == 3                    # original + 2 rephrasings
    out = search._lines([{"title": "T"*200, "url": "http://a",
                          "snippet": "s"*400},
                         {"title": "", "url": "http://b"},   # dropped
                         {"title": "x", "url": ""}])         # dropped
    assert len(out) == 1 and out[0].startswith("- ")


def test_store_search_cache(tmp_path):
    st = Store(str(tmp_path))
    st.search_cache_set("k", "v")
    assert st.search_cache_get("k", 60) == "v"
    assert st.search_cache_get("k", 0) == ""      # expired


def test_coalesce_concurrent_queries(monkeypatch):
    calls = []

    async def slow(args, ctx, app, key):
        calls.append(key)
        await asyncio.sleep(0.05)
        return "RESULT"

    monkeypatch.setattr(tools, "_web_search_uncached", slow)
    tools._SEARCH_CACHE.clear()
    tools._SEARCH_INFLIGHT.clear()
    c = cfg()
    ctx = SimpleNamespace(cfg=c, store=None, searches=0)

    async def go():
        return await asyncio.gather(
            tools._web_search_core({"query": "same q"}, ctx, None),
            tools._web_search_core({"query": "same q"}, ctx, None))
    a, b = asyncio.run(go())
    assert a == b == "RESULT" and len(calls) == 1


class _Resp:
    text = ""


def test_fetch_extract_budget(tmp_path, monkeypatch):
    big = "<title>Doc</title><p>" + ("word " * 6000) + "</p>"
    r = _Resp(); r.text = big

    async def fake_get(url, timeout=40):
        return r
    monkeypatch.setattr(tools, "_get_with_retry", fake_get)
    c = cfg(data_dir=str(tmp_path))
    ctx = SimpleNamespace(cfg=c, store=None, searches=0, fetches=0)
    app = SimpleNamespace(cfg=c)
    out = asyncio.run(tools._web_fetch({"url": "http://x/y"}, ctx, app))
    # THE MARKER IS THE ELISION MARKER NOW (12-18): the bare "[TRUNCATED ...]"
    # this asserted was replaced by elide.marker(), ported from Hermes's
    # compression_marker.py so a model cannot imitate it into new output. The
    # behaviour is unchanged - 15,000 chars kept, the rest elided, the full
    # text on disk - so the assertion follows the marker rather than the
    # budget.
    from stick import elide
    assert elide.MARKER_PREFIX in out
    assert "full text saved to" in out
    assert "Page title: Doc" in out
    saved = list((tmp_path / "previews").glob("page-*.txt"))
    assert len(saved) == 1
    assert len(saved[0].read_text()) > 15000   # full text survived on disk


def test_keenable_provider_parses_and_requires_title(monkeypatch):
    seen = {}

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"query": "q", "results": [
                {"title": "A", "url": "http://a", "snippet": "sa"},
                {"title": "B", "url": "http://b", "description": "d"}]}

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def post(self, url, headers=None, json=None):
            seen.update(url=url, headers=headers, json=json)
            return FakeResp()

    monkeypatch.setattr(search.httpx, "AsyncClient", FakeClient)
    p = search.KeenableProvider()
    c = cfg()
    assert p.available(c)                    # default URL present
    lines = asyncio.run(p.search("q", c))
    assert seen["headers"]["X-Keenable-Title"] == "Stick"
    assert seen["json"] == {"query": "q", "max_results": 6}
    assert lines == ["- A: http://a - sa", "- B: http://b"]


def test_keenable_deterministic_errors_hop_without_retry(monkeypatch):
    class FakeResp:
        status_code = 400

        def raise_for_status(self):
            raise AssertionError("must not reach")

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def post(self, url, headers=None, json=None):
            return FakeResp()

    monkeypatch.setattr(search.httpx, "AsyncClient", FakeClient)
    with pytest.raises(SearchDown):
        asyncio.run(search.KeenableProvider().search("q", cfg()))
