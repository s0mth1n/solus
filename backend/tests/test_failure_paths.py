"""Model failure paths: every way a provider can fail moves on to the next
one, and when all fail the caller gets one typed error, fast."""
import asyncio
import json
import os
import time
from datetime import datetime, timezone

import httpx
import pytest

from clockpin import pin_clock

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


class DripServer:
    """A real SSE endpoint that sends one chunk and then only keepalive
    comments, forever - the drip-feed that resets httpx's read timeout on
    every chunk and so defeats a plain read timeout (dogfood 12-08: a turn
    held the stream 8+ min past the cap behind one of these)."""

    def __init__(self, interval=2):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.disconnects = []
        self.connects = []

        class H(BaseHTTPRequestHandler):
            def do_POST(inner_self):
                self.connects.append(time.monotonic())
                inner_self.send_response(200)
                inner_self.send_header("content-type", "text/event-stream")
                inner_self.send_header("connection", "keep-alive")
                inner_self.end_headers()
                chunk = (b'data: {"choices": [{"delta": {"content": "he"}}]}'
                         b'\n\n')
                try:
                    inner_self.wfile.write(chunk)
                    inner_self.wfile.flush()
                    while True:
                        time.sleep(interval)
                        inner_self.wfile.write(b": keepalive\n\n")
                        inner_self.wfile.flush()
                except OSError:
                    # the client cancelled and closed the socket
                    self.disconnects.append(time.monotonic())

            def log_message(self, *a):
                pass
        ThreadingHTTPServer.daemon_threads = True
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_real_drip_stream_is_capped_and_falls_over(tmp_path, monkeypatch):
    """The dogfood repro against a real drip server (no mock on the drip
    path): the wall-clock cap must cancel the stream, close the socket,
    and fall over to the next provider."""
    # prove the real httpx, not the research-loop stub that buffers whole
    # bodies and can never exercise a live stream (parent 12-08)
    # a real installed httpx, not a patched one: Debian installs into
    # dist-packages, so this guard used to stop the test on every Debian box
    assert any(d in (httpx.__file__ or "")
               for d in ("site-packages", "dist-packages")), httpx.__file__
    monkeypatch.setattr(L, "_CALL_GRACE", 1)
    drip = DripServer()
    ok_body = {"choices": [{"message": {"content": "second"},
                            "finish_reason": "stop"}],
               "usage": {"total_tokens": 5}}
    llm = make(tmp_path, [lambda req: httpx.Response(200, json=ok_body),
                          lambda req: httpx.Response(200, json=ok_body)])
    # provider 0 -> the real drip server, provider 1 -> the mock transport
    llm.cfg.providers[0].base_url = drip.url
    for p in llm.cfg.providers:
        p.timeout = 2
    real_client = httpx.AsyncClient()
    mock = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json=ok_body)))

    class Split:
        def stream(self, method, url, **kw):
            c = real_client if "127.0.0.1" in url else mock
            return c.stream(method, url, **kw)

        async def post(self, url, **kw):
            c = real_client if "127.0.0.1" in url else mock
            return await c.post(url, **kw)

    llm._client = Split()
    t0 = time.monotonic()
    try:
        out = run(llm.chat(MSG, _on_delta=lambda *a: None))
        assert out["content"] == "second"
        assert time.monotonic() - t0 < 25
        # the cap cancelled the drip stream and closed the socket
        deadline = time.monotonic() + 10
        while not drip.disconnects and time.monotonic() < deadline:
            time.sleep(0.5)
        assert drip.disconnects, "drip socket still held after the cap"
    finally:
        drip.stop()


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


