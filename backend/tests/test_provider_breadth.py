"""Provider breadth: AMD, Groq and OpenRouter as first-class entries.

His direction (voice notes 2026-12-09 20:39-21:05, restated 12-10): wire every
provider key he has into Solus, not just NVIDIA NIM - AMD, OpenRouter and
Groq by name. These tests pin the four things that make that safe:

  * each entry calls its own base URL with its own auth style and model,
  * a 429 or a hard error on one provider serves the turn from another,
  * an entry with no key is skipped cleanly: no call, no capacity, no
    hours-long bench for a request it could not make,
  * no key ever reaches an error message, a status line or a log line.
"""
import asyncio
import json
import time

import httpx

from stick.config import Config, Provider
from stick.llm import AllProvidersDown, LLM


def _amd(**over):
    kw = dict(name="amd-token-factory",
              base_url="https://amd.local/radeon/api/v1",
              api_key_env="AMD_KEY", model="DeepSeek-V4-Flash",
              models=["DeepSeek-V4-Flash", "Qwen3.8-Flash-Next"])
    kw.update(over)
    return Provider(**kw)


def _groq(**over):
    kw = dict(name="groq-main", base_url="https://groq.local/openai/v1",
              api_key_env="GROQ_KEY", model="openai/gpt-oss-120b",
              models=["openai/gpt-oss-120b"], rpm=28)
    kw.update(over)
    return Provider(**kw)


def _openrouter(**over):
    kw = dict(name="openrouter-free", base_url="https://or.local/api/v1",
              api_key_env="OPENROUTER_KEY", model="openrouter/free",
              models=["openrouter/free"], rpm=16)
    kw.update(over)
    return Provider(**kw)


def _llm(tmp_path, monkeypatch, providers=None, keys=("AMD_KEY", "GROQ_KEY",
                                                      "OPENROUTER_KEY")):
    for env in ("AMD_KEY", "GROQ_KEY", "OPENROUTER_KEY"):
        monkeypatch.delenv(env, raising=False)
    for env in keys:
        monkeypatch.setenv(env, "test-key")
    provs = providers if providers is not None else [_amd(), _groq(),
                                                    _openrouter()]
    return LLM(Config(telegram_token_env="T", allowed_users=[1],
                      providers=provs, data_dir=str(tmp_path)))


def _ok():
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 3}})


def _chat(llm, **kw):
    return asyncio.run(llm.chat([{"role": "user", "content": "hi"}], **kw))


def test_each_provider_serves_a_turn_on_its_own_endpoint(tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch)
    seen = []

    async def handler(request):
        seen.append((request.url.host, request.url.path,
                     request.headers.get("authorization"),
                     json.loads(request.content)["model"]))
        return _ok()

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    expect = {
        "amd-token-factory": ("amd.local", "/radeon/api/v1/chat/completions",
                              "DeepSeek-V4-Flash"),
        "groq-main": ("groq.local", "/openai/v1/chat/completions",
                      "openai/gpt-oss-120b"),
        "openrouter-free": ("or.local", "/api/v1/chat/completions",
                            "openrouter/free"),
    }
    for name, (host, path, model) in expect.items():
        llm.pin_provider(name)
        out = _chat(llm, light=True)
        assert out["content"] == "ok"
        assert llm.last_served == name
        assert seen[-1] == (host, path, "Bearer test-key", model), seen[-1]
    assert len(seen) == 3


def test_a_429_on_one_provider_is_served_by_another_in_the_same_turn(
        tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch)
    calls = []

    async def handler(request):
        host = request.url.host
        calls.append(host)
        if host == "amd.local":
            return httpx.Response(429, headers={"Retry-After": "5"},
                                  json={"error": "rate limited"})
        return _ok()

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = _chat(llm, light=True)
    assert out["content"] == "ok"                    # the turn completed
    assert llm.last_served in ("groq-main", "openrouter-free")
    assert "amd.local" in calls                      # it really was tried
    assert llm._down_until["amd-token-factory"] > time.time()


def test_a_hard_error_on_one_provider_is_served_by_another(
        tmp_path, monkeypatch):
    # a rejected key is permanent for that entry: no in-place retry, the
    # chain moves on and the turn still lands
    llm = _llm(tmp_path, monkeypatch, providers=[_groq(), _openrouter()])
    calls = []

    async def handler(request):
        host = request.url.host
        calls.append(host)
        if host == "groq.local":
            return httpx.Response(401, json={"error": "invalid api key"})
        return _ok()

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = _chat(llm, light=True)
    assert out["content"] == "ok"
    assert llm.last_served == "openrouter-free"
    assert "groq.local" in calls
    assert llm._down_until["groq-main"] > time.time()


def test_an_entry_with_no_key_is_skipped_and_never_benched(tmp_path,
                                                           monkeypatch):
    llm = _llm(tmp_path, monkeypatch, keys=("GROQ_KEY",))
    calls = []

    async def handler(request):
        calls.append(request.url.host)
        return _ok()

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert [p.name for p in llm._available()] == ["groq-main"]
    states = {s["name"]: s["state"] for s in llm.provider_states()}
    assert states["amd-token-factory"] == "no_key"
    assert states["openrouter-free"] == "no_key"

    out = _chat(llm, light=True)
    assert out["content"] == "ok" and llm.last_served == "groq-main"
    assert calls == ["groq.local"]                   # nothing was called
    # and it was never benched for hours for a request it could not make
    assert "amd-token-factory" not in llm._down_until
    assert "openrouter-free" not in llm._down_until


