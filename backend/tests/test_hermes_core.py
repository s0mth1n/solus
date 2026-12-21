"""Backend for the app's Hermes parity: model list and per-chat default,
reasoning level and streamed reasoning events, command catalog, context
tokens and usage totals."""

import asyncio
import inspect
import json
import re
from types import SimpleNamespace

import httpx

from solus.agent import Solus, CHAT_SESSION
from solus.config import Provider
from solus.llm import LLM, FRONT_REASONING
from solus.store import Store


def run(c):
    return asyncio.run(c)


def P(name, **kw):
    kw.setdefault("base_url", "https://api.example.com/v1")
    kw.setdefault("api_key_env", "K_" + name)
    kw.setdefault("model", name + "-m")
    return Provider(name=name, **kw)


def mk_llm(provs):
    llm = object.__new__(LLM)
    llm.cfg = SimpleNamespace(providers=provs)
    llm._down_until, llm._pin, llm.last_served = {}, None, None
    llm.last_usage, llm.last_reasoning = {}, ""
    llm.reasoning_level = ""
    llm.fast = False
    llm.usage_store = None
    llm.totals = {"requests": 0, "prompt": 0, "completion": 0, "total": 0,
                  "by_provider": {}, "since": 1.0}
    llm._win_min, llm._win_day = {}, {}
    # the cache and native-route memos are set in __init__, which this
    # fixture skips with object.__new__: a hand-built LLM has to carry them
    # or the first cache decision raises instead of deciding (12-16)
    llm._no_cache, llm._no_native = set(), set()
    return llm


def mk_agent(tmp_path, provs):
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a.llm = mk_llm(provs)
    a.trace = lambda *x, **k: None
    a.emitted = []
    a._emit_app = lambda t, **kw: a.emitted.append((t, kw))
    return a


PROVS = [P("fast", free=True, context=32000),
         P("deep", reasoning_levels=["low", "high"], context=128000),
         P("keyless", keyless=True, model="x:free"),
         P("limited", rpm=10)]


