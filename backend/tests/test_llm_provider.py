"""LLM provider pin: the app can shrink the failover chain to one provider."""

import os

from stick.config import Config, Provider
from stick.llm import LLM


def make_llm(tmp_path):
    os.environ["K_ONE"] = "x"
    os.environ.pop("K_TWO", None)
    cfg = Config(
        telegram_token_env="T",
        allowed_users=[1],
        providers=[
            Provider(name="one", base_url="http://x", api_key_env="K_ONE",
                     model="m1"),
            Provider(name="two", base_url="http://y", api_key_env="K_TWO",
                     model="m2"),
        ],
        data_dir=str(tmp_path),
    )
    return LLM(cfg)


def test_pin_narrows_chain(tmp_path):
    llm = make_llm(tmp_path)
    assert llm.pinned() is None
    assert [p.name for p in llm._available()] == ["one"]
    p = llm.pin_provider("two")
    assert p.name == "two" and llm.pinned() == "two"
    # no key on two: the pin falls through to the ready entry
    assert [p.name for p in llm._available()] == ["one"]
    os.environ["K_TWO"] = "y"
    assert [p.name for p in llm._available()] == ["two"]
    llm.pin_provider(None)
    assert llm.pinned() is None
    assert [p.name for p in llm._available()] == ["one", "two"]


def test_pin_unknown_name_raises(tmp_path):
    llm = make_llm(tmp_path)
    try:
        llm.pin_provider("ghost")
        assert False, "expected KeyError"
    except KeyError:
        pass
    assert llm.pinned() is None


def test_provider_states(tmp_path):
    llm = make_llm(tmp_path)
    states = {p["name"]: p for p in llm.provider_states()}
    assert states["one"]["state"] == "ready"
    assert states["two"]["state"] == "no_key"
    assert states["one"]["pinned"] is False
    llm.pin_provider("one")
    states = {p["name"]: p for p in llm.provider_states()}
    assert states["one"]["pinned"] is True
    assert states["one"]["model"] == "m1"
    llm._down_until["one"] = 9e18
    states = {p["name"]: p for p in llm.provider_states()}
    assert states["one"]["state"] == "cooldown"


def test_reasoning_and_usage_helpers():
    from stick import llm as L
    assert L._reasoning_of({"reasoning_content": "think"}) == "think"
    assert L._reasoning_of({"reasoning": "t2"}) == "t2"
    assert L._reasoning_of({"content": "x"}) == ""

    class P:
        name = "nim"
        context = 8000
    u = L._usage_of({"usage": {"prompt_tokens": 90, "completion_tokens": 10,
                               "total_tokens": 100}}, P())
    assert u == {"used": 100, "prompt": 90, "completion": 10,
                 "provider": "nim", "limit": 8000}
    assert L._usage_of({"usage": {}}, P()) == {}


def test_keyed_entry_off_in_the_chain_runs_for_worker_and_aux_only(tmp_path):
    from stick.llm import WORKER_PREF
    os.environ["K_ONE"] = "x"
    os.environ["K_OR"] = "y"
    os.environ.pop("K_NOKEY", None)
    cfg = Config(
        telegram_token_env="T", allowed_users=[1], data_dir=str(tmp_path),
        providers=[
            Provider(name="nim", base_url="http://x", api_key_env="K_ONE",
                     model="m1"),
            Provider(name="openrouter-tinsel", base_url="http://o",
                     api_key_env="K_OR", model="m2", enabled=False),
            Provider(name="or-nokey", base_url="http://p",
                     api_key_env="K_NOKEY", model="m3", enabled=False)])
    llm = LLM(cfg)
    # the failover chain never includes the disabled entry
    assert [p.name for p in llm._available()] == ["nim"]
    tok = WORKER_PREF.set("openrouter-tinsel")
    try:
        assert [p.name for p in llm._available()][0] == "openrouter-tinsel"
    finally:
        WORKER_PREF.reset(tok)
    tok = WORKER_PREF.set("or-nokey")       # no key: still refused
    try:
        assert "or-nokey" not in [p.name for p in llm._available()]
    finally:
        WORKER_PREF.reset(tok)
    st = {s["name"]: s for s in llm.provider_states()}
    assert st["openrouter-tinsel"]["state"] == "disabled"
    assert st["openrouter-tinsel"]["worker_ok"] is True
    assert st["or-nokey"]["worker_ok"] is False
    assert {m["name"]: m["worker_ok"] for m in llm.models_list()}[
        "openrouter-tinsel"] is True