def test_a_stale_chain_that_still_lists_a_keyless_entry_skips_it(
        tmp_path, monkeypatch):
    """A provider list that still holds an unconfigured entry (config edited
    after the app pinned it, a model setting saved earlier) must not send a
    request with an empty key, and must not earn that entry a cooldown."""
    llm = _llm(tmp_path, monkeypatch, keys=("GROQ_KEY",))
    calls = []

    async def handler(request):
        calls.append(request.url.host)
        return _ok()

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stale = list(llm.cfg.providers)          # amd, groq, openrouter
    llm._available = lambda light=False, background=False: list(stale)

    out = _chat(llm, light=True)
    assert out["content"] == "ok"
    assert calls == ["groq.local"]
    assert "amd-token-factory" not in llm._down_until
    assert "no key" in llm._down_reason["amd-token-factory"]


def test_no_key_reaches_an_error_message_or_a_status_line(tmp_path,
                                                          monkeypatch):
    secret = "rc-SECRETVALUE0123456789"
    for env in ("AMD_KEY", "GROQ_KEY", "OPENROUTER_KEY"):
        monkeypatch.setenv(env, secret)
    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=[_amd(), _groq(), _openrouter()],
                     data_dir=str(tmp_path)))
    traces = []

    async def handler(request):
        # the worst case: the provider echoes the key it rejected
        return httpx.Response(
            400, json={"error": {"message": f"invalid api key {secret}"}})

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm.trace_cb = lambda kind, **kw: traces.append((kind, kw))
    try:
        _chat(llm, light=True)
        raise AssertionError("expected AllProvidersDown")
    except AllProvidersDown as e:
        surfaces = [str(e), getattr(e, "reason", "")]
    surfaces += list(llm._down_reason.values())
    surfaces += llm.status_lines()
    surfaces += [str(kw) for _k, kw in traces]
    for text in surfaces:
        assert secret not in text, text
        assert "SECRETVALUE" not in text, text


def test_auth_style_decides_the_header(tmp_path, monkeypatch):
    cases = [("bearer", "authorization", "Bearer k-123456789"),
             ("x_api_key", "x-api-key", "k-123456789"),
             ("api_key", "api-key", "k-123456789")]
    for style, header, value in cases:
        monkeypatch.setenv("STYLE_KEY", "k-123456789")
        p = Provider(name=f"p-{style}", base_url="http://style.local/v1",
                     api_key_env="STYLE_KEY", model="m", auth_style=style)
        seen = {}

        async def handler(request, seen=seen):
            seen.update({k.lower(): v for k, v in request.headers.items()})
            return _ok()

        llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                         providers=[p], data_dir=str(tmp_path)))
        llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        assert _chat(llm, light=True)["content"] == "ok"
        assert seen.get(header) == value, (style, seen)
        assert "authorization" not in seen or style == "bearer"

    # an entry that needs no credential sends none, even with a key set
    monkeypatch.setenv("STYLE_KEY", "k-123456789")
    p = Provider(name="open", base_url="http://open.local/v1",
                 api_key_env="STYLE_KEY", model="m", auth_style="none")
    seen = {}

    async def handler2(request):
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return _ok()

    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=[p], data_dir=str(tmp_path)))
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler2))
    assert _chat(llm, light=True)["content"] == "ok"
    assert "authorization" not in seen and "api-key" not in seen


def test_extra_headers_ride_along(tmp_path, monkeypatch):
    monkeypatch.setenv("STYLE_KEY", "k-123456789")
    p = Provider(name="p-extra", base_url="http://extra.local/v1",
                 api_key_env="STYLE_KEY", model="m", auth_style="x_api_key",
                 extra_headers={"anthropic-version": "2023-06-01"})
    seen = {}

    async def handler(request):
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return _ok()

    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=[p], data_dir=str(tmp_path)))
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert _chat(llm, light=True)["content"] == "ok"
    assert seen["x-api-key"] == "k-123456789"
    assert seen["anthropic-version"] == "2023-06-01"


def test_the_model_list_reaches_the_picker(tmp_path, monkeypatch):
    llm = _llm(tmp_path, monkeypatch)
    rows = {r["name"]: r for r in llm.models_list()}
    assert rows["amd-token-factory"]["models"] == ["DeepSeek-V4-Flash",
                                                  "Qwen3.8-Flash-Next"]
    assert rows["amd-token-factory"]["model"] == "DeepSeek-V4-Flash"
    assert rows["groq-main"]["auth_style"] == "bearer"
    # an entry with no list of its own offers just its model
    assert _amd(models=[]).model_ids() == ["DeepSeek-V4-Flash"]


def test_a_keyless_entry_is_not_counted_as_worker_capacity(tmp_path,
                                                           monkeypatch):
    from stick.agent import effective_workers

    def nim(i):
        return Provider(name=f"nim{i}",
                        base_url="https://integrate.api.nvidia.com/v1",
                        api_key_env=f"NIM_KEY_{i}",
                        model="nvidia/nemotron-3.5-lightning-30b-a3b",
                        rpm=35, account=f"acct-{i}")

    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[nim(1), nim(2), _amd()], data_dir=str(tmp_path),
                 max_workers=4, workers_max=8, rpm_per_worker=6)
    monkeypatch.setenv("NIM_KEY_1", "test-key")
    monkeypatch.delenv("NIM_KEY_2", raising=False)
    monkeypatch.delenv("AMD_KEY", raising=False)
    # one usable NIM account: the fixed cap, not a pool scaled on paper
    assert effective_workers(cfg) == 4
    monkeypatch.setenv("NIM_KEY_2", "test-key")
    assert effective_workers(cfg) == 8
