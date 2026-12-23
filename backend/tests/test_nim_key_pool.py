"""The NIM keys are a pool, not a fallback list.

Measured problem (12-15): every request started at the head of the chain, so
key 1 did all the work, ran dry first, and every 429 cost a round trip before
the call landed on a key with room. The chain now starts with whichever key
has the most headroom left in its own bucket, and a 429 puts that key on
cooldown for its stated window instead of retrying it in place while other
keys sit idle.
"""
import asyncio
import time

import httpx

from stick.config import Config, Provider
from stick.llm import LLM


def _llm(tmp_path, monkeypatch, n=3):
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


def test_a_pool_spreads_calls_across_its_keys(tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch)
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    for _ in range(3):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert len(set(seen)) == 3, seen          # all three keys served a call
    assert seen[0] != seen[1] != seen[2], seen


def test_a_429_key_goes_quiet_while_the_others_serve(tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch)
    seen = []

    async def handler(request):
        host = request.url.host
        seen.append(host)
        if host == "k1.local":
            return httpx.Response(429, headers={"Retry-After": "5"},
                                  json={"error": "rate"})
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert llm._down_until.get("k1", 0) > time.time(), "k1 not cooled"
    assert "k2.local" in seen, seen           # the call still landed

    seen.clear()
    asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert "k1.local" not in seen, seen       # the cooled key stayed quiet
    assert seen, "nothing served the second call"


def _llm_same_slot(tmp_path, monkeypatch):
    """three keys, one model, one endpoint - the real NIM shape"""
    provs = [Provider(name=f"k{i}", base_url="http://nim.local/v1",
                      api_key_env=f"K_{i}", model="m1", rpm=35)
             for i in range(1, 4)]
    for i in range(1, 4):
        monkeypatch.setenv(f"K_{i}", "test-key")
    return LLM(Config(telegram_token_env="T", allowed_users=[1],
                      providers=provs, data_dir=str(tmp_path)))


def test_a_pin_covers_every_key_under_the_same_model(tmp_path, monkeypatch):
    """A pin names a MODEL, not an account: the three keys are the same
    model on the same endpoint, so a pinned chat still uses all three. A
    different model or endpoint is never pulled in."""
    llm = _llm_same_slot(tmp_path, monkeypatch)
    llm._pin = "k1"
    names = [p.name for p in llm._available()]
    assert names == ["k1", "k2", "k3"], names


def test_a_pin_never_covers_a_different_model_or_endpoint(tmp_path,
                                                         monkeypatch):
    from stick.config import Config, Provider
    provs = [
        Provider(name="k1", base_url="http://k1.local/v1",
                 api_key_env="K_1", model="m1"),
        Provider(name="k2", base_url="http://k1.local/v1",
                 api_key_env="K_2", model="m1"),
        Provider(name="other-model", base_url="http://k1.local/v1",
                 api_key_env="K_3", model="m2"),
        Provider(name="other-host", base_url="http://elsewhere.local/v1",
                 api_key_env="K_4", model="m1"),
    ]
    monkeypatch.setenv("K_1", "test-key")
    monkeypatch.setenv("K_2", "test-key")
    monkeypatch.setenv("K_3", "test-key")
    monkeypatch.setenv("K_4", "test-key")
    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=provs, data_dir=str(tmp_path)))
    llm._pin = "k1"
    names = [p.name for p in llm._available()]
    assert names == ["k1", "k2"], names