def test_pinned_entry_in_cooldown_falls_through_to_ready_one(tmp_path):
    import time
    os.environ["K_ONE"] = "x"
    os.environ["K_OR"] = "y"
    cfg = Config(
        telegram_token_env="T", allowed_users=[1], data_dir=str(tmp_path),
        providers=[
            Provider(name="nim-main", base_url="http://x",
                     api_key_env="K_ONE", model="m1"),
            Provider(name="openrouter-tinsel", base_url="http://o",
                     api_key_env="K_OR", model="m2")])
    llm = LLM(cfg)
    llm.pin_provider("openrouter-tinsel")
    assert [p.name for p in llm._available()] == ["openrouter-tinsel"]
    assert llm.pin_fell_back is False
    llm._down_until["openrouter-tinsel"] = time.time() + 60   # 429
    assert [p.name for p in llm._available()] == ["nim-main"]
    assert llm.pin_fell_back is True
    llm._down_until.clear()
    assert [p.name for p in llm._available()] == ["openrouter-tinsel"]
    assert llm.pin_fell_back is False


def test_stamp_build_falls_back_to_github_sha_or_fails(tmp_path):
    import shutil, subprocess, sys
    root = tmp_path / "r"
    (root / "scripts").mkdir(parents=True)
    (root / "stick").mkdir()
    shutil.copy("scripts/stamp_build.py", root / "scripts")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GITHUB_SHA", "STICK_BUILD")}
    env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
    bad = subprocess.run([sys.executable, str(root / "scripts/stamp_build.py")],
                         env=env, capture_output=True, text=True)
    assert bad.returncode != 0 and not (root / "stick/BUILD").exists()
    env["GITHUB_SHA"] = "abcdef1234567"
    ok = subprocess.run([sys.executable, str(root / "scripts/stamp_build.py")],
                        env=env, capture_output=True, text=True)
    assert ok.returncode == 0
    assert (root / "stick/BUILD").read_text().strip() == "abcdef1"


def test_openrouter_reasoning_details_are_read_and_requested(tmp_path):
    import stick.llm as L
    d = {"reasoning_details": [
        {"type": "reasoning.text", "text": "step one. "},
        {"type": "reasoning.encrypted", "data": "XXXX"},
        {"type": "reasoning.summary", "summary": "so two."}]}
    assert L._reasoning_of(d) == "step one. so two."
    assert L._reasoning_of({"reasoning": "plain", **d}) == "plain"
    assert L._reasoning_of({"reasoning_details": [{"type": "reasoning.encrypted"}]}) == ""

    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 data_dir=str(tmp_path), providers=[
        Provider(name="openrouter-tinsel", base_url="https://openrouter.ai/api/v1",
                 api_key_env="K_OR", model="m", reasoning_levels=["low", "high"]),
        Provider(name="nim", base_url="http://nim", api_key_env="K_N",
                 model="m")])
    llm = LLM(cfg)
    llm.reasoning_level = "high"
    tok = L.FRONT_REASONING.set(lambda t: None)
    try:
        b = {}
        llm._apply_reasoning(cfg.providers[0], b)
        assert b["include_reasoning"] is True
        assert b["reasoning"] == {"effort": "high"} and b["reasoning_effort"] == "high"
        b = {}
        llm._apply_reasoning(cfg.providers[1], b)
        assert b == {}
    finally:
        L.FRONT_REASONING.reset(tok)
    b = {}                    # a worker / quiet call asks for nothing
    llm._apply_reasoning(cfg.providers[0], b)
    assert b == {}


def _sse(chunks):
    import json as _j
    return "".join("data: " + _j.dumps({"choices": [{"delta": c}]}) + "\n\n"
                   for c in chunks) + "data: [DONE]\n\n"


