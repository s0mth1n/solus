"""THE CHAIN, NOT THE FAKE (12-18).

Every test that touches search runs with web_search_ddgs_enabled False and an
empty keenable URL - that is what make_cfg supplies - and then hands the turn
a fake that replaces the whole chain. So nothing in the suite proved that the
product's own chain is walked at all: which provider is tried first, that the
flag gates it, and that a dead primary hops to the fallback instead of
answering nothing.

These two tests use a Config built the way the product builds one (ddgs on,
the keenable endpoint set). The library stands in for itself - the fake
replaces _ddgs_sync, the function that calls it, not the chain - and the
fallback's HTTP client is faked at the transport. What is under test is
chain_search: the order, the gate, and the hop.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_core import run  # noqa: E402

from solus import search as S  # noqa: E402
from solus.config import Config  # noqa: E402
from solus.llm import Provider  # noqa: E402
import pytest


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K1", "x")


def _product_cfg(tmp_path):
    return Config(telegram_token_env="X", allowed_users=[1],
                  providers=[Provider(name="p1", base_url="http://127.0.0.1:1",
                                      api_key_env="K1", model="m1")],
                  data_dir=str(tmp_path))


def _fake_library_available(monkeypatch):
    """The library's own import check is the product's, not this test's: the
    box running the suite need not have ddgs installed. Everything below it -
    the flag, the order, the hop - is real."""
    monkeypatch.setattr(S.DdgsProvider, "available",
                        lambda self, cfg: bool(cfg.web_search_ddgs_enabled))


def test_the_primary_is_tried_first_and_its_answer_is_the_answer(
        tmp_path, monkeypatch):
    S._COOLDOWN.clear()
    S._DDGS_BACKOFF.clear()
    _fake_library_available(monkeypatch)
    asked = []

    def fake_ddgs(query, limit):
        asked.append(query)
        return [{"title": "Pune weather", "url": "https://e.com/w",
                 "snippet": "clear"}]

    monkeypatch.setattr(S, "_ddgs_sync", fake_ddgs)
    lines, name = run(S.chain_search("pune weather", _product_cfg(tmp_path)))
    assert name == "ddgs", name
    assert asked == ["pune weather"], asked
    assert lines and "https://e.com/w" in lines[0], lines


def test_a_dead_primary_hops_to_the_fallback_instead_of_answering_nothing(
        tmp_path, monkeypatch):
    S._COOLDOWN.clear()
    S._DDGS_BACKOFF.clear()
    _fake_library_available(monkeypatch)

    def dead_ddgs(query, limit):
        raise RuntimeError("ddgs is down")

    monkeypatch.setattr(S, "_ddgs_sync", dead_ddgs)

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"results": [{"title": "Pune weather",
                                 "url": "https://keenable.example/w",
                                 "snippet": "clear"}]}

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            assert url == _product_cfg(tmp_path).web_search_keenable_url, url
            return _Resp()

    monkeypatch.setattr(S.httpx, "AsyncClient", _Client)
    lines, name = run(S.chain_search("pune weather", _product_cfg(tmp_path)))
    assert name == "keenable", name
    assert lines and "https://keenable.example/w" in lines[0], lines
