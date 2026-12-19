"""Web search provider chain.

Hard constraint (owner): nothing may require an account, signup or API
key - keyless or self-hosted only, every subsystem. So the chain is
ddgs (keyless library) + SearXNG (self-hosted, same box) over the
existing keyless HTML engines as the final net. The ORDER IS CONFIG,
never code: web_search.chain reorders or drops providers without a
deploy, so a research survey can re-rank them by editing config.yaml.

The chain rides the same failover shape as the LLM providers: per-
provider cooldown on failure, one global budget per query, results
through the shared reranker. ddgs carries pacing of its own since it
is the primary with no quota tier in front: exponential backoff on
rate limits, and query diversity on retry (rephrased variants).
"""
from __future__ import annotations

import asyncio
import random
import re
import time
import urllib.parse

import httpx

from .config import Config

_COOLDOWN: dict[str, float] = {}          # provider -> down-until epoch
_DDGS_BACKOFF: dict[str, float] = {}      # query-key -> next allowed epoch
_DDGS_LAST_CALL = 0.0                     # global >=1s spacing (Dify)


class SearchDown(Exception):
    """Every provider in the chain failed or was skipped."""


class NoResults(SearchDown):
    """The provider answered, and its answer was empty.

    NOT A FAILURE (12-19): an empty answer for an obscure query used to raise
    the same SearchDown as a timeout, and the chain tripped the provider's
    5-minute cooldown on it - so one query nobody had written about sent the
    next, unrelated query past the primary provider. An empty answer says
    something about the query, not about the provider, so it never cools."""


def _cool(name: str) -> bool:
    return _COOLDOWN.get(name, 0) > time.time()


def _trip(name: str, cfg: Config) -> None:
    _COOLDOWN[name] = time.time() + cfg.web_search_cooldown_s


def _lines(results) -> list[str]:
    out = []
    for r in results:
        t = re.sub(r"\s+", " ", (r.get("title") or "").strip())[:140]
        u = (r.get("url") or "").strip()
        s = re.sub(r"\s+", " ", (r.get("snippet") or "").strip())[:300]
        if t and u:
            out.append(f"- {t}: {u}" + (f" - {s}" if s else ""))
    return out


# ---------------------------------------------------------------- ddgs
def _ddgs_variants(query: str, cfg: Config) -> list[str]:
    """Retry diversity: the first retry re-quotes the distinctive terms,
    the second strips filler down to content words."""
    vs = [query]
    if cfg.web_search_ddgs_retry_variants:
        words = query.split()
        if len(words) > 1:
            vs.append(" ".join(f'"{w}"' if len(w) > 5 else w
                               for w in words[:6]))
        content = [w for w in words if len(w) > 4]
        if 1 < len(content) < len(words):
            vs.append(" ".join(content[:6]))
    return vs[:1 + cfg.web_search_ddgs_retry_variants]


def _ddgs_sync(query: str, limit: int):
    try:
        from ddgs import DDGS
    except ImportError:                                   # older name
        from duckduckgo_search import DDGS
    with DDGS() as d:
        return [{"title": r.get("title", ""), "url": r.get("href", ""),
                 "snippet": r.get("body", "")}
                for r in d.text(query, max_results=limit)]


class DdgsProvider:
    name = "ddgs"

    def available(self, cfg: Config) -> bool:
        if not cfg.web_search_ddgs_enabled:
            return False
        try:
            import ddgs  # noqa: F401
            return True
        except ImportError:
            try:
                import duckduckgo_search  # noqa: F401
                return True
            except ImportError:
                return False

    async def search(self, query: str, cfg: Config) -> list[str]:
        last_exc: Exception | None = None
        for i, variant in enumerate(_ddgs_variants(query, cfg)):
            key = variant.lower()
            wait = _DDGS_BACKOFF.get(key, 0) - time.time()
            if wait > 0:
                await asyncio.sleep(min(wait, cfg.web_search_ddgs_max_wait_s))
            global _DDGS_LAST_CALL
            gap = time.time() - _DDGS_LAST_CALL     # DDG rate-limits hard;
            if gap < 1.0:                           # never fire <1s apart
                await asyncio.sleep(1.0 - gap)
            _DDGS_LAST_CALL = time.time()
            try:
                rows = await asyncio.wait_for(
                    asyncio.to_thread(_ddgs_sync, variant,
                                      cfg.web_search_results_max),
                    timeout=cfg.web_search_budget_s)
            except Exception as e:                        # rate limit etc
                last_exc = e
                _DDGS_BACKOFF[key] = (time.time()
                    + cfg.web_search_ddgs_backoff_s * (2 ** i)
                    + random.uniform(0, 1))
                continue
            lines = _lines(rows)
            if lines:
                return lines
            last_exc = last_exc or NoResults("empty")
        if isinstance(last_exc, NoResults):     # every variant answered empty
            raise NoResults("ddgs: empty")
        raise SearchDown(f"ddgs: {last_exc}")