def test_streamed_reasoning_shapes_emit_events_and_trace(tmp_path):
    """Recorded-shape stream: reasoning as a string, as typed
    reasoning_details blocks (text, summary, encrypted) and as a list of
    parts. Every readable shape emits reasoning; encrypted and empty ones
    emit nothing and the trace shows their shape without content."""
    import asyncio
    import httpx
    import stick.llm as L
    chunks = [
        {"reasoning": "", "content": ""},
        {"reasoning": "Think A. "},
        {"reasoning_details": [{"type": "reasoning.text", "text": "Think B. "}]},
        {"reasoning_details": [{"type": "reasoning.summary",
                                "summary": "Sum C. "}]},
        {"reasoning_details": [{"type": "reasoning.encrypted",
                                "data": "ZZZZ"}]},
        {"reasoning_details": [{"type": "reasoning.text",
                                "content": [{"text": "Part D."}]}]},
        {"content": "answer"},
    ]
    llm = make_llm(tmp_path)
    p = llm.cfg.providers[0]
    p.base_url = "https://openrouter.ai/api/v1"

    def handler(request):
        return httpx.Response(200, text=_sse(chunks),
                              headers={"content-type": "text/event-stream"})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    seen, tr = [], []
    llm.trace_cb = lambda ev, **kw: tr.append((ev, kw))
    tok = L.FRONT_REASONING.set(seen.append)
    os.environ[p.api_key_env] = "k"
    try:
        out = asyncio.run(llm.chat_stream(
            [{"role": "user", "content": "hi"}], on_delta=lambda t: None))
    finally:
        L.FRONT_REASONING.reset(tok)
    assert "".join(seen) == "Think A. Think B. Sum C. Part D."
    assert out["content"] == "answer"
    assert out["reasoning"] == "Think A. Think B. Sum C. Part D."
    ev, kw = [t for t in tr if t[0] == "llm_stream_keys"][0]
    assert kw["include_reasoning"] is True and kw["shapes"]
    assert "Think" not in repr(kw)


# ---------- hedged front start + first-byte timeout (benchmark 2) ----------

def _hedge_llm(tmp_path, fb=18.0):
    os.environ["K_ONE"] = "x"
    os.environ["K_TWO"] = "y"
    cfg = Config(
        telegram_token_env="T", allowed_users=[1],
        providers=[
            Provider(name="one", base_url="http://one.local/v1",
                     api_key_env="K_ONE", model="m1",
                     first_byte_timeout=fb),
            Provider(name="two", base_url="http://two.local/v1",
                     api_key_env="K_TWO", model="m2",
                     first_byte_timeout=fb),
        ],
        data_dir=str(tmp_path),
    )
    return LLM(cfg)


def test_hedge_first_valid_byte_wins_loser_cancelled(tmp_path):
    """benchmark 2: with hedge_delay_s 0 both providers start together;
    the slow one's answer never lands and its stream is cancelled."""
    import asyncio
    import httpx

    async def handler(request):
        host = request.url.host
        if host == "one.local":
            await asyncio.sleep(3)          # slow: must lose the race
            return httpx.Response(
                200, text=_sse([{"content": "slow answer"}]),
                headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, text=_sse([{"content": "fast "}, {"content": "answer"}]),
            headers={"content-type": "text/event-stream"})
    llm = _hedge_llm(tmp_path)
    llm.cfg.hedge_delay_s = 0               # both start: the pure race
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    deltas = []
    t0 = __import__("time").monotonic()
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                               hedge=True, _on_delta=deltas.append))
    dt = __import__("time").monotonic() - t0
    assert out["content"] == "fast answer"
    assert llm.last_served == "two"
    assert dt < 2.5                          # never waited on the loser
    assert "".join(deltas) == "fast answer"  # winner's stream, once, in order
    # the loser carries no failure mark: it was simply slower
    assert "two" not in llm._down_until or \
        llm._down_until.get("two", 0) < __import__("time").time()


