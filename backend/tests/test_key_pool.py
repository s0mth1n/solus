"""The key pool: a 429 on one key moves to the next, a key that keeps failing
is set aside for a stated time, and when every key is limited he gets one
line with the count and the wait.

The pool itself is built from config: `api_key_envs: [A, B]` becomes one
entry per key, and the chain walks them. These tests prove that behaviour and
the two things that were missing from it.
"""
import asyncio
import time

import httpx
import pytest

from solus.config import Config, Provider, expand_provider_keys
from solus.llm import AllProvidersDown, LLM


def _ok():
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 3}})


def _429():
    return httpx.Response(429, headers={"Retry-After": "5"},
                          json={"error": "rate"})


def _llm(tmp_path, monkeypatch, n=2, **cfg_kw):
    provs = [Provider(name=f"k{i}", base_url=f"http://k{i}.local/v1",
                      api_key_env=f"K_{i}", model="m1", rpm=1000)
             for i in range(1, n + 1)]
    for i in range(1, n + 1):
        monkeypatch.setenv(f"K_{i}", "test-key")
    return LLM(Config(telegram_token_env="T", allowed_users=[1],
                      providers=provs, data_dir=str(tmp_path), **cfg_kw))


def test_a_429_on_the_first_key_moves_to_the_second_and_the_call_succeeds(
        tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch)
    seen = []

    async def handler(request):
        host = request.url.host
        seen.append(host)
        return _429() if host == "k1.local" else _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert out["content"] == "ok"
    assert seen[0] == "k1.local" and seen[-1] == "k2.local"


def test_a_key_that_keeps_failing_is_set_aside_for_a_stated_time(
        tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch, key_setaside_after=2,
               key_setaside_minutes=30)
    seen = []

    async def handler(request):
        host = request.url.host
        seen.append(host)
        return _429() if host == "k1.local" else _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    for _ in range(3):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
        # the cooldown and the pacing bucket passing between turns, so the
        # same key really is asked again
        llm._down_until.clear()
        llm._bucket.clear()
    # two 429s set it aside, and the stated time is 30 minutes
    assert "k1" in llm._setaside
    left = llm._setaside["k1"] - time.time()
    assert 29 * 60 < left <= 30 * 60
    assert "set aside for 30 minutes" in llm._setaside_reason["k1"]
    # and it is not tried again while it is set aside
    before = seen.count("k1.local")
    asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert seen.count("k1.local") == before


def test_a_success_clears_the_count_and_the_set_aside(tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch, key_setaside_after=3)
    state = {"fail": True}

    async def handler(request):
        return _429() if state["fail"] else _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm._key_429s["k1"] = 2
    state["fail"] = False
    asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert "k1" not in llm._key_429s


def test_the_exhaustion_line_names_the_count_and_the_wait(tmp_path,
                                                          monkeypatch):
    llm = _llm(tmp_path, monkeypatch, n=2, key_setaside_minutes=30)
    now = time.time()
    llm._setaside = {"k1": now + 25 * 60, "k2": now + 25 * 60}
    line = llm.pool_line()
    assert line.startswith("every key is rate limited right now")
    assert "2 keys set aside for 30 minutes" in line
    assert "about 25 minutes" in line
    # and it is the line the exception carries, so it is what he reads
    with pytest.raises(AllProvidersDown) as ei:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert "every key is rate limited right now" in str(ei.value)


def test_one_free_key_means_no_line(tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch, n=2)
    llm._setaside = {"k1": time.time() + 600}
    assert llm.pool_line() == ""      # k2 can still serve


def test_it_only_ever_uses_providers_he_configured(tmp_path, monkeypatch):
    """The pool comes from the config and the keys from the environment: a
    provider with no key, or one that is not in the config at all, is never
    called."""
    monkeypatch.setenv("K_1", "test-key")
    monkeypatch.delenv("K_2", raising=False)
    provs = [Provider(name="k1", base_url="http://k1.local/v1",
                      api_key_env="K_1", model="m1", rpm=1000),
             Provider(name="k2", base_url="http://k2.local/v1",
                      api_key_env="K_2", model="m1", rpm=1000)]
    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=provs, data_dir=str(tmp_path)))
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    for _ in range(3):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert set(seen) == {"k1.local"}          # k2 has no key, so no call
    assert all(h in {"k1.local", "k2.local"} for h in seen)


def test_the_config_makes_one_entry_per_key(monkeypatch):
    for env in ("A_KEY", "B_KEY"):
        monkeypatch.setenv(env, "v")
    raw = [{"name": "nim", "base_url": "http://x/v1", "model": "m",
            "api_key_envs": ["A_KEY", "B_KEY"]}]
    provs = expand_provider_keys(raw)
    assert [p.name for p in provs] == ["nim", "nim-k2"]
    assert [p.api_key_env for p in provs] == ["A_KEY", "B_KEY"]
    # the account is what the gateway counts, and it is per key unless he
    # declares otherwise
    assert provs[0].account == "nim-k1" and provs[1].account == "nim-k2"


def test_a_rejected_key_is_parked_with_a_reason(tmp_path, monkeypatch):
    """A key that keeps failing is parked, not retried, and the report says
    which key and why (from the older key-pool branch, kept here)."""
    llm = _llm(tmp_path, monkeypatch, n=2)

    async def handler(request):
        key = request.headers.get("authorization", "")
        if key.endswith("test-key") and request.url.host == "k1.local":
            return httpx.Response(401, json={"error": "bad key"})
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    for _ in range(2):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    parked = llm.__dict__.get("_parked", {})
    assert "k1" in parked
    assert "bad API key" in parked["k1"] or "401" in parked["k1"]
    # and it is not a candidate while it is parked
    assert all(p.name != "k1" for p in llm._available_inner(False, True))


def test_the_report_says_how_many_keys_are_usable(tmp_path, monkeypatch):
    """One pool of two keys, as the config makes it: the report names the
    pool, not the entries, and a set-aside key counts as out."""
    monkeypatch.setenv("A_KEY", "v1")
    monkeypatch.setenv("B_KEY", "v2")
    provs = expand_provider_keys([{"name": "nim", "base_url": "http://nim/v1",
                                   "model": "m1", "rpm": 1000,
                                   "api_key_envs": ["A_KEY", "B_KEY"]}])
    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=provs, data_dir=str(tmp_path)))
    assert "nim: 2 of 2 keys usable" in llm.key_report()
    llm._setaside = {"nim": time.time() + 600}
    line = llm.key_report()
    assert "nim: 1 of 2 keys usable" in line
    assert "set aside 30m" in line