def test_models_list_has_price_levels_context(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    out = a._app_models("list")
    rows = {m["name"]: m for m in out["models"]}
    assert rows["fast"]["price"] == "free" and rows["fast"]["context"] == 32000
    assert rows["deep"]["price"] == "paid"
    assert rows["deep"]["reasoning_levels"] == ["low", "high"]
    assert rows["keyless"]["price"] == "free"
    assert rows["limited"]["price"] == "free"
    assert rows["deep"]["provider"] == "api.example.com"
    assert out["default"] is None and out["reasoning_level"] == ""


def test_default_model_pins_persists_and_reapplies(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    out = a._app_models("set", {"default": "deep"})
    assert out["default"] == "deep" and a.llm.pinned() == "deep"
    assert out["reasoning_levels"] == ["low", "high"]
    assert a._app_models("set", {"default": "nope"}) is None
    # restart: a fresh agent on the same store re-applies it
    b = object.__new__(Solus)
    b.store, b.llm = a.store, mk_llm(PROVS)
    b._apply_chat_settings()
    assert b.llm.pinned() == "deep"
    a._app_models("set", {"default": None})
    assert a.llm.pinned() is None
    assert a._app_models("list")["default"] is None


def test_stale_pin_dropped_when_the_entry_left_the_config(tmp_path):
    """A pinned provider renamed out of the config must not leave the
    stale name in chat_settings, where it would resurrect on the next
    settings save (dogfood: renamed front entry, old pin persisted)."""
    a = mk_agent(tmp_path, PROVS)
    a._app_models("set", {"default": "deep"})
    b = object.__new__(Solus)
    b.store, b.llm = a.store, mk_llm([p for p in PROVS
                                      if p.name != "deep"])
    b._apply_chat_settings()
    assert b.llm.pinned() is None
    assert b._chat_settings() == {}        # stale pin dropped, not kept


def test_reasoning_level_validated_against_the_model(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    a._app_models("set", {"default": "deep"})
    out = a._app_models("set", {"reasoning_level": "high"})
    assert out["reasoning_level"] == "high" and a.llm.reasoning_level == "high"
    bad = a._app_models("set", {"reasoning_level": "ultra"})
    assert bad["error"] and bad["levels"] == ["high", "low"]
    assert a.llm.reasoning_level == "high"               # unchanged
    # switching to a model without that level drops it
    out = a._app_models("set", {"default": "fast"})
    assert out["reasoning_level"] == "" and a.llm.reasoning_level == ""


def test_reasoning_level_only_sent_to_providers_that_list_it():
    llm = mk_llm(PROVS)
    llm.reasoning_level = "high"
    body = {}
    llm._apply_reasoning(PROVS[1], body)
    assert body == {}                       # not the front chat (HC-2)
    tok = FRONT_REASONING.set(lambda t: None)
    try:
        llm._apply_reasoning(PROVS[1], body)
        assert body == {"reasoning_effort": "high"}
        body = {}
        llm._apply_reasoning(PROVS[0], body)
        assert body == {}
        llm.reasoning_level = ""
        llm._apply_reasoning(PROVS[1], body)
        assert body == {}
    finally:
        FRONT_REASONING.reset(tok)


def test_streamed_reasoning_reaches_the_callback_and_request():
    sse = "".join(
        "data: " + json.dumps(c) + "\n\n" for c in (
            {"choices": [{"delta": {"reasoning_content": "think A"}}]},
            {"choices": [{"delta": {"reasoning_content": " think B"}}]},
            {"choices": [{"delta": {"content": "answer"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 7, "completion_tokens": 2,
                       "total_tokens": 9}})) + "data: [DONE]\n\n"
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, text=sse,
                              headers={"content-type": "text/event-stream"})
    llm = mk_llm(PROVS)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm.reasoning_level = "low"
    got, deltas = [], []
    tok = FRONT_REASONING.set(got.append)
    try:
        out = run(llm._call_stream(
            PROVS[1], [{"role": "user", "content": "x"}],
            None, None, deltas.append))
    finally:
        FRONT_REASONING.reset(tok)
    assert got == ["think A", " think B"] and deltas == ["answer"]
    assert out["content"] == "answer" and out["reasoning"] == "think A think B"
    assert isinstance(out["reasoning_ms"], int) and out["reasoning_ms"] >= 0
    assert seen["body"]["reasoning_effort"] == "low"


def test_reasoning_event_type_is_registered():
    from solus.appapi import EVENT_TYPES, HISTORY_TYPES
    assert "reasoning" in EVENT_TYPES and "reasoning" not in HISTORY_TYPES


def test_the_catalog_is_telegrams_two_and_the_app_shows_none(tmp_path):
    """Two names, Telegram only (F, 12-21, the owner's rule of 13:35).

    This used to assert `_commands()` held the catalog, because the app
    palette and /help were built from it. The spec now says the app palette
    is EMPTY and the Telegram menu carries /start and /help, so the two are
    measured as the two different things they are: COMMANDS is the Telegram
    menu, and _commands() is what the app reads.
    """
    a = mk_agent(tmp_path, PROVS)
    assert [c[0] for c in Solus.COMMANDS] == ["/start", "/help"], (
        Solus.COMMANDS)
    assert a._commands() == {"commands": []}, a._commands()


def test_usage_totals_accumulate_per_provider():
    llm = mk_llm(PROVS)
    llm._record_usage(PROVS[0], {"usage": {"prompt_tokens": 10,
                                           "completion_tokens": 5,
                                           "total_tokens": 15}})
    llm._record_usage(PROVS[1], {"usage": {"prompt_tokens": 4,
                                           "completion_tokens": 1}})
    t = llm.totals
    assert (t["requests"], t["prompt"], t["completion"], t["total"]) == (
        2, 14, 6, 20)
    assert t["by_provider"]["fast"]["total"] == 15
    assert t["by_provider"]["deep"]["total"] == 5


def test_context_uses_provider_prompt_count_else_estimate(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    assert a._context_info() is None                 # window unknown
    a.llm.last_served = "deep"
    a.store.add_message(CHAT_SESSION, "user", "x" * 400)
    ctx = a._context_info()
    assert ctx == {"used_tokens": 100, "full_tokens": 128000,
                   "source": "estimate"}
    a.llm.last_usage = {"used": 900, "prompt": 800, "completion": 100,
                        "provider": "deep", "limit": 128000}
    ctx = a._context_info()
    assert ctx["used_tokens"] == 800 and ctx["source"] == "provider"


def test_status_carries_context_and_usage_totals(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    a.cfg = SimpleNamespace(data_dir=str(tmp_path))
    a.llm.last_served = "deep"
    out = run(a._app_control("status"))
    assert out["usage_totals"]["requests"] == 0 and out["context"]
    assert out["paused"] is False


def test_http_models_and_commands(tmp_path):
    from tests.test_appapi import make, req
    a = mk_agent(tmp_path / "a", PROVS)
    a.cfg = SimpleNamespace(data_dir=str(tmp_path))

    async def go():
        api, _ = make(tmp_path / "b", on_models=a._app_models,
                      on_control=a._app_control)
        await api.start()
        out = {}
        out["list"] = await req(api, "GET", "/v1/models")
        out["set"] = await req(api, "POST", "/v1/models",
                               {"default": "deep", "reasoning_level": "low"})
        out["bad"] = await req(api, "POST", "/v1/models",
                               {"reasoning_level": "ultra"})
        out["unk"] = await req(api, "POST", "/v1/models",
                               {"default": "ghost"})
        out["empty"] = await req(api, "POST", "/v1/models", {})
        out["type"] = await req(api, "POST", "/v1/models", {"default": 3})
        out["cmds"] = await req(api, "GET", "/v1/commands")
        out["cmdpost"] = await req(api, "POST", "/v1/commands", {})
        await api.stop()
        return {k: (s, json.loads(b)) for k, (s, b) in out.items()}
    o = run(go())
    assert o["list"][0] == 200 and len(o["list"][1]["models"]) == 4
    assert o["set"][1]["default"] == "deep"
    assert o["set"][1]["reasoning_level"] == "low"
    assert o["bad"][0] == 400 and o["unk"][0] == 404
    assert o["empty"][0] == 400 and o["type"][0] == 400
    # the app's command list is empty by design (F, 12-21): two commands,
    # Telegram only, so GET /v1/commands answers 200 with nothing in it
    assert o["cmds"][0] == 200 and o["cmds"][1]["commands"] == [], o["cmds"]
    assert o["cmdpost"][0] == 405


def test_worker_call_gets_no_reasoning_callback_or_level():
    """HC-1/HC-2: outside the front chat's own call nothing is emitted and
    the chat's level is not applied."""
    sse = "data: " + json.dumps(
        {"choices": [{"delta": {"reasoning_content": "secret plan"}}]}) \
        + "\n\ndata: " + json.dumps(
        {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}
    ) + "\n\ndata: [DONE]\n\n"
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, text=sse,
                              headers={"content-type": "text/event-stream"})
    llm = mk_llm(PROVS)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm.reasoning_level = "high"
    run(llm._call_stream(PROVS[1], [{"role": "user", "content": "x"}],
                         None, None, lambda t: None))
    assert "reasoning_effort" not in seen["body"]


def test_reasoning_batches_and_redacts():
    from solus.agent import _ReasoningBatch

    async def go():
        out = []
        b = _ReasoningBatch(lambda t, **kw: out.append(kw["text"]), 0.05)
        for ch in ("filler " * 20, "key sk-", "abcdefghijklmnopqrstuvwxyz",
                   " more"):
            b.add(ch)
        await asyncio.sleep(0.15)
        b.add(" tail")
        b.flush()
        return out
    out = run(go())
    assert len(out) == 2
    assert "abcdefghijklmnop" not in "".join(out)
    assert "[redacted]" in "".join(out) and out[1].endswith("tail")


def test_reasoning_events_have_their_own_ring(tmp_path):
    from tests.test_appapi import make
    from solus import appapi
    api, _ = make(tmp_path)
    first = api.emit("approval", id="a1", text="run?") \
        if "approval" in appapi.EVENT_TYPES else api.emit("reply", text="hi")
    for i in range(appapi.MAX_REASONING + 50):
        api.emit("reasoning", text=f"t{i}")
    evs = api.events_since(0, 1000)
    kinds = [e["type"] for e in evs]
    assert kinds.count("reasoning") == appapi.MAX_REASONING
    assert kinds[0] != "reasoning" and evs[0]["seq"] == first
    assert evs[-1]["text"] == f"t{appapi.MAX_REASONING + 49}"


def test_bad_level_does_not_pin_the_provider(tmp_path):
    """HC-3."""
    a = mk_agent(tmp_path, PROVS)
    out = a._app_models("set", {"default": "deep",
                                "reasoning_level": "ultra"})
    assert out["error"]
    assert a.llm.pinned() is None
    assert a._chat_settings() == {}
    out = a._app_models("set", {"default": "deep",
                                "reasoning_level": "high"})
    assert out["default"] == "deep" and out["reasoning_level"] == "high"


def test_provider_post_updates_chat_settings(tmp_path):
    """HC-4: one source of truth."""
    a = mk_agent(tmp_path, PROVS)
    a._app_models("set", {"default": "deep", "reasoning_level": "high"})
    out = run(a._app_provider("set", "fast"))
    assert out["pinned"] == "fast"
    assert a._chat_settings() == {"model": "fast"}
    assert a.llm.reasoning_level == ""
    assert a._app_models("list")["default"] == "fast"
    run(a._app_provider("set", None))
    assert a._chat_settings() == {}
    assert a._app_models("list")["default"] is None


def test_the_app_palette_is_empty_and_telegrams_menu_is_safe(tmp_path):
    """HC-5's app gate refused the catalog's not-mobile-safe names.

    With the app palette empty (F, 12-21) there is nothing for it to refuse,
    so what is pinned is the two surfaces as they are: the app reads nothing,
    and the Telegram menu holds /start and /help in the form the Bot API
    takes.
    """
    from solus import telegram as _tg
    a = mk_agent(tmp_path, PROVS)
    assert a._commands() == {"commands": []}, a._commands()
    menu = _tg.bot_commands(Solus.COMMANDS)
    assert [c["command"] for c in menu] == ["start", "help"], menu


def test_fast_mode_light_and_no_reasoning_level(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    out = a._app_models("set", {"default": "deep", "reasoning_level": "high"})
    assert out["fast"] is False
    out = a._app_models("set", {"fast": True})
    assert out["fast"] is True and a.llm.fast is True
    assert a._app_models("set", {"fast": "yes"})["error"]
    assert a.llm.fast is True
    tok = FRONT_REASONING.set(lambda t: None)
    try:
        body = {}
        a.llm._apply_reasoning(PROVS[1], body)
        assert body == {}                    # fast: no reasoning level
        a._app_models("set", {"fast": False})
        a.llm._apply_reasoning(PROVS[1], body)
        assert body == {"reasoning_effort": "high"}
    finally:
        FRONT_REASONING.reset(tok)
    # persisted and re-applied at boot
    a._app_models("set", {"fast": True})
    b = object.__new__(Solus)
    b.store, b.llm = a.store, mk_llm(PROVS)
    b._apply_chat_settings()
    assert b.llm.fast is True


def test_fast_forces_light_on_front_chat_calls(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    seen = {}

    async def inner(msgs, **kw):
        seen.update(kw)
        return {"content": "x"}
    a._chat_inner = inner
    a.llm.fast = True
    run(a._chat([], _stream_app=True))
    assert seen["light"] is True
    seen.clear()
    a.llm.fast = False
    run(a._chat([], _stream_app=True))
    assert "light" not in seen
    a.llm.fast = True
    seen.clear()
    run(a._chat([]))                         # not the front chat
    assert "light" not in seen


def test_http_new_session_and_fast(tmp_path):
    from tests.test_appapi import make, req
    a = mk_agent(tmp_path / "a", PROVS)
    a.cfg = SimpleNamespace(data_dir=str(tmp_path))
    a._front_tasks, a._queued, a._pending_steer = set(), set(), None
    a._pending = lambda *x, **k: None
    a._recovery_pending = False
    a._decor = lambda *x, **k: None
    a._summarize_session = lambda rows: ""
    for i in range(6):
        a.store.add_message(CHAT_SESSION, "user", f"m{i}")

    async def go():
        api, _ = make(tmp_path / "b", on_models=a._app_models,
                      on_control=a._app_control)
        await api.start()
        o = {}
        o["new"] = await req(api, "POST", "/v1/session/new", {})
        o["newget"] = await req(api, "GET", "/v1/session/new")
        o["fast"] = await req(api, "POST", "/v1/models", {"fast": True})
        o["badfast"] = await req(api, "POST", "/v1/models", {"fast": 1})
        await api.stop()
        return {k: (s, json.loads(b)) for k, (s, b) in o.items()}
    o = run(go())
    assert o["new"][0] == 200 and o["new"][1]["boundary"] is True
    assert len(a.store.history(CHAT_SESSION, 10)) == 6   # nothing cleared
    assert o["newget"][0] == 405
    assert o["fast"][1]["fast"] is True and o["badfast"][0] == 400


def test_unknown_slash_text_falls_through_to_chat(tmp_path):
    """HC-7: only a KNOWN unsafe command is refused for the app."""
    a = mk_agent(tmp_path, PROVS)
    sent = []

    async def send(t, *x, **k):
        sent.append(t)
    a.tg = SimpleNamespace(send=send)
    for txt in ("/etc/hosts: how do I read this", "/usr/bin/env foo",
                "/whatever"):
        assert run(a._command(txt, {"source": "app"})) is False
    assert sent == []


def test_secret_split_across_timer_flush_is_redacted():
    """HC-8: the timer holds back the tail, so a key cut in two by a flush
    still goes out whole and redacted."""
    from solus.agent import _ReasoningBatch

    async def go():
        out = []
        b = _ReasoningBatch(lambda t, **kw: out.append(kw["text"]), 0.05)
        b.add("word " * 20 + "the key is sk-abcdefghij")
        await asyncio.sleep(0.12)                 # timer flush
        b.add("klmnopqrstuvwxyz0123 and done")
        b.flush()                                  # turn end
        return out
    out = run(go())
    joined = "".join(out)
    assert "abcdefghij" not in joined and "klmnopqrst" not in joined
    assert "[redacted]" in joined and "and done" in joined
    assert len(out) == 2 and "sk-" not in out[0]


def test_short_text_held_until_turn_end():
    from solus.agent import _ReasoningBatch

    async def go():
        out = []
        b = _ReasoningBatch(lambda t, **kw: out.append(kw["text"]), 0.05)
        b.add("short thought")
        await asyncio.sleep(0.12)
        mid = list(out)
        b.flush()
        return mid, out
    mid, out = run(go())
    assert mid == [] and out == ["short thought"]


def _bare_session_agent(tmp_path):
    a = mk_agent(tmp_path, PROVS)
    a._front_tasks, a._queued, a._pending_steer = set(), set(), None
    a._recovery_pending = False
    a.pend_calls = []
    a._pending = lambda *x, **k: a.pend_calls.append(x)
    a.decorated = []
    a._decor = lambda c: (a.decorated.append(1), c.close())
    a._summarize_session = lambda rows: _noop()
    return a


async def _noop():
    return None


def test_new_session_cancels_front_turn_and_old_session_gets_the_draft(
        tmp_path):
    """HC-9: a front turn in flight is cancelled and awaited before the
    clear; its partial draft lands in the archived chat, never the new one."""
    a = _bare_session_agent(tmp_path)
    a._pending_steer = {"text": "x"}
    for i in range(5):
        a.store.add_message(CHAT_SESSION, "user", f"m{i}")

    async def go():
        started = asyncio.Event()

        async def turn():
            a._front_tasks.add(asyncio.current_task())
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                a.store.add_message(CHAT_SESSION, "assistant",
                                    "draft [stopped]")
                raise
        t = asyncio.create_task(turn())
        await started.wait()
        parked = asyncio.create_task(asyncio.sleep(30))
        a._queued.add(parked)
        archived = await a._new_session()
        return archived, t, parked
    archived, t, parked = run(go())
    assert archived is True and t.cancelled() and parked.cancelled()
    assert a.store.history(CHAT_SESSION, 20) == []        # new chat empty
    arch = [r[0] for r in a.store.db.execute(
        "SELECT content FROM history_archive").fetchall()]
    assert "draft [stopped]" in arch and len(arch) == 6
    assert a._pending_steer is None and a.pend_calls
    assert a._recovery_pending is True and a.decorated == [1]


def test_short_chat_is_archived_but_not_summarized(tmp_path):
    """HC-10."""
    a = _bare_session_agent(tmp_path)
    a.store.add_message(CHAT_SESSION, "user", "hi")
    a.store.add_message(CHAT_SESSION, "assistant", "hello")
    assert run(a._new_session()) is True
    assert a.decorated == []
    n = a.store.db.execute("SELECT count(*) FROM history_archive").fetchone()
    assert n[0] == 2
    assert run(a._new_session()) is False                  # empty: nothing


def test_archive_and_clear_is_one_transaction(tmp_path):
    """HC-11: a failing archive leaves the chat untouched."""
    st = Store(str(tmp_path))
    for i in range(3):
        st.add_message(CHAT_SESSION, "user", f"m{i}")
    st.db.execute("DROP TABLE history_archive")
    st.db.commit()
    try:
        st.archive_and_clear(CHAT_SESSION)
        raise AssertionError("expected failure")
    except Exception as e:
        assert not isinstance(e, AssertionError)
    assert len(st.history(CHAT_SESSION, 10)) == 3


def test_summary_failure_is_logged(tmp_path):
    """HC-12."""
    a = mk_agent(tmp_path, PROVS)
    logged = []
    a.trace = lambda ev, **k: logged.append(ev)

    async def boom(*x, **k):
        raise RuntimeError("down")
    a.llm.chat = boom
    run(Solus._summarize_session(a, [{"role": "user", "content": "hello"}]))
    assert "session_summary_failed" in logged


def test_open_key_block_is_held_across_timer_flush():
    """HC-8 residual: a BEGIN without its END stays buffered."""
    from solus.agent import _ReasoningBatch

    async def go():
        out = []
        b = _ReasoningBatch(lambda t, **kw: out.append(kw["text"]), 0.05)
        b.add("here it is -----BEGIN PRIVATE KEY----- " + "MIIB " * 40)
        await asyncio.sleep(0.12)
        mid = list(out)
        b.add("-----END PRIVATE KEY----- thanks")
        b.flush()
        return mid, out
    mid, out = run(go())
    assert all("MIIB" not in m for m in mid)
    assert "MIIB" not in "".join(out) and "[redacted]" in "".join(out)


def test_redact_pem_linear_and_complete():
    """Many BEGIN lines and no END must stay fast; a truncated block is
    redacted from its header; PGP blocks match."""
    import time as _t
    from solus.redact import redact, PEM_CAP
    big = "-----BEGIN RSA PRIVATE KEY-----\n" * 20000
    t0 = _t.perf_counter()
    out = redact(big)
    assert _t.perf_counter() - t0 < 0.1
    assert "BEGIN" not in out and "[redacted]" in out
    # a whole block, header to footer
    pem = ("note\n-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANB\nabc=\n"
           "-----END PRIVATE KEY-----\nafter")
    out = redact(pem)
    assert "MIIEv" not in out and out.startswith("note") \
        and out.endswith("after")
    # truncated: no END, header to end of text
    out = redact("log\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1r")
    assert "b3BlbnNz" not in out and out.startswith("log")
    # no END and longer than the cap: redacted up to the cap only
    out = redact("-----BEGIN PRIVATE KEY-----\n" + "A" * (PEM_CAP + 500)
                 + "\nnormal tail")
    assert out.endswith("A" * 400 + "\nnormal tail") and "BEGIN" not in out
    # PGP
    out = redact("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBF\n"
                 "-----END PGP PRIVATE KEY BLOCK-----")
    assert "lQOYBF" not in out
    # a public key is not touched
    pub = "-----BEGIN PUBLIC KEY-----\nMIIB\n-----END PUBLIC KEY-----"
    assert redact(pub) == pub


def test_straggler_cannot_write_into_the_new_session(tmp_path):
    """A turn that ignores cancellation past the wait writes nothing into
    the new chat (session generation check)."""
    from solus.store import TURN_GEN
    a = _bare_session_agent(tmp_path)
    for i in range(4):
        a.store.add_message(CHAT_SESSION, "user", f"m{i}")

    async def go():
        started = asyncio.Event()
        release = asyncio.Event()

        async def stubborn():
            tok = TURN_GEN.set(a.store.session_gen)
            a._front_tasks.add(asyncio.current_task())
            started.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass                      # refuses to die
            a.store.add_message(CHAT_SESSION, "assistant", "late write")
            TURN_GEN.reset(tok)
        t = asyncio.create_task(stubborn())
        await started.wait()
        import solus.agent as ag
        orig = asyncio.wait

        async def quick(ts, timeout=None):
            return await orig(ts, timeout=0.05)
        ag.asyncio.wait = quick
        try:
            await a._new_session()
        finally:
            ag.asyncio.wait = orig
        release.set()
        await t
    run(go())
    assert a.store.history(CHAT_SESSION, 10) == []
    # the next real turn still writes
    a.store.add_message(CHAT_SESSION, "user", "fresh")
    assert len(a.store.history(CHAT_SESSION, 10)) == 1


def test_new_session_files_a_resumable_session_and_resume_bumps_gen(tmp_path):
    """Merge with sessions: /new and POST /v1/session/new go through
    archive_session(key=...), so the chat is listed and resumable; a
    chat the owner never spoke in is cleared but not filed."""
    a = _bare_session_agent(tmp_path)
    for i in range(3):
        a.store.add_message(CHAT_SESSION, "user", f"question {i}")
    assert run(a._new_session()) is True
    lst = a.store.list_sessions()
    keys = [x["id"] for x in lst["sessions"]
            if x["id"].startswith("chat-")]
    assert len(keys) == 1
    g0 = a.store.session_gen
    out = a.store.resume_session(keys[0])
    assert out and out["resumed"]["id"] == keys[0]
    assert a.store.session_gen == g0 + 1
    assert len(a.store.history(CHAT_SESSION, 10)) == 3
    a.store.clear_session(CHAT_SESSION)
    a.store.add_message(CHAT_SESSION, "assistant", "proactive only")
    n0 = a.store.db.execute("SELECT count(*) FROM history_archive").fetchone()
    assert run(a._new_session()) is True
    assert a.store.history(CHAT_SESSION, 10) == []
    n1 = a.store.db.execute("SELECT count(*) FROM history_archive").fetchone()
    assert n1[0] == n0[0] + 1               # kept, not lost
    assert run(a._new_session()) is False   # empty chat: nothing to do


def test_assistant_only_chat_is_archived_not_lost(tmp_path):
    st = Store(str(tmp_path))
    st.add_message(CHAT_SESSION, "assistant", "reminder: call mum")
    assert st.archive_and_clear(CHAT_SESSION, key="chat-1") == 1
    assert st.history(CHAT_SESSION, 10) == []
    rows = st.db.execute("SELECT content FROM history_archive "
                         "WHERE session='chat-1'").fetchall()
    assert [r[0] for r in rows] == ["reminder: call mum"]


def test_redact_keeps_pagination_oauth_and_ssh_user():
    from solus.redact import redact
    keep = ["https://app.com/cb?code=4%2F0AX&state=1",
            "https://x.com/t?sid=42&auth=1&sig=ok&session=7",
            "git clone ssh://git@github.com/org/repo.git"]
    for u in keep:
        assert redact(u) == u, u
    long = "A1b2C3d4E5f6G7h8I9j0"
    for q in ("key", "code", "sid", "auth", "sig", "session"):  # key: any length too
        out = redact(f"https://x.com/p?{q}={long}&n=1")
        assert long not in out and "n=1" in out, q
    assert "hunter2" not in redact("https://bob:hunter2@host/x")
    assert "sk_live_0123456789abcdefghij" not in redact(
        "https://sk_live_0123456789abcdefghij@host/x")
    assert "abc" not in redact("https://x.com/p?api_key=abc&n=1")
    assert "tok123" not in redact("https://x.com/p?token=tok123")


def test_resume_survives_an_open_write(tmp_path):
    """The BEGIN must not raise after an uncommitted write."""
    st = Store(str(tmp_path))
    for i in range(2):
        st.add_message(CHAT_SESSION, "user", f"q{i}")
    st.archive_session(CHAT_SESSION, key="chat-9")
    st.clear_session(CHAT_SESSION)
    st.db.execute("INSERT INTO kv(k, v) VALUES ('probe', '1') "
                  "ON CONFLICT(k) DO UPDATE SET v=excluded.v")
    out = st.resume_session("chat-9")
    assert out and out["resumed"]["id"] == "chat-9"
    assert len(st.history(CHAT_SESSION, 10)) == 2


def test_the_host_provider_keys_are_not_in_any_tests_world(tmp_path, monkeypatch):
    """verifier 12-12: test_http_models_and_commands expected 4 models and got
    6 in file order, one of them "key-nvidia" with an empty model, because
    sync_catalog() adds a provider for every provider key the ENVIRONMENT
    holds. It passed alone and failed in file order: the difference was the
    machine, not the code. The autouse fixture removes those keys for every
    test, so no test's world includes the host's.

    The second half keeps the mechanism honest: with a key set inside a test,
    the extra provider really is created, so the fixture is what stops it
    rather than the feature being dead."""
    import os
    from solus import providerenv as pe
    leaked = [k for k in pe.ENDPOINTS if os.environ.get(k)]
    assert not leaked, "the host's provider keys reached a test: " + str(leaked)

    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-value")
    a = mk_agent(tmp_path, PROVS)
    a.sync_catalog()
    names = [p.name for p in a.llm.cfg.providers]
    assert any(n.startswith("key-") for n in names), names