def test_first_byte_timeout_cuts_a_dead_server(tmp_path):
    """benchmark 2: a server that accepts and never answers is cut at the
    first-byte deadline, independent of the whole-call timeout."""
    import asyncio
    import httpx

    async def handler(request):
        await asyncio.sleep(5)              # a dead-server hang
        return httpx.Response(
            200, text=_sse([{"content": "too late"}]),
            headers={"content-type": "text/event-stream"})
    llm = _hedge_llm(tmp_path, fb=0.4)
    # one provider only: the first-byte clock applies to solo front calls
    llm.cfg.providers = llm.cfg.providers[:1]
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    t0 = __import__("time").monotonic()
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                             hedge=True, _on_delta=lambda t: None))
        raised = None
    except Exception as e:
        raised = e
    dt = __import__("time").monotonic() - t0
    from stick.llm import AllProvidersDown
    assert isinstance(raised, AllProvidersDown)
    # two attempts (the chain's one bounded same-model retry), each cut
    # at the 0.4s first-byte deadline - never the 120s whole-call cap
    assert dt < 7


def test_hedge_stagger_second_joins_only_after_silence(tmp_path):
    """hedge_delay_s: the second provider starts only after the delay -
    a first provider that answers inside it never spends the second
    one's quota."""
    import asyncio
    import httpx
    hits = []

    async def handler(request):
        hits.append(request.url.host)
        if request.url.host == "one.local":
            await asyncio.sleep(1)          # fast: answers inside the delay
            return httpx.Response(
                200, text=_sse([{"content": "first wins"}]),
                headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, text=_sse([{"content": "second"}]),
            headers={"content-type": "text/event-stream"})
    llm = _hedge_llm(tmp_path)
    llm.cfg.hedge_delay_s = 5
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                               hedge=True, _on_delta=lambda t: None))
    assert out["content"] == "first wins"
    assert llm.last_served == "one"
    assert "two.local" not in hits          # never started


def test_hedge_stagger_second_joins_on_silence(tmp_path):
    """The hedge joins after hedge_delay_s of first-byte silence and a
    hung first provider loses the race."""
    import asyncio
    import httpx
    hits = []

    async def handler(request):
        hits.append(request.url.host)
        if request.url.host == "one.local":
            await asyncio.sleep(30)         # silent: hedged away
            return httpx.Response(
                200, text=_sse([{"content": "too slow"}]),
                headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, text=_sse([{"content": "hedge answered"}]),
            headers={"content-type": "text/event-stream"})
    llm = _hedge_llm(tmp_path)
    llm.cfg.hedge_delay_s = 0.5
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    t0 = __import__("time").monotonic()
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                               hedge=True, _on_delta=lambda t: None))
    dt = __import__("time").monotonic() - t0
    assert out["content"] == "hedge answered"
    assert llm.last_served == "two"
    assert dt < 12                          # never waited on the 30s hang
    assert "one.local" in hits and "two.local" in hits


def test_hedge_both_dead_walks_on_to_the_rest(tmp_path):
    """benchmark 2: both hedged providers missing the first-byte window
    cool down and the chain continues with the next provider."""
    import asyncio
    import httpx
    os.environ["K_THREE"] = "z"
    llm = _hedge_llm(tmp_path, fb=0.3)
    llm.cfg.providers.append(Provider(
        name="three", base_url="http://three.local/v1",
        api_key_env="K_THREE", model="m3", first_byte_timeout=0.3))

    async def handler(request):
        if request.url.host == "three.local":
            return httpx.Response(
                200, text=_sse([{"content": "third answered"}]),
                headers={"content-type": "text/event-stream"})
        await asyncio.sleep(5)
        return httpx.Response(200, text=_sse([{"content": "late"}]),
                              headers={"content-type": "text/event-stream"})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                               hedge=True, _on_delta=lambda t: None))
    assert out["content"] == "third answered"
    assert llm.last_served == "three"
    assert "one" in llm._down_reason and "two" in llm._down_reason


