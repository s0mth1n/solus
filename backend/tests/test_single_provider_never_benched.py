"""A single provider is never benched: a bench is only useful if someone
else can take the turn.

Integration run 12-15: test_empty_reply.py::test_front_bare_braces_never_reach_owner
passes on main and times out on the integration branch, because an empty
answer benched the only provider (all_providers_cooling wait=40) and the turn
then waited out a cooldown it had caused itself.

The rule is general, not about empty answers: whatever the failure kind, a
provider is only put on cooldown when another healthy provider remains.
"""
import asyncio
import time

import httpx
import pytest

from solus.config import Config, Provider
from solus.llm import AllProvidersDown, LLM


def _pool(tmp_path, monkeypatch, n=1):
    provs = [Provider(name=f"k{i}", base_url=f"http://k{i}.local/v1",
                      api_key_env=f"K_{i}", model="m1", rpm=35)
             for i in range(1, n + 1)]
    for i in range(1, n + 1):
        monkeypatch.setenv(f"K_{i}", "test-key")
    return LLM(Config(telegram_token_env="T", allowed_users=[1],
                      providers=provs, data_dir=str(tmp_path)))


def _ok():
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 3}})


def test_a_429_does_not_bench_the_only_provider(tmp_path, monkeypatch):
    llm = _pool(tmp_path, monkeypatch, n=1)

    def handler(request):
        return httpx.Response(429, headers={"retry-after": "60"}, text="slow")
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    t0 = time.monotonic()
    with pytest.raises(AllProvidersDown):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert time.monotonic() - t0 < 5
    assert not llm._down_until.get("k1"), llm._down_until


def test_a_transport_error_does_not_bench_the_only_provider(
        tmp_path, monkeypatch):
    llm = _pool(tmp_path, monkeypatch, n=1)

    def handler(request):
        raise httpx.ConnectError("down")
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    t0 = time.monotonic()
    with pytest.raises((AllProvidersDown, httpx.HTTPError)):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert time.monotonic() - t0 < 10
    assert not llm._down_until.get("k1"), llm._down_until


def test_two_empty_answers_do_not_bench_the_only_provider(tmp_path,
                                                          monkeypatch):
    llm = _pool(tmp_path, monkeypatch, n=1)

    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": ""},
                         "finish_reason": "stop"}], "usage": {}})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    t0 = time.monotonic()
    # either an honest empty or a fast AllProvidersDown is fine; what must not
    # happen is a cooldown that makes the retry wait 40s
    try:
        out = asyncio.run(
            llm.chat([{"role": "user", "content": "hi"}], light=True))
        assert out.get("empty") is True, out
    except AllProvidersDown:
        pass
    assert time.monotonic() - t0 < 5
    assert not llm._down_until.get("k1"), llm._down_until


def test_with_two_keys_the_failing_one_is_still_benched(tmp_path,
                                                        monkeypatch):
    llm = _pool(tmp_path, monkeypatch, n=2)

    def handler(request):
        if request.url.host.startswith("k1"):
            return httpx.Response(429, headers={"retry-after": "60"},
                                  text="slow")
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert out["content"] == "ok", out
    assert llm._down_until.get("k1"), llm._down_until
