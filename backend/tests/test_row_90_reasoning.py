"""Row 90: reasoning effort is sent only to a provider that takes it.

LLM.reasoning_level is the per-chat level the owner picks in the app. The
property this file pins, read off LLM._apply_reasoning and checked on the
request body that actually leaves the process (an httpx MockTransport
captures the POST, so no network is touched):

- a front turn sends the level only to a provider whose reasoning_levels
  lists it; a provider that does not list it gets no effort field at all;
- OpenRouter gets the level twice, as reasoning_effort and in its own
  {"reasoning": {"effort": ...}} shape, and is always asked to return its
  thinking (include_reasoning), even when no level goes with it;
- fast mode sends no level, not the chat's, not the light-turn "none" and
  not the front default, whatever the provider lists;
- a worker / quiet call (no front reasoning sink) never inherits the chat's
  level: it sends only the worker's own level, and only where listed;
- a light turn asks a provider that lists "none" for "none", and NIM gets
  its own enable_thinking switch alongside it.
"""
import asyncio
import json
import os

import httpx

import solus.llm as L
from solus.config import Config, Provider
from solus.llm import LLM

# every field _apply_reasoning can write; a provider that takes no reasoning
# setting must see none of them
_REASONING_KEYS = ("reasoning_effort", "reasoning", "include_reasoning",
                   "thinking", "chat_template_kwargs")


def _llm(tmp_path, *provs):
    os.environ["K_ROW90"] = "test-key"
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 data_dir=str(tmp_path), providers=list(provs))
    return LLM(cfg)


def _prov(name, base_url, levels):
    return Provider(name=name, base_url=base_url, api_key_env="K_ROW90",
                    model="m-" + name, reasoning_levels=levels)


def _capture(llm, stream=False):
    """Swap the client for one that records each request body."""
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        if stream:
            text = ("data: " + json.dumps(
                {"choices": [{"delta": {"content": "ok"}}]})
                + "\n\ndata: [DONE]\n\n")
            return httpx.Response(200, text=text, headers={
                "content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                      "total_tokens": 2}})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return sent


def _send(llm, p, *, front=True, light=False, worker=None, stream=False):
    """One real request to provider p; returns the body that went out."""
    sent = _capture(llm, stream=stream)
    msgs = [{"role": "user", "content": "hi"}]

    async def go():
        # set inside the task so nothing leaks between cases
        L.FRONT_REASONING.set((lambda t: None) if front else None)
        L.WORKER_LEVEL.set(worker)
        L.LIGHT_TURN.set(light)
        if stream:
            return await llm._call(p, msgs, None, None,
                                   on_delta=lambda t: None)
        return await llm._call(p, msgs, None, None)
    out = asyncio.run(go())
    assert out["content"] == "ok", out
    assert len(sent) == 1, sent
    return sent[0]


def _no_reasoning(body):
    return {k: body[k] for k in _REASONING_KEYS if k in body}


def test_a_listed_level_is_sent_and_a_provider_without_it_gets_nothing(
        tmp_path):
    takes = _prov("takes", "http://takes.local/v1", ["low", "high"])
    other = _prov("other", "http://other.local/v1", ["low"])
    bare = _prov("bare", "http://bare.local/v1", [])
    llm = _llm(tmp_path, takes, other, bare)
    llm.reasoning_level = "high"
    assert llm.fast is False

    for stream in (False, True):
        body = _send(llm, takes, stream=stream)
        assert body.get("reasoning_effort") == "high", body
        # not OpenRouter: no second, OpenRouter-shaped copy of the level
        assert "reasoning" not in body and "include_reasoning" not in body

        # lists levels, but not this one: the chat's level is not forced on it
        body = _send(llm, other, stream=stream)
        assert _no_reasoning(body) == {}, body

        # lists nothing: no reasoning field of any kind
        body = _send(llm, bare, stream=stream)
        assert _no_reasoning(body) == {}, body


def test_openrouter_gets_the_level_in_both_shapes_and_always_asks_for_thinking(
        tmp_path):
    orp = _prov("or", "https://openrouter.ai/api/v1", ["low", "high"])
    llm = _llm(tmp_path, orp)
    llm.reasoning_level = "low"
    body = _send(llm, orp)
    assert body["reasoning_effort"] == "low", body
    assert body["reasoning"] == {"effort": "low"}, body
    assert body["include_reasoning"] is True, body

    llm.reasoning_level = "medium"           # not listed by this provider
    body = _send(llm, orp)
    assert body.get("include_reasoning") is True, body
    assert "reasoning_effort" not in body and "reasoning" not in body, body


def test_fast_mode_sends_no_level_whatever_the_provider_lists(tmp_path):
    nim = _prov("nim", "https://integrate.api.nvidia.com/v1",
                ["none", "low", "high"])
    orp = _prov("or", "https://openrouter.ai/api/v1", ["none", "high"])
    llm = _llm(tmp_path, nim, orp)
    assert llm.cfg.front_reasoning_default == "none"
    llm.reasoning_level = "high"

    # baseline: the same turn out of fast mode does carry the level
    assert _send(llm, nim)["reasoning_effort"] == "high"

    llm.fast = True
    for light in (False, True):
        for stream in (False, True):
            body = _send(llm, nim, light=light, stream=stream)
            # not the chat's level, not the light-turn "none", not the front
            # default "none", and so not NIM's enable_thinking switch either
            assert _no_reasoning(body) == {}, (light, stream, body)

    # OpenRouter is still asked to show its thinking, but gets no effort
    body = _send(llm, orp)
    assert body.get("include_reasoning") is True, body
    assert "reasoning_effort" not in body and "reasoning" not in body, body


def test_a_worker_call_never_inherits_the_chats_level(tmp_path):
    p = _prov("p", "https://openrouter.ai/api/v1", ["low", "medium", "high"])
    llm = _llm(tmp_path, p)
    llm.reasoning_level = "high"

    # a quiet / worker call with no level of its own asks for nothing
    body = _send(llm, p, front=False)
    assert _no_reasoning(body) == {}, body

    # the worker's own level goes out, alone, when the provider lists it
    body = _send(llm, p, front=False, worker="medium")
    assert _no_reasoning(body) == {"reasoning_effort": "medium"}, body

    # and not at all when the provider does not list it
    body = _send(llm, p, front=False, worker="xhigh")
    assert _no_reasoning(body) == {}, body


def test_a_light_turn_switches_reasoning_off_where_the_provider_allows_it(
        tmp_path):
    nim = _prov("nim", "https://integrate.api.nvidia.com/v1", ["none", "low"])
    plain = _prov("plain", "http://plain.local/v1", ["none", "low"])
    zai = _prov("zai", "https://api.z.ai/api/paas/v4", [])
    llm = _llm(tmp_path, nim, plain, zai)

    body = _send(llm, nim, light=True)
    assert body["reasoning_effort"] == "none", body
    assert body["chat_template_kwargs"] == {"enable_thinking": False}, body

    body = _send(llm, plain, light=True)
    assert _no_reasoning(body) == {"reasoning_effort": "none"}, body

    # z.ai lists no levels: its own thinking switch instead of an effort
    body = _send(llm, zai, light=True)
    assert _no_reasoning(body) == {"thinking": {"type": "disabled"}}, body

    # a chat level the provider lists still beats the light-turn "none"
    llm.reasoning_level = "low"
    body = _send(llm, plain, light=True)
    assert body["reasoning_effort"] == "low", body