def test_hedge_empty_winner_keeps_the_loser_in_the_chain(tmp_path):
    """A hedge race whose winner answers EMPTY failed alone: the
    cancelled loser stays in the chain. Live 12-09: nim-main streamed
    17k reasoning chars and no content, the race consumed nim-skills
    too, and a trivial front turn fell to the 120b vision model (45s)."""
    import asyncio
    import httpx
    # THE FIXTURE'S OWN PROVIDERS NEED KEYS (12-17). Only K_THREE was set,
    # so one and two were filtered out of the chain for want of a key and
    # the only host ever called was three.local - the test asked for a
    # two-provider race and ran a one-provider chain, so its assertion
    # could never hold. It has been red since the commit that added it
    # (b10fb05f, 12-09) and the product was never at fault.
    os.environ["K_THREE"] = "z"
    os.environ["K_ONE"] = "a"
    os.environ["K_TWO"] = "b"
    cfg = Config(
        telegram_token_env="T", allowed_users=[1],
        providers=[
            Provider(name="one", base_url="http://one.local/v1",
                     api_key_env="K_ONE", model="m1"),
            Provider(name="two", base_url="http://two.local/v1",
                     api_key_env="K_TWO", model="m2"),
            Provider(name="three", base_url="http://three.local/v1",
                     api_key_env="K_THREE", model="m3"),
        ],
        data_dir=str(tmp_path),
    )
    llm = LLM(cfg)
    llm.cfg.hedge_delay_s = 5
    hits = []

    async def handler(request):
        hits.append(request.url.host)
        if request.url.host == "one.local":
            return httpx.Response(
                200, text=_sse([{"content": ""}]),
                headers={"content-type": "text/event-stream"})
        if request.url.host == "two.local":
            return httpx.Response(
                200, text=_sse([{"content": "second"}]),
                headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, text=_sse([{"content": "third"}]),
            headers={"content-type": "text/event-stream"})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                               hedge=True, _on_delta=lambda t: None))
    assert out["content"] == "second"      # the race's loser serves
    assert "three.local" not in hits
    # WHAT THIS TEST DOES NOT PROVE (12-17): with instant mock answers the
    # hedge never fires, so there is no race and the loser is not the
    # race's loser - it is simply the next provider in the chain. Reverting
    # the fix this test was written for (self._hedge_failed = w, llm.py)
    # leaves it green, so it pins the fall-through, not the race. Pinning
    # the timing so both providers are in flight still did not red on that
    # revert; whoever takes it next needs a fixture where the hedge really
    # starts two requests and the winner's empty answer is what cancels.


def test_light_turn_suppresses_reasoning(tmp_path, monkeypatch):
    """A simple-tier (light) front call sends reasoning_effort none to a
    provider that offers it: nemotron's thinking-ON default drowned a
    one-line question in 27s of reasoning_content (live 12-09); with
    none it answers in 0.3s. A non-light front call sends the configured
    default effort too (12-15, see below)."""
    import asyncio
    import httpx
    import json as _json
    from stick.llm import FRONT_REASONING
    cfg = Config(
        telegram_token_env="T", allowed_users=[1],
        providers=[Provider(name="one", base_url="http://one.local/v1",
                            api_key_env="K_ONE", model="m1",
                            reasoning_levels=["none", "low", "high"])],
        data_dir=str(tmp_path),
    )
    # the key the provider needs: without it _available skips the entry and
    # the call raises AllProvidersDown after a 5s retry, which is what a
    # sandbox with a clean environment saw (verifier 12-11).  Set it here so
    # the test states its own environment instead of inheriting a shell's.
    monkeypatch.setenv("K_ONE", "test-key")
    llm = LLM(cfg)
    bodies = []

    async def handler(request):
        bodies.append(_json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "paris"},
                                    "finish_reason": "stop"}],
                       "usage": {"total_tokens": 3}})
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tok = FRONT_REASONING.set(lambda t: None)
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                             light=True))
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                             light=False))
    finally:
        FRONT_REASONING.reset(tok)
    assert bodies[0].get("reasoning_effort") == "none"
    # A NON-LIGHT FRONT CALL NOW SENDS NONE TOO (12-15). This used to assert
    # "reasoning_effort" not in bodies[1] - the non-light call left the
    # provider default alone, which is thinking-on for nemotron: measured
    # live, the same non-light front turn cost 25.3s with 1337 reasoning
    # chunks against 0.6s with none, and made the same tool call either
    # way. The default is Config.front_reasoning_default; an explicit
    # per-chat reasoning_level still wins, and a provider that does not
    # list "none" is untouched (tests/test_front_reasoning_default.py).
    assert bodies[1].get("reasoning_effort") == "none"


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K_N']:
        monkeypatch.setenv(_v, "test-key")