# ------------------------------------------------------------ keenable
class KeenableProvider:
    """Keenable keyless public search (verified spec, docs.keenable.ai):
    POST /v1/search/public, X-Keenable-Title header REQUIRED (400
    missing_app_title without it), body {"query", "max_results"}.
    Response results[] carry title/url/snippet (no content on search).
    400/402/403 are deterministic: hop, never retry unchanged. 429/5xx
    raise into the chain's cooldown so the next provider takes over."""

    name = "keenable"

    def available(self, cfg: Config) -> bool:
        return bool(cfg.web_search_keenable_url)

    async def search(self, query: str, cfg: Config) -> list[str]:
        async with httpx.AsyncClient(
                timeout=cfg.web_search_budget_s,
                headers={"User-Agent": "Solus/1.0"}) as client:
            r = await client.post(
                cfg.web_search_keenable_url,
                headers={"X-Keenable-Title": "Solus"},
                json={"query": query,
                      "max_results": cfg.web_search_results_max})
            if r.status_code in (400, 402, 403):
                raise SearchDown(f"keenable: deterministic {r.status_code}")
            r.raise_for_status()              # 429/5xx -> cooldown hop
            rows = r.json().get("results", [])
        lines = _lines([{"title": x.get("title", ""),
                         "url": x.get("url", ""),
                         "snippet": x.get("snippet", "")}
                        for x in rows][:cfg.web_search_results_max])
        if not lines:
            raise NoResults("keenable: empty")
        return lines


# ------------------------------------------------------------- searxng
class SearxProvider:
    name = "searxng"

    def available(self, cfg: Config) -> bool:
        return bool(cfg.web_search_searxng_url)

    async def search(self, query: str, cfg: Config) -> list[str]:
        url = (cfg.web_search_searxng_url.rstrip("/")
               + "/search?format=json&q=" + urllib.parse.quote(query))
        async with httpx.AsyncClient(
                timeout=cfg.web_search_budget_s,
                headers={"User-Agent": "Solus/1.0"}) as client:
            r = await client.get(url)
            r.raise_for_status()
            rows = [{"title": x.get("title", ""), "url": x.get("url", ""),
                     "snippet": x.get("content", "")}
                    for x in r.json().get("results", [])
                    [:cfg.web_search_results_max]]
        lines = _lines(rows)
        if not lines:
            raise NoResults("searxng: empty")
        return lines


_PROVIDERS = {p.name: p for p in (DdgsProvider(), KeenableProvider(), SearxProvider())}


def chain_providers(cfg: Config) -> list[str]:
    """Live chain order from config, unknown names ignored."""
    order = cfg.web_search_chain or ["ddgs", "keenable"]
    return [n for n in order if n in _PROVIDERS]


async def chain_search(query: str, cfg: Config) -> tuple[list[str], str]:
    """Walk the configured chain. Returns (lines, provider). Raises
    SearchDown when nothing produced results - the caller then falls
    through to the keyless HTML engines, so ddgs is never the only path."""
    errors = []
    empty = []
    for name in chain_providers(cfg):
        p = _PROVIDERS[name]
        if _cool(name) or not p.available(cfg):
            continue
        try:
            lines = await p.search(query, cfg)
        except NoResults:
            empty.append(name)                  # answered: no cooldown
            continue
        except Exception as e:
            _trip(name, cfg)
            errors.append(f"{name}: {type(e).__name__}")
            continue
        if lines:
            return lines, name
        empty.append(name)
    if empty and not errors:
        raise NoResults(", ".join(f"{n}: empty" for n in empty))
    raise SearchDown(", ".join(errors + [f"{n}: empty" for n in empty])
                     or "no providers available")