def test_permanent_4xx_no_retry_no_cooldown(tmp_path):
    """A 404/409/413/422 or a non-context 400 advances at once: no
    same-model retry, no ladder cooldown, next provider called."""
    calls = {"n": 0}

    def h404(req):
        calls["n"] += 1
        return httpx.Response(404, json={"error": {"message":
                                "model xyz not found on openrouter"}})
    llm = make(tmp_path, [h404, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 1                      # no same-model retry
    assert "p0" not in llm._down_until or True  # see retired bench below
    # 404 with "not found" benches the entry 24h, not the ladder
    assert llm._down_until.get("p0", 0) > time.time() + 80000
    assert "retired" in llm._down_reason.get("p0", "")


def test_openrouter_removed_model_benches_a_day(tmp_path):
    """tinsel-alpha, withdrawn 12-09: OpenRouter's actual removal words
    must hit the retired bench. 'no longer available' / 'no provider
    serves' never matched the old mark, so a dead pin was retried every
    turn."""
    calls = {"n": 0}

    def h404(req):
        calls["n"] += 1
        return httpx.Response(404, json={"error": {"message":
            "No endpoints found for this model. This model is no longer "
            "available on OpenRouter: no provider serves this model "
            "anymore"}})
    llm = make(tmp_path, [h404, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert llm._down_until.get("p0", 0) > time.time() + 80000
    assert "retired" in llm._down_reason.get("p0", "")
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 1                  # dead entry never retried


def test_daily_cap_429_benches_until_midnight(tmp_path, monkeypatch):
    """OpenRouter's free pool caps at 50 requests/day account-wide: the
    free-models-per-day 429 is a day cap, not a per-minute blip, so the
    entry sits out until the UTC-midnight reset instead of retrying
    every turn.

    PINNED (#392, 12-21): this read the real clock, so it was red for one
    hour of every UTC day and green the rest of it. The pin is 23:30Z, the
    hour it used to fail in, so the assertions below bite every run.
    """
    pin_clock(monkeypatch, datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc))
    calls = {"n": 0}

    def hcap(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {
            "message": "Rate limit exceeded: free-models-per-day"}})
    llm = make(tmp_path, [hcap, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    # NAMED AS A CAP, NOT AS A DURATION (12-17). The exact sentence was pinned
    # before the reason began carrying what the provider said - "daily cap,
    # back at UTC midnight: Rate limit exceeded: free-models-per-day" - which is
    # a deliberate diagnostic, and the test beside this one already asserts a
    # provider's own words in the same dict ("retired"). What this test is for
    # is that a day cap is named as one instead of as "429 for 60s", so that is
    # what it holds: the composed sentence leads, and the duration reading does
    # not appear.
    _why = llm._down_reason.get("p0", "")
    assert _why.startswith("daily cap, back at UTC midnight"), _why
    assert "429 for" not in _why, _why
    assert llm._down_until.get("p0", 0) > time.time() + 30
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 1                  # not retried on the next turn


def test_a_day_cap_is_named_as_one_at_2330Z(tmp_path, monkeypatch):
    """#392: the class comes from the provider's words, not from the number.

    In the last hour before UTC midnight _daily_cap_wait answers less than an
    hour, and the sentence was classified from that duration (`ra >= 3600`),
    so a provider that said "free-models-per-day" came out as "429 for 1800s"
    for one hour a day. 23:30Z is the case the three older tests cannot
    express: outside the window they pass on the broken code.
    """
    pin_clock(monkeypatch, datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc))
    calls = {"n": 0}

    def hcap(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {
            "message": "Rate limit exceeded: free-models-per-day"}})
    llm = make(tmp_path, [hcap, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    _why = llm._down_reason.get("p0", "")
    assert _why.startswith("daily cap, back at UTC midnight"), _why
    assert "429 for" not in _why, _why
    # THE WAIT IS THE RESET THE DAY HAS LEFT, NOT A DAY (#392): at 23:30Z the
    # provider is back at UTC midnight, half an hour later. Asserting a wait
    # above an hour here would bench a provider that had already recovered,
    # which is the defect this test keeps out.
    _left = llm._down_until.get("p0", 0) - time.time()
    assert 0 < _left <= 3600, _left
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 1                  # not retried on the next turn


def test_a_transient_429_is_still_a_429(tmp_path, monkeypatch):
    """The control for #392: nothing was reclassified wholesale.

    Same pinned clock as the day-cap test above, so the only difference
    between the two is what the provider said.
    """
    pin_clock(monkeypatch, datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc))

    def h429(req):
        return httpx.Response(
            429, json={"error": {"message": "Rate limit reached for requests"}},
            headers={"retry-after": "43"})
    llm = make(tmp_path, [h429, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    _why = llm._down_reason.get("p0", "")
    assert _why.startswith("429 for "), _why
    assert "daily cap" not in _why, _why


def test_permanent_409_no_cooldown(tmp_path):
    calls = {"n": 0}

    def h409(req):
        calls["n"] += 1
        return httpx.Response(409, json={"error": "conflict"})
    llm = make(tmp_path, [h409, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 1
    assert "p0" not in llm._down_until          # healthy provider, no bench


def test_chain_exhaust_keeps_the_4xx_words(tmp_path):
    def h422(req):
        return httpx.Response(422, json={"error": {"message":
                                "unprocessable: bad temperature"}})
    llm = make(tmp_path, [h422])
    try:
        run(llm.chat(MSG))
        raise AssertionError("should raise")
    except L.AllProvidersDown as e:
        assert "unprocessable" in str(e)


def test_400_context_wording_still_maps_to_context_too_long(tmp_path):
    seen = {"n": 0}

    def h400(req):
        seen["n"] += 1
        return httpx.Response(400, json={"error": {"message":
                                "maximum context length exceeded"}})
    llm = make(tmp_path, [h400])
    try:
        run(llm.chat(MSG))
        raise AssertionError("should raise")
    except L._ContextTooLong:
        pass
    assert seen["n"] == 1


def test_400_content_filter_is_permanent_never_retried(tmp_path):
    seen = {"n": 0}

    def h400(req):
        seen["n"] += 1
        return httpx.Response(400, json={"error": {"message":
                                "content_filter: blocked"}})
    llm = make(tmp_path, [h400, ok("ok2")])
    out = run(llm.chat(MSG))
    assert out["content"] == "ok2"
    assert seen["n"] == 1


def test_loop_freeze_during_drip_dumps_and_recovers(tmp_path, monkeypatch):
    """dogfood 12-08 repro: a drip stream in flight plus a synchronous
    freeze on the event loop. The watchdog thread (outside the loop)
    must dump stacks during the freeze, and once the loop unfreezes the
    turn must end instead of hanging past its cap forever."""
    import threading
    assert any(d in (httpx.__file__ or "")
               for d in ("site-packages", "dist-packages")), httpx.__file__
    monkeypatch.setattr(L, "_CALL_GRACE", 1)
    drip = DripServer()
    ok_body = {"choices": [{"message": {"content": "second"},
                            "finish_reason": "stop"}],
               "usage": {"total_tokens": 5}}
    llm = make(tmp_path, [lambda req: httpx.Response(200, json=ok_body)])
    llm.cfg.providers[0].base_url = drip.url
    llm.cfg.providers[0].timeout = 2
    real_client = httpx.AsyncClient()
    llm._client = real_client
    cfg = llm.cfg
    cfg.front_timeout = 6
    from solus.agent import Solus
    from solus.store import Store
    from test_core import FakeTG
    app = Solus(cfg, Store(cfg.data_dir), llm, FakeTG())
    app._loop_lag_limit = 0.5
    app._loop_hb = time.monotonic()
    wd = threading.Thread(target=app._loop_watchdog_thread, daemon=True)
    wd.start()

    async def main():
        hb = asyncio.create_task(app._loop_heartbeat_loop())
        t0 = time.monotonic()

        async def freeze():
            # freeze once the turn's stream is in flight
            while not drip.connects:
                if time.monotonic() - t0 > 30:
                    return
                await asyncio.sleep(0.1)
            time.sleep(5)          # synchronous freeze on the loop
        fz = asyncio.create_task(freeze())
        await app.handle({"text": "hi", "message_id": 1})
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            live = [t for t in app._front_tasks if not t.done()]
            if drip.connects and not live:
                break
            await asyncio.sleep(0.5)
        assert drip.connects, "drip stream never started"
        assert time.monotonic() - t0 < 45, "turn hung past the freeze"
        fz.cancel()
        hb.cancel()
    try:
        run(main())
    finally:
        app._stopping = True
        wd.join(timeout=5)
        drip.stop()
    body = open(os.path.join(app.cfg.data_dir, "loopdump.log")).read()
    assert "loop stalled" in body and "Current thread" in body


def test_hung_call_never_retried_in_place(tmp_path, monkeypatch):
    """A call that burned long seconds before failing is no blip: the
    chain advances to the next provider instead of retrying the same
    model for another capped span (live dogfood 12-09: a hung attempt
    retried in place doubled a front stall into a 247s answer)."""
    calls = {"n": 0}

    def hslow(req):
        calls["n"] += 1
        clock["off"] += 95.0          # the call burned 95s before dying
        raise httpx.ConnectError("hung then dropped")

    clock = {"off": 0.0}
    real_mono = time.monotonic
    monkeypatch.setattr(L.time, "monotonic",
                        lambda: real_mono() + clock["off"])
    llm = make(tmp_path, [hslow, ok("second")])
    t0 = real_mono()
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 1                  # no in-place retry of a hang
    assert real_mono() - t0 < 10            # no 2-5s retry sleep either


def test_fast_blip_still_retries_in_place(tmp_path, monkeypatch):
    """A failure inside 20s is the transient blip the bounded same-model
    retry exists for: one retry, then the next provider."""
    calls = {"n": 0}

    def hblip(req):
        calls["n"] += 1
        raise httpx.ConnectError("refused")

    llm = make(tmp_path, [hblip, ok("second")])
    out = run(llm.chat(MSG))
    assert out["content"] == "second"
    assert calls["n"] == 2                  # fast blip: one retry, move on


def test_light_lane_429_fails_over_at_once(tmp_path):
    """A simple-tier (light) call never waits out a 429 retry window:
    the next provider answers faster (live 12-09: zai overload 429s on
    the light lane cost a 2-5s retry plus a second 429 every turn)."""
    calls = {"n": 0}

    def h429(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {
            "code": "1305", "message": "temporarily overloaded"}})

    llm = make(tmp_path, [h429, ok("via chain")])
    out = run(llm.chat(MSG, light=True))
    assert out["content"] == "via chain"
    assert calls["n"] == 1                  # no in-place retry, light lane


def test_light_turn_disables_zai_thinking(tmp_path):
    """GLM-4.5's documented thinking switch goes out on light calls to
    z.ai-shaped providers; heavier calls leave the default alone."""
    import json as _json
    from solus.llm import FRONT_REASONING
    bodies = []

    def hcap(req):
        bodies.append(_json.loads(req.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "paris"},
                         "finish_reason": "stop"}],
            "usage": {"total_tokens": 3}})

    os.environ["K_ZAIB"] = "k"
    from solus.config import Config, Provider
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[Provider(
                     name="zai", base_url="https://api.z.ai/api/paas/v4",
                     api_key_env="K_ZAIB", model="glm-4.5-flash")],
                 data_dir=str(tmp_path))
    llm2 = LLM(cfg)
    llm2._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: hcap(req)))
    tok = FRONT_REASONING.set(lambda t: None)
    try:
        run(llm2.chat(MSG, light=True))
        run(llm2.chat(MSG, light=False))
    finally:
        FRONT_REASONING.reset(tok)
    assert bodies[0].get("thinking") == {"type": "disabled"}
    assert "thinking" not in bodies[1]