def _delta_chunk(text):
    import json as _j
    return ("data: " + _j.dumps({"choices": [{"delta": {"content": text}}]})
            + "\n\n").encode()


def test_the_first_valid_byte_wins_not_the_first_to_finish(tmp_path):
    """Row 84: the property the name claims, and the one the older case could
    not see.

    test_hedge_first_valid_byte_wins_loser_cancelled has the slow provider
    BOTH first-byte-slow and finish-late, so "first valid byte" and "first to
    finish" pick the same winner and the case passes whichever rule the code
    uses. This one separates them: one answers its first byte in ~0.05s and
    then takes 1.5s to finish; two says nothing until 0.6s and then completes
    at once. The first byte belongs to one, the first FINISHED answer belongs
    to two, so only the byte rule can pick one.
    """
    import asyncio
    import time

    import httpx

    class EarlyFirstByte(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(0.05)
            yield _delta_chunk("early ")
            await asyncio.sleep(1.5)         # first byte early, finish late
            yield _delta_chunk("byte")
            yield b"data: [DONE]\n\n"

    async def handler(request):
        if request.url.host == "one.local":
            return httpx.Response(200, stream=EarlyFirstByte(),
                                  headers={"content-type": "text/event-stream"})
        await asyncio.sleep(0.6)             # silent, then answers at once
        return httpx.Response(
            200, text=_sse([{"content": "late but quick"}]),
            headers={"content-type": "text/event-stream"})

    llm = _hedge_llm(tmp_path)
    llm.cfg.hedge_delay_s = 0                # both start: the pure race
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    events = []
    llm.on_event = lambda kind, **kw: events.append((kind, kw))
    t0 = time.monotonic()
    out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                               hedge=True, _on_delta=lambda t: None))
    dt = time.monotonic() - t0
    assert out["content"] == "early byte", out
    assert llm.last_served == "one", llm.last_served
    # the loser is named in the race record, and is not marked broken for
    # losing: it was cancelled, which is not a fault
    races = [kw for kind, kw in events if kind == "hedge_result"]
    assert races and races[0]["winner"] == "one", events
    assert races[0]["losers"] == ["two"], events
    assert not llm._down_reason.get("two"), llm._down_reason
    assert dt < 2.0, dt


def test_the_first_byte_wins_not_the_first_finished(tmp_path):
    """Row 84's claim in its own words: the first VALID FIRST BYTE wins.

    The race test above has the winner finish first as well, so the poll's
    "a call that FINISHED before the poll" arm picks the same provider and the
    first-byte arm is never exercised: disable it and that test stays green.
    Here one provider starts talking at once and takes half a second to
    finish, the other says nothing and then hands over a whole answer. The
    one already talking is the one he is reading, so it wins, and the loser's
    words never reach the stream.
    """
    import asyncio

    llm = _hedge_llm(tmp_path)
    p1, p2 = llm.cfg.providers
    llm.cfg.hedge_delay_s = 0               # both start together
    seen = []

    async def fake(p, send, tools, max_tokens, on_delta=None, fb=None):
        if p.name == "one":
            fb.set()                        # first byte at once
            await asyncio.sleep(0.5)        # slow to finish
            on_delta("one ")
            return {"content": "from one", "tool_calls": []}
        await asyncio.sleep(0.05)           # silent, then a whole answer
        on_delta("two ")
        return {"content": "from two", "tool_calls": []}

    llm._call_timed = fake
    out, winner = asyncio.run(llm._hedged(
        p1, p2, [{"role": "user", "content": "hi"}], None, 64,
        on_delta=seen.append))
    assert winner == "one", winner
    assert out["content"] == "from one", out
    assert "".join(seen) == "one ", seen
