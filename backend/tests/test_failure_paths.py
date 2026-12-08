"""Model failure paths: every way a provider can fail moves on to the next
one, and when all fail the caller gets one typed error, fast."""
import asyncio
import json
import os
import time

import httpx
import pytest

import solus.llm as L
from solus.config import Config, Provider
from solus.llm import LLM, AllProvidersDown


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    real = asyncio.sleep

    async def fast(t, *a, **k):
        await real(0)
    monkeypatch.setattr(L.asyncio, "sleep", fast)


def make(tmp_path, handlers):
    """Providers named p0.. each routed by host to a handler."""
    provs = []
    for i in range(len(handlers)):
        os.environ[f"K_FP{i}"] = "k"
        provs.append(Provider(name=f"p{i}", base_url=f"http://p{i}.test/v1",
                              api_key_env=f"K_FP{i}", model=f"m{i}"))
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=provs,
                 data_dir=str(tmp_path))
    llm = LLM(cfg)

    def route(req):
        i = int(req.url.host[1])
        return handlers[i](req)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(route))
    return llm


def ok(text="fine"):
    body = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 5}}
    return lambda req: httpx.Response(200, json=body)


def sse_ok(text="fine"):
    chunks = [{"choices": [{"delta": {"content": text}}]}]
    s = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
    return lambda req: httpx.Response(200, text=s, headers={
        "content-type": "text/event-stream"})


MSG = [{"role": "user", "content": "hi"}]


def run(c):
    return asyncio.run(asyncio.wait_for(c, 30))


@pytest.mark.parametrize("bad", [
    lambda req: httpx.Response(500, text="boom"),
    lambda req: httpx.Response(503, text="busy"),
    lambda req: httpx.Response(200, text="<html>not json</html>"),
    lambda req: httpx.Response(200, json={"choices": []}),
    lambda req: httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}),
    lambda req: httpx.Response(200, json={"weird": True}),
    lambda req: httpx.Response(401, text="bad key"),
], ids=["500", "503", "html", "no-choices", "empty-content", "no-shape", "401"])
def test_bad_first_provider_falls_to_the_next(tmp_path, bad, monkeypatch):
    monkeypatch.setattr(L, "_RETRY_DELAYS", (0, 0), raising=False)
    llm = make(tmp_path, [bad, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"


def test_connect_error_and_timeout_fall_over(tmp_path):
    def boom(req):
        raise httpx.ConnectError("dns fail")

    def slow(req):
        raise httpx.ReadTimeout("timeout")
    llm = make(tmp_path, [boom, slow, ok("third")])
    assert run(llm.chat(MSG))["content"] == "third"


def test_hung_stream_is_capped_and_falls_over(tmp_path, monkeypatch):
    """A drip-feeding stream resets httpx's read timeout on every chunk,
    so one hung provider request held a front turn 15+ min with no error
    and no watchdog (dogfood 12-08: turn_start, one chain_hold, nothing
    after). The wall-clock cap (p.timeout + _CALL_GRACE) cancels the
    request and the chain moves on."""
    monkeypatch.setattr(L, "_CALL_GRACE", 1)

    async def hang(req):
        await asyncio.Event().wait()     # never answered
        return httpx.Response(200)       # pragma: no cover
    llm = make(tmp_path, [hang, sse_ok("second")])
    for p in llm.cfg.providers:
        p.timeout = 1
    t0 = time.monotonic()
    out = run(llm.chat(MSG, _on_delta=lambda *a: None))
    assert out["content"] == "second"
    assert time.monotonic() - t0 < 20


def test_all_providers_failing_raises_one_typed_error(tmp_path):
    llm = make(tmp_path, [lambda r: httpx.Response(500, text="x"),
                          lambda r: httpx.Response(429, text="slow down")])
    with pytest.raises(AllProvidersDown):
        run(llm.chat(MSG))


def test_stream_truncated_mid_json_falls_over(tmp_path):
    def torn(req):
        return httpx.Response(
            200, text='data: {"choices": [{"delta": {"content": "par',
            headers={"content-type": "text/event-stream"})
    llm = make(tmp_path, [torn, sse_ok("whole")])
    out = run(llm.chat_stream(MSG, on_delta=lambda t: None))
    assert out["content"] == "whole"


def test_stream_with_no_done_marker_still_returns_text(tmp_path):
    chunks = [{"choices": [{"delta": {"content": "hello"}}]}]
    s = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
    llm = make(tmp_path, [lambda r: httpx.Response(
        200, text=s, headers={"content-type": "text/event-stream"})])
    assert run(llm.chat_stream(MSG, on_delta=lambda t: None))["content"] == "hello"


def test_unicode_and_huge_reply_survive(tmp_path):
    text = "\u0645\u0631\u062d\u0628\u0627 \U0001F600 " * 20000
    llm = make(tmp_path, [ok(text)])
    assert run(llm.chat(MSG))["content"] == text


def test_failed_provider_is_skipped_on_the_next_call(tmp_path):
    calls = []

    def bad(req):
        calls.append(1)
        return httpx.Response(429, text="limit", headers={"retry-after": "60"})
    llm = make(tmp_path, [bad, ok("b")])
    run(llm.chat(MSG))
    n = len(calls)
    run(llm.chat(MSG))
    assert len(calls) == n                 # cooling off: not hit again


def test_background_call_benches_a_dead_entry_and_falls_back(tmp_path):
    """Dogfood: the import loop's light ladder was AllProvidersDown for
    40 minutes while the chat ladder stayed healthy. With a pin and an
    aux route, background calls were restricted to two sick entries and
    background failures never cooled them, so every quiet call hit the
    same wall. Background failures now bench an entry for background
    work only, and an empty restricted set falls back to the chain."""
    import time as _time
    dead = lambda r: httpx.Response(429, text="slow down")
    llm = make(tmp_path, [dead, dead, ok("via chain")])
    llm._pin = "p0"
    llm._aux = {"memory": {"provider": "p1"}}
    msgs = [{"role": "user", "content": "hi"}]
    with pytest.raises(AllProvidersDown):
        run(llm.chat(msgs, background=True, task="memory"))
    out = run(llm.chat(msgs, background=True, task="memory"))
    assert out["content"] == "via chain"
    assert llm._down_until.get("p0", 0) < _time.time()  # front ladder intact