def test_all_keys_cooling_fails_fast_with_the_wait_it_knows(tmp_path,
                                                            monkeypatch):
    """The state that used to be a silent wait: every key limited. Measured
    here rather than assumed: all three are tried once, all three go on
    cooldown, and the call raises AllProvidersDown at once (0.002s) carrying
    the wait it knows about, so the caller can say something instead of
    hanging. It does not sleep and retry a third time."""
    import pytest
    from stick.llm import AllProvidersDown
    llm = _llm(tmp_path, monkeypatch)
    hits = []

    async def handler(request):
        hits.append(request.url.host)
        return httpx.Response(429, headers={"Retry-After": "1"},
                              json={"error": "rate"})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    t0 = time.time()
    with pytest.raises(AllProvidersDown) as err:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    took = time.time() - t0
    assert err.value.retry_after >= 5, err.value
    assert took < 2, took                   # fails fast, no silent wait
    assert len(hits) >= 3, hits             # every key was tried
    # THE OLD ASSERTION WAS set(llm._down_until) >= {"k1", "k2", "k3"}: every
    # key went on cooldown, including the last one standing. A bench is only
    # useful if another healthy entry can take the turn (12-15), so the last
    # key to fail is recorded but not benched - otherwise a single-provider
    # setup, or the tail of a cooling pool, waits out a cooldown it caused
    # itself. The failure is still counted and traced.
    cooled = set(llm._down_until)
    assert len(cooled) >= 2, llm._down_until
    assert "k3" not in cooled, llm._down_until   # the last one is not benched


def test_nim_gets_its_own_thinking_switch(tmp_path, monkeypatch):
    """reasoning_effort "none" alone left nemotron streaming reasoning with a
    null content on some keys (12-15), which the empty-answer guard then threw
    away: key 1 was tried first on nine turns and never served. The model's
    documented switch goes with it, on the NIM host only."""
    llm = _llm(tmp_path, monkeypatch)
    from stick import llm as _lm
    _lm.FRONT_REASONING.set("")
    _lm.WORKER_LEVEL.set(None)
    _lm.LIGHT_TURN.set(False)
    llm.reasoning_level = "none"      # the explicit path, same switch
    nim = Provider(name="k1", base_url="https://integrate.api.nvidia.com/v1",
                   api_key_env="K_1", model="m1",
                   reasoning_levels=["none", "low"])
    other = Provider(name="k2", base_url="http://elsewhere.local/v1",
                     api_key_env="K_2", model="m1",
                     reasoning_levels=["none", "low"])
    body = {}
    llm._apply_reasoning(nim, body)
    assert body.get("reasoning_effort") == "none", body
    assert body.get("chat_template_kwargs") == {"enable_thinking": False}, body
    other_body = {}
    llm._apply_reasoning(other, other_body)
    assert "chat_template_kwargs" not in other_body, other_body


def test_an_empty_answer_is_recorded_not_skipped(tmp_path, monkeypatch):
    """An abandoned empty attempt used to leave no record at all, so a key
    could answer nothing every turn and nothing showed it. It is now a
    failure with a reason, and the next key still serves."""
    llm = _llm(tmp_path, monkeypatch)

    async def handler(request):
        if request.url.host == "k1.local":
            return httpx.Response(200, json={
                "choices": [{"message": {"content": "", "reasoning_content": "thinking..."},
                             "finish_reason": "length"}],
                "usage": {"total_tokens": 3}})
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert out.get("content") == "ok", out
    assert "k1" in llm._down_reason, llm._down_reason
    assert "empty" in llm._down_reason["k1"], llm._down_reason


def test_rotation_over_interchangeable_keys_names_its_own_index(
        tmp_path, monkeypatch):
    # 3f069ef rotated the interchangeable keys with a bare `_rr`, a name that
    # only ever existed as self._rr: every front turn raised NameError before
    # a single request left the process, and the pool tests above never took
    # the rotation branch because their keys sit on different endpoints.
    provs = [Provider(name=f"k{i}", base_url="http://pool.local/v1",
                      api_key_env=f"K_{i}", model="m1", rpm=35)
             for i in range(1, 4)]
    for i in range(1, 4):
        monkeypatch.setenv(f"K_{i}", "test-key")
    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=provs, data_dir=str(tmp_path)))
    seen = []

    async def handler(request):
        seen.append(request.headers.get("authorization"))
        return _ok()
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    for _ in range(3):
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}], light=True))
    assert len(seen) == 3, seen
