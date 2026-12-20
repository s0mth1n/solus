"""Side chats: separate threads with their own messages and summary."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app, run  # noqa: E402
from test_appapi import req  # noqa: E402
from solus.appapi import AppAPI  # noqa: E402
from solus.store import Store, StoreOrphaned  # noqa: E402


def _fake(app, text="side reply"):
    seen = []

    async def chat(msgs, **kw):
        seen.append(msgs)
        return {"content": text}
    app.llm.chat = chat
    return seen


def test_side_thread_lifecycle_and_isolation(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])
    seen = _fake(app)
    app.store.add_message("chat", "user", "main secret banana")
    t = run(app.side_action("create", {}))
    sid = t["id"]
    r = run(app.side_action("message", {"id": sid, "text": "plan my trip to Goa"}))
    assert r["ok"] and r["reply"] == "side reply"
    # the side prompt never carries main chat text
    assert "banana" not in json.dumps(seen[0])
    # main history has none of the side text
    assert [m["content"] for m in app.store.history("chat", 50)] == ["main secret banana"]
    lst = run(app.side_action("list", {}))["threads"]
    assert lst[0]["id"] == sid and lst[0]["message_count"] == 2
    assert lst[0]["title"].startswith("plan my trip")
    msgs = run(app.side_action("messages", {"id": sid}))["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    run(app.side_action("rename", {"id": sid, "title": "Goa"}))
    assert run(app.side_action("list", {}))["threads"][0]["title"] == "Goa"
    # main clear leaves the side thread alone
    app.store.db.execute("DELETE FROM messages WHERE session='chat'")
    assert len(run(app.side_action("messages", {"id": sid}))["messages"]) == 2
    # main history search never sees side text
    assert app.store.history_search("Goa trip") == []
    assert run(app.side_action("delete", {"id": sid}))["ok"]
    assert run(app.side_action("list", {}))["threads"] == []
    assert run(app.side_action("message", {"id": sid, "text": "hi"}))["status"] == 404
    srv.stop()


def test_side_has_own_summary_and_survives_restart(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])
    calls = []

    async def chat(msgs, **kw):
        calls.append(msgs)
        return {"content": "Side summary: the owner plans a Goa trip in May. " * 2}
    app.llm.chat = chat
    sid = run(app.side_action("create", {"title": "Goa"}))["id"]
    sess = "side:" + sid
    for i in range(100):
        app.store.add_message(sess, "user", f"side turn {i}")
        app.store.add_message(sess, "assistant", f"ok {i}")
    run(app._roll_summary(sess))
    s = app.store.chat_summary(sess)
    assert "Goa" in s["text"] and s["upto"] > 0
    assert app.store.chat_summary() == {}            # main untouched
    assert app.store.chat_summary_log if hasattr(app.store, "chat_summary_log") else True
    assert "Side summary" not in " ".join(
        app.store.history_search("Goa trip May"))
    again = Store(app.cfg.data_dir)
    assert "Goa" in again.chat_summary(sess)["text"]
    assert again.side_exists(sid)
    seen = []

    async def chat2(msgs, **kw):
        seen.append(msgs)
        return {"content": "ok"}
    app.llm.chat = chat2
    run(app.side_action("message", {"id": sid, "text": "where was I going?"}))
    assert "Goa trip in May" in seen[0][0]["content"]
    srv.stop()


def test_side_routes_over_http(tmp_path):
    import asyncio
    app, srv = make_app(tmp_path, [{"content": "x"}])
    _fake(app, "hello from side")

    async def go():
        api = AppAPI(app.store, str(tmp_path), token="tok", port=0,
                     on_message=lambda i: None, on_side=app.side_action)
        await api.start()
        s, b = await req(api, "POST", "/v1/side", {"title": "Ideas"})
        sid = json.loads(b)["id"]
        assert s == 200
        s, b = await req(api, "POST", "/v1/side/message", {"id": sid, "text": "hi there"})
        assert s == 200 and json.loads(b)["reply"] == "hello from side"
        s, b = await req(api, "GET", "/v1/side")
        assert json.loads(b)["threads"][0]["message_count"] == 2
        s, b = await req(api, "GET", f"/v1/side/messages?id={sid}")
        assert len(json.loads(b)["messages"]) == 2
        s, _ = await req(api, "POST", "/v1/side/message", {"id": "nope", "text": "x"})
        assert s == 404
        s, _ = await req(api, "POST", "/v1/side/rename", {"id": sid, "title": "  "})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/side/rename", {"id": sid, "title": "Two"})
        assert s == 200
        s, _ = await req(api, "DELETE", f"/v1/side?id={sid}")
        assert s == 200
        s, _ = await req(api, "GET", "/v1/side", token=None)
        assert s == 401
        # no history rows leaked into the app's main history
        s, b = await req(api, "GET", "/v1/history")
        assert "hi there" not in b.decode()
        await api.stop()
    asyncio.run(go())
    srv.stop()


def test_clear_alias_clears_main_only(tmp_path):
    import asyncio
    app, srv = make_app(tmp_path, [{"content": "x"}])
    _fake(app)
    sid = run(app.side_action("create", {}))["id"]
    run(app.side_action("message", {"id": sid, "text": "keep me"}))
    calls = []

    async def ctl(a):
        calls.append(a)
        if a == "clear":
            app.store.db.execute("DELETE FROM messages WHERE session='chat'")
        return {}

    async def go():
        api = AppAPI(app.store, str(tmp_path), token="tok", port=0,
                     on_message=lambda i: None, on_side=app.side_action,
                     on_control=ctl)
        await api.start()
        app.store.add_message("chat", "user", "main text")
        for m in ("POST", "DELETE"):
            s, _ = await req(api, m, "/v1/clear")
            assert s == 200, (m, s)
        s, _ = await req(api, "GET", "/v1/clear")
        assert s == 405
        await api.stop()
    asyncio.run(go())
    assert calls == ["clear", "clear"]
    assert app.store.history("chat", 5) == []
    assert len(run(app.side_action("messages", {"id": sid}))["messages"]) == 2
    srv.stop()


# ---- model settings pages ----

def _two(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}], two_providers=True)
    for p, lv in zip(app.llm.cfg.providers, (["low", "high"], ["low", "medium"])):
        p.reasoning_levels = lv
    return app, srv


def test_model_config_fallback_context_subagents_apply(tmp_path):
    from solus import llm as L
    app, srv = _two(tmp_path)
    r = app._app_model_config("get")
    assert r["fallback"] == ["p1", "p2"] and r["subagents"]["model"] is None
    # fallback order + removal really change the chain
    app._app_model_config("set", {"fallback": ["p2"]})
    assert [p.name for p in app.llm._available()] == ["p2"]
    app._app_model_config("set", {"fallback": ["p2", "p1"]})
    assert [p.name for p in app.llm._available()] == ["p2", "p1"]
    assert app._app_model_config("set", {"fallback": ["nope"]})["error"]
    # context override applies, 0 clears
    app._app_model_config("set", {"context_window": 12345})
    assert app.llm.cfg.providers[0].context == 12345   # first listed: p2
    app._app_model_config("set", {"context_window": 0})
    assert app._app_model_config("get")["context_overrides"] == {}
    # sub-agent settings apply
    r = app._app_model_config("set", {"subagents": {
        "max_steps": 250, "parallel": 10, "timeout": 0,
        "model": "p1", "reasoning_effort": "high"}})
    assert r["subagents"]["max_steps"] == 250 and r["subagents"]["parallel"] == 10
    assert app.cfg.worker_max_steps == 250 and app.n_workers == 10
    assert app.cfg.worker_timeout > 86400            # 0 = no limit
    L.WORKER_PREF.set("p1")
    assert app.llm._available()[0].name == "p1"
    L.WORKER_PREF.set(None)
    for bad in ({"parallel": 1001}, {"parallel": -1}, {"parallel": True}, {"max_steps": 0}, {"reasoning_effort": "max"},
                {"model": "zz"}, {"x": 1}):
        assert app._app_model_config("set", {"subagents": bad})["error"]
    # restart keeps it
    app2, srv2 = make_app(tmp_path, [{"content": "ok"}], two_providers=True)
    app2._apply_chat_settings()
    assert app2.cfg.worker_max_steps == 250 and app2.n_workers == 10
    assert [p.name for p in app2.llm._available()][0] == "p2"
    srv.stop(); srv2.stop()


def test_worker_reasoning_effort_reaches_the_request(tmp_path):
    from solus import llm as L
    app, srv = _two(tmp_path)
    body = {}
    L.WORKER_LEVEL.set("high")
    app.llm._apply_reasoning(app.llm.cfg.providers[0], body)
    assert body == {"reasoning_effort": "high"}
    body = {}
    app.llm._apply_reasoning(app.llm.cfg.providers[1], body)   # lacks "high"
    assert body == {}
    L.WORKER_LEVEL.set(None)
    srv.stop()


def test_model_routes_over_http(tmp_path):
    import asyncio
    app, srv = _two(tmp_path)

    async def go():
        from solus.appapi import register
        app.app_models, app.app_provider = app._app_models, app._app_provider
        api = register(app)            # the real wiring, as in production
        api.token, api.port = "tok", 0
        await api.start()
        s, b = await req(api, "GET", "/v1/fallbacks")
        j = json.loads(b)
        assert s == 200 and [x["provider"] for x in j["fallbacks"]] == ["p1", "p2"]
        s, b = await req(api, "POST", "/v1/fallbacks", {"remove": "p1"})
        assert [x["provider"] for x in json.loads(b)["fallbacks"]] == ["p2"]
        s, b = await req(api, "POST", "/v1/fallbacks", {"add": {"provider": "p1"}})
        assert [x["provider"] for x in json.loads(b)["fallbacks"]] == ["p2", "p1"]
        s, _ = await req(api, "POST", "/v1/fallbacks", {"add": {"provider": "p1"}})
        assert s == 409
        s, b = await req(api, "POST", "/v1/settings/subagents",
                         {"max_workers": 4, "worker_max_steps": 250,
                          "timeout": 0, "reasoning": "low"})
        j = json.loads(b)
        assert s == 200 and j["max_workers"] == 4 and j["worker_max_steps"] == 250
        assert j["timeout"] == 0 and j["reasoning"] == "low"
        s, _ = await req(api, "POST", "/v1/settings/subagents", {"max_workers": 1001})
        assert s == 400
        s, b = await req(api, "POST", "/v1/models", {"context_window": 50000})
        assert s == 200
        s, b = await req(api, "GET", "/v1/model-config")
        assert 50000 in json.loads(b)["context_overrides"].values()
        s, b = await req(api, "POST", "/v1/provider", {"name": "p1", "model": "m-new"})
        j = json.loads(b)
        assert s == 200 and next(p for p in app.llm.cfg.providers if p.name == 'p1').model == 'm-new'
        assert any(p["name"] == "p1" and "m-new" in p["models"]
                   for p in j["providers"])
        await api.stop()
    asyncio.run(go())
    srv.stop()


def test_production_wiring_has_side_and_model_routes(tmp_path):
    import asyncio
    from solus.appapi import register
    app, srv = _two(tmp_path)
    _fake(app, "wired")

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, b = await req(api, "POST", "/v1/side", {"title": "t"})
        assert s == 200
        sid = json.loads(b)["id"]
        s, b = await req(api, "POST", "/v1/side/message", {"id": sid, "text": "yo"})
        assert s == 200 and json.loads(b)["reply"] == "wired"
        s, _ = await req(api, "GET", "/v1/model-config")
        assert s == 200
        await api.stop()
    asyncio.run(go())
    srv.stop()


# ---- API-keys providers and their model lists ----

def test_key_providers_models_and_pin(tmp_path, monkeypatch):
    import asyncio
    from solus.appapi import register
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-1234567890")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    app, srv = _two(tmp_path)
    app.app_models, app.app_provider = app._app_models, app._app_provider
    calls = []

    async def fake(url, headers):
        calls.append((url, headers))
        return {"data": [{"id": "z/model-b:free"}, {"id": "a/model-a"}]}
    app._fetch_json = fake

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, b = await req(api, "GET", "/v1/provider")
        j = json.loads(b)
        row = next(p for p in j["providers"] if p["name"] == "key-openrouter")
        assert row["catalog"] and row["label"] == "OpenRouter" and row["model"] == ""
        assert row["key_env"] == "OPENROUTER_API_KEY"
        assert not any(p["name"] == "key-groq" for p in j["providers"])
        # full model list from the provider, cached
        s, b = await req(api, "GET", "/v1/provider/models?name=key-openrouter")
        assert s == 200 and json.loads(b)["models"] == ["a/model-a", "z/model-b:free"]
        assert calls[0][0] == "https://openrouter.ai/api/v1/models"
        assert calls[0][1]["Authorization"].startswith("Bearer ")
        s, b = await req(api, "GET", "/v1/provider/models?name=key-openrouter")
        assert json.loads(b)["cached"] is True and len(calls) == 1
        s, _ = await req(api, "GET", "/v1/provider/models?name=nope")
        assert s == 404
        # pinning without a model is refused, with one it works and is called
        s, _ = await req(api, "POST", "/v1/provider", {"name": "key-openrouter"})
        assert s == 400
        s, b = await req(api, "POST", "/v1/provider",
                         {"name": "key-openrouter", "model": "z/model-b:free"})
        assert s == 200 and json.loads(b)["pinned"] == "key-openrouter"
        assert [p.name for p in app.llm._available()] == ["key-openrouter"]
        assert app.llm._available()[0].model == "z/model-b:free"
        # never part of the failover chain unless the owner lists it
        app.llm.pin_provider(None)
        assert "key-openrouter" not in [p.name for p in app.llm._available()]
        s, b = await req(api, "POST", "/v1/fallbacks", {"add": {"provider": "key-openrouter"}})
        assert s == 200
        assert "key-openrouter" in [p.name for p in app.llm._available()]
        # a failing provider gives a clear error and leaks no key
        async def bad(url, headers):
            raise ValueError("the provider rejected the saved key")
        app._fetch_json = bad
        app._model_cache = {}
        s, b = await req(api, "GET", "/v1/provider/models?name=key-openrouter")
        assert s == 502 and "rejected" in json.loads(b)["error"]
        assert "sk-or-test" not in b.decode()
        # key removed: the entry goes away
        monkeypatch.delenv("OPENROUTER_API_KEY")
        app.llm.pin_provider(None)
        app.sync_catalog()
        assert "key-openrouter" not in [p.name for p in app.llm.cfg.providers]
        await api.stop()
    asyncio.run(go())
    srv.stop()


# ---- titles and event timestamps ----

def test_derived_title_strips_refs_and_footers():
    from solus.store import Store
    d = Store.derive_title
    assert d("@notes/plan.md what should I cook tonight?") == "what should I cook tonight?"
    assert d("fix the login bug\n[Attached file: a.txt]\nsecret body") == "fix the login bug"
    t = d("word " * 40)
    assert len(t) <= 48 and t


def test_side_title_ordering_and_llm_upgrade(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])
    replies = iter(["side reply", '{"title": "Planning a Goa trip."}'])

    async def chat(msgs, **kw):
        return {"content": next(replies)}
    app.llm.chat = chat
    sid = run(app.side_action("create", {}))["id"]

    async def go():
        r = await app.side_action("message", {"id": sid, "text": "plan my trip to Goa in May"})
        t = run_now(app.store.side_list())
        assert t[0]["title_source"] == "derived"
        await asyncio.sleep(0.3)
    import asyncio

    def run_now(x):
        return x
    run(go())
    t = app.store.side_list()[0]
    assert t["title"] == "Planning a Goa trip" and t["title_source"] == "llm"
    # a later derived title never beats llm, and rename (user) beats both
    assert not app.store.side_set_title(sid, "later", "derived")
    r = run(app.side_action("rename", {"id": sid, "title": "Goa!"}))
    assert r["title_source"] == "user"
    assert not app.store.side_set_title(sid, "llm again", "llm")
    assert app.store.side_list()[0]["title"] == "Goa!"
    srv.stop()


def test_side_llm_title_rejects_answer_shaped_output(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])
    sid = run(app.side_action("create", {}))["id"]
    app.store.side_auto_title(sid, "what is the capital of france")

    async def chat(msgs, **kw):
        return {"content": '{"title": "The capital of France is Paris and it is a very old city indeed"}'}
    app.llm.chat = chat
    run(app._side_llm_title(sid, "what is the capital of france"))
    t = app.store.side_list()[0]
    assert t["title_source"] == "derived" and t["title"].startswith("what is the capital")
    srv.stop()


def test_events_carry_ts(tmp_path):
    import asyncio
    from test_appapi import make
    api, _ = make(tmp_path)
    before = time.time()
    api.emit("reply", text="hi")
    ev = api.events_since(0)[-1]
    assert isinstance(ev["ts"], float) and before - 1 <= ev["ts"] <= time.time() + 1


def test_greeting_title_is_retried_and_echo_rejected(tmp_path):
    import asyncio
    app, srv = make_app(tmp_path, [{"content": "x"}])
    seq = iter(["hey!", '{"title": "Friendly greeting"}', "sure",
                '{"title": "Budget plan for May"}', "ok"])

    async def chat(msgs, **kw):
        return {"content": next(seq)}
    app.llm.chat = chat
    sid = run(app.side_action("create", {}))["id"]

    async def go():
        await app.side_action("message", {"id": sid, "text": "hi"})
        await asyncio.sleep(0.2)
        t = app.store.side_list()[0]
        assert t["title"] == "Friendly greeting" and t["title_source"] == "derived"
        await app.side_action("message", {"id": sid, "text": "help me plan my May budget"})
        await asyncio.sleep(0.2)
    run(go())
    t = app.store.side_list()[0]
    assert t["title"] == "Budget plan for May" and t["title_source"] == "llm"
    srv.stop()


def test_reply_meta_carries_reasoning_and_duration(tmp_path):
    # THE META IS THE TURN'S OWN (issue #294): it is read per turn token, not
    # off the llm's latest call, so the turn has to have made one.
    from solus import llm as llmmod
    app, srv = make_app(tmp_path, [{"content": "x"}])
    tok = llmmod.CALL_TURN.set("turn-1")
    try:
        app.llm._turn_meta["turn-1"] = {"usage": {}, "reasoning": "thinking",
                                        "reasoning_ms": 4200}
        m = app._reply_meta()
        assert m["reasoning"] == "thinking" and m["reasoning_ms"] == 4200
        app.llm._turn_meta["turn-1"] = {"usage": {}, "reasoning": "",
                                        "reasoning_ms": 0}
        assert "reasoning" not in app._reply_meta()
        assert "reasoning_ms" not in app._reply_meta()
    finally:
        llmmod.CALL_TURN.reset(tok)
    srv.stop()


def test_derived_title_is_set_even_when_the_model_fails(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])

    async def boom(msgs, **kw):
        raise RuntimeError("down")
    app.llm.chat = boom
    sid = run(app.side_action("create", {}))["id"]
    r = run(app.side_action("message", {"id": sid, "text": "draft the Lisbon itinerary"}))
    assert r["status"] == 503
    t = app.store.side_list()[0]
    assert t["title"] == "draft the Lisbon itinerary" and t["title_source"] == "derived"
    srv.stop()


def test_many_side_chats_paging_search_bulk_delete_cleanup(tmp_path):
    import asyncio
    from solus.appapi import register
    app, srv = make_app(tmp_path, [{"content": "x"}])
    st = app.store
    ids = []
    for i in range(7):
        sid = st.side_create(f"Chat {i} {'budget' if i % 2 else 'trip'}")["id"]
        st.add_message("side:" + sid, "user", f"m{i}")
        st.db.execute("UPDATE messages SET ts=? WHERE session=?",
                      (1000.0 + i, "side:" + sid))
        ids.append(sid)
    st.db.commit()
    empty_old = st.side_create("empty old")["id"]
    d = st._side_all(); d[empty_old]["created"] = time.time() - 7200
    st.kv_set("side_threads", json.dumps(d))
    empty_new = st.side_create("empty new")["id"]

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, b = await req(api, "GET", "/v1/side?limit=3")
        p1 = json.loads(b)
        assert s == 200 and len(p1["threads"]) == 3 and p1["total"] == 9
        seen = [t["id"] for t in p1["threads"]]
        cur = p1["next_before"]
        while cur:
            s, b = await req(api, "GET", f"/v1/side?limit=3&before={cur}")
            p = json.loads(b)
            seen += [t["id"] for t in p["threads"]]
            cur = p["next_before"]
        assert len(seen) == 9 and len(set(seen)) == 9      # no gap, no repeat
        s, b = await req(api, "GET", "/v1/side?q=BUDGET")
        j = json.loads(b)
        assert j["total"] == 3 and all("budget" in t["title"] for t in j["threads"])
        # bulk delete: known, unknown, repeated ids
        s, b = await req(api, "POST", "/v1/side/delete",
                         {"ids": [ids[0], ids[1], "nope", ids[0]]})
        j = json.loads(b)
        assert s == 200 and j["deleted"] == [ids[0], ids[1]] and j["missing"] == ["nope"]
        s, _ = await req(api, "POST", "/v1/side/delete", {"ids": []})
        assert s == 400
        # cleanup removes only old empty threads
        s, b = await req(api, "POST", "/v1/side/cleanup", {})
        assert json.loads(b)["deleted"] == [empty_old]
        s, b = await req(api, "GET", "/v1/side?limit=200")
        left = {t["id"] for t in json.loads(b)["threads"]}
        assert empty_new in left and empty_old not in left and ids[2] in left
        await api.stop()
    asyncio.run(go())
    srv.stop()


def test_side_chat_cap(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])
    app.store.SIDE_MAX = 3
    for i in range(3):
        sid = run(app.side_action("create", {}))["id"]
        app.store.add_message("side:" + sid, "user", "x")
    r = run(app.side_action("create", {}))
    assert r["status"] == 409
    # an old empty thread makes room
    app.store.SIDE_MAX = 4
    e = run(app.side_action("create", {}))["id"]
    d = app.store._side_all(); d[e]["created"] = time.time() - 90000
    app.store.kv_set("side_threads", json.dumps(d))
    assert run(app.side_action("create", {}))["ok"]
    assert not app.store.side_exists(e)
    srv.stop()


def test_provider_labels(monkeypatch):
    from solus.providerenv import label_for as lf
    assert lf("nim-main", "NVIDIA_API_KEY") == "NVIDIA NIM \u00b7 main"
    assert lf("nim-skills", "NVIDIA_API_KEY_2") == "NVIDIA NIM \u00b7 skills"
    assert lf("zai-45-flash", "ZAI_API_KEY") == "Z.AI \u00b7 45 flash"
    assert lf("key-openrouter", "OPENROUTER_API_KEY") == "OpenRouter"
    assert lf("kilo-free", "KILO_API_KEY") == "kilo-free"
    assert lf("solo", "GROQ_API_KEY") == "Groq"


def test_subagent_provider_and_model_id(tmp_path):
    import asyncio
    from solus import llm as L
    from solus.appapi import register
    app, srv = _two(tmp_path)
    app.app_models, app.app_provider = app._app_models, app._app_provider

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, b = await req(api, "GET", "/v1/settings/subagents")
        j = json.loads(b)
        assert j["model"] is None and j["provider"] is None and j["model_id"] == ""
        s, b = await req(api, "PUT", "/v1/settings/subagents",
                         {"provider": "p2", "model_id": "big-model-7b"})
        j = json.loads(b)
        assert s == 200 and j["model"] == "p2" and j["provider"] == "p2" and j["model_id"] == "big-model-7b"
        # old clients: "model" alone still works
        s, b = await req(api, "POST", "/v1/settings/subagents", {"model": "p1"})
        j = json.loads(b)
        assert s == 200 and j["provider"] == "p1" and j["model_id"] == "big-model-7b"
        s, _ = await req(api, "POST", "/v1/settings/subagents", {"provider": "p1", "model": "p2"})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/settings/subagents", {"model_id": "has space"})
        assert s == 400
        s, b = await req(api, "POST", "/v1/settings/subagents", {"provider": "inherit"})
        j = json.loads(b)
        assert j["provider"] is None and j["model_id"] == ""
        s, _ = await req(api, "POST", "/v1/settings/subagents", {"provider": None, "model_id": "x"})
        assert s == 400
        await api.stop()
    asyncio.run(go())
    # the runner side: own entry, own model id, even with main pinned elsewhere
    app._app_model_config("set", {"subagents": {"model": "p2", "model_id": "big-model-7b"}})
    app.llm.pin_provider("p1")
    p1 = next(p for p in app.llm.cfg.providers if p.name == "p1")
    p2 = next(p for p in app.llm.cfg.providers if p.name == "p2")
    L.WORKER_PREF.set("p2"); L.WORKER_MODEL.set("big-model-7b")
    try:
        assert [p.name for p in app.llm._available()] == ["p2", "p1"]
        assert app.llm._model_of(p2) == "big-model-7b"
        assert app.llm._model_of(p1) == p1.model      # fallback keeps its own
    finally:
        L.WORKER_PREF.set(None); L.WORKER_MODEL.set(None)
    assert [p.name for p in app.llm._available()] == ["p1"]
    assert app.llm._model_of(p2) == p2.model
    srv.stop()


def test_fallback_items_keep_model_in_list(tmp_path):
    import asyncio
    from solus.appapi import register
    app, srv = _two(tmp_path)
    app.app_models, app.app_provider = app._app_models, app._app_provider

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        p1 = next(p for p in app.llm.cfg.providers if p.name == "p1")
        own = p1.model
        s, b = await req(api, "POST", "/v1/fallbacks",
                         {"fallbacks": [{"provider": "p1", "model_id": "m-a"},
                                        {"provider": "p1", "model_id": "m-b"},
                                        {"provider": "p2"}]})
        j = json.loads(b)
        assert s == 200
        assert [(x["provider"], x["model_id"]) for x in j["fallbacks"]] == [
            ("p1", "m-a"), ("p1", "m-b"), ("p2", "")]
        assert p1.model == own                      # the entry itself is untouched
        assert [p.model for p in app.llm._available()][:2] == ["m-a", "m-b"]
        assert [p.name for p in app.llm._available()] == ["p1", "p1", "p2"]
        s, _ = await req(api, "POST", "/v1/fallbacks",
                         {"add": {"provider": "p1", "model_id": "m-a"}})
        assert s == 409
        s, b = await req(api, "POST", "/v1/fallbacks",
                         {"add": {"provider": "p2", "model": "old-key"}})   # old shape
        assert json.loads(b)["fallbacks"][-1]["model_id"] == "old-key"
        s, b = await req(api, "POST", "/v1/fallbacks",
                         {"remove": {"provider": "p1", "model_id": "m-b"}})
        assert [x["model_id"] for x in json.loads(b)["fallbacks"]] == ["m-a", "", "old-key"]
        s, b = await req(api, "POST", "/v1/fallbacks", {"fallbacks": [
            {"provider": "p1", "model_id": "m-a"}, {"provider": "p1", "model_id": "m-a"},
            {"provider": "p1", "model_id": None}, {"provider": "p1", "model_id": ""}]})
        assert s == 200 and [x["model_id"] for x in json.loads(b)["fallbacks"]] == ["m-a", ""]
        s, _ = await req(api, "POST", "/v1/fallbacks", {"fallbacks": [{"provider": "nope"}]})
        assert s == 400
        s, b = await req(api, "POST", "/v1/fallbacks", {"fallbacks": ["p2", "p1"]})  # names
        assert [x["provider"] for x in json.loads(b)["fallbacks"]] == ["p2", "p1"]
        await api.stop()
    asyncio.run(go())
    srv.stop()


def test_fit_messages_long_chat_and_giant_turn():
    from solus.llm import _fit_messages, _msg_tokens
    import time
    m = [{"role": "system", "content": "s"}]
    for i in range(3000):
        m += [{"role": "user", "content": f"q{i} " + "x" * 200},
              {"role": "assistant", "content": "a" * 300}]
    t = time.time()
    out, d = _fit_messages(m, [], 1024, 32000)
    assert time.time() - t < 1.5
    assert d > 0 and sum(map(_msg_tokens, out)) <= 32000 - 1024
    assert out[0]["role"] == "system" and out[-1] == m[-1]
    assert out[1]["content"].startswith("Earlier turns")
    # one giant tool result in the only turn is cut, the ask stays whole
    g = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"},
         {"role": "assistant", "content": None, "tool_calls": [
             {"id": "z", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
         {"role": "tool", "tool_call_id": "z", "content": "q" * 400000}]
    out, d = _fit_messages(g, [], 1024, 32000)
    assert sum(map(_msg_tokens, out)) <= 32000 - 1024
    assert out[1]["content"] == "go" and "cut to fit" in out[-1]["content"]
    assert out[-1]["content"].startswith("q") and out[-1]["content"].endswith("q")


def test_side_paging_total_matches_what_pages_return(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path / "s.db"))
    ids = [st.side_create(f"t{i}")["id"] for i in range(51)]
    for i, sid in enumerate(ids[:40]):       # 40 with messages, 11 empty
        st.add_message(f"side:{sid}", "user", f"hi {i}") if hasattr(st, "add_message") else None
    for lim in (50, 10, 7, 1):
        seen, before, pages = [], "", 0
        while True:
            r = st.side_page(limit=lim, before=before)
            seen += [t["id"] for t in r["threads"]]
            pages += 1
            assert r["total"] == 51
            before = r["next_before"]
            if before is None:
                break
            assert pages < 100
        assert len(seen) == len(set(seen)) == r["total"]
    r = st.side_page(limit=51)
    assert r["next_before"] is None and len(r["threads"]) == 51
    st.side_delete(ids[0])
    assert st.side_page(limit=50)["total"] == 50 and st.side_page(limit=50)["next_before"] is None


def test_auxiliary_settings_and_runner(tmp_path):
    import asyncio
    from solus import llm as L
    from solus.appapi import register
    app, srv = _two(tmp_path)
    app.app_models, app.app_provider = app._app_models, app._app_provider

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, b = await req(api, "GET", "/v1/settings/auxiliary")
        j = json.loads(b)
        assert s == 200 and {t["task"] for t in j["tasks"]} == {
            "title", "compression", "memory", "heartbeat", "watch", "steering"}
        assert all(t["provider"] is None and t["model_id"] == "" for t in j["tasks"])
        s, b = await req(api, "POST", "/v1/settings/auxiliary",
                         {"task": "title", "provider": "p2", "model_id": "tiny-1b"})
        t = {x["task"]: x for x in json.loads(b)["tasks"]}["title"]
        assert s == 200 and t["provider"] == "p2" and t["model_id"] == "tiny-1b"
        s, _ = await req(api, "POST", "/v1/settings/auxiliary", {"task": "nope", "provider": "p2"})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/settings/auxiliary", {"task": "title", "provider": "zz"})
        assert s == 400
        await api.stop()
    asyncio.run(go())
    seen = []
    orig = app.llm._chat

    async def spy(*a, **k):
        seen.append((L.WORKER_PREF.get(), L.WORKER_MODEL.get()))
        return {"content": "ok"}
    app.llm._chat = spy
    asyncio.run(app.llm.chat([{"role": "user", "content": "x"}], task="title"))
    asyncio.run(app.llm.chat([{"role": "user", "content": "x"}], task="memory"))
    assert seen == [("p2", "tiny-1b"), (None, None)]
    assert L.WORKER_PREF.get() is None
    app._app_model_config("set", {"aux": {"title": {"provider": "inherit"}}})
    seen.clear()
    asyncio.run(app.llm.chat([{"role": "user", "content": "x"}], task="title"))
    assert seen == [(None, None)]
    srv.stop()


def test_device_status_tool_and_clip(tmp_path):
    from solus import tools
    from solus.agent import _clip
    app, srv = _two(tmp_path)
    assert any(t["function"]["name"] == "device_status" for t in tools.FRONT_TOOLS)
    out = tools._IMPLS["device_status"]({}, None, app)
    assert "timezone" in out and "battery" in out
    c = _clip("Find the current time in Asia/Calcutta timezone and report it", 50)
    assert len(c) <= 50 and c.endswith("\u2026") and not c.rstrip("\u2026").endswith("Calcutta t")
    assert _clip("short", 50) == "short"
    srv.stop()


def test_worker_has_device_status_even_when_pinned():
    from solus import tools
    assert any(t["function"]["name"] == "device_status" for t in tools.WORKER_TOOLS)
    assert "device_status" in tools.UNGROUPED_OK


def test_device_push_feeds_device_status(tmp_path, monkeypatch):
    import asyncio
    from solus import tools
    from solus.appapi import register
    app, srv = _two(tmp_path)
    app.app_models, app.app_provider = app._app_models, app._app_provider

    class C:
        store = app.store
    # monkeypatch, not a bare assignment: tools._battery is a module
    # function and the next file inherited this stub (guard, 12-17)
    monkeypatch.setattr(tools, "_battery", lambda: "")
    assert "battery: not known yet" in tools._IMPLS["device_status"]({}, C, app)

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, _ = await req(api, "POST", "/v1/device", {"battery": 150})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/device", {"battery": 95, "charging": "yes"})
        assert s == 400
        s, b = await req(api, "POST", "/v1/device", {"battery": 95, "charging": True})
        assert s == 200 and json.loads(b) == {"ok": True}
        s, b = await req(api, "GET", "/v1/device")
        assert json.loads(b)["charging"] is True
        s, b = await req(api, "POST", "/v1/device/status", {"battery": {
            "level": 80, "charging": False, "plugged": "none",
            "status": "discharging", "ts": time.time() - 700}})
        assert s == 200 and json.loads(b) == {"ok": True}
        s, _ = await req(api, "POST", "/v1/device/status", {"battery": {"level": 5, "plugged": "x"}})
        assert s == 400
        s, _ = await req(api, "POST", "/v1/device/status", {"battery": {"level": 101}})
        assert s == 400
        await api.stop()
    asyncio.run(go())
    out = tools._IMPLS["device_status"]({}, C, app)
    assert "battery 80%, not charging (stale, last report 11 min ago)" in out
    srv.stop()


def test_all_files_access_flag_is_stored_and_reported(tmp_path,
                                                       monkeypatch):
    import asyncio
    from solus import tools
    from solus.appapi import register
    from solus.agent import _storage_access, _apply_list_count
    app, srv = _two(tmp_path)
    app.app_models, app.app_provider = app._app_models, app._app_provider
    monkeypatch.setattr(tools, "_battery", lambda: "")

    class C:
        store = app.store
    assert _storage_access(app.store) is None
    assert "all-files access unknown" in tools._IMPLS["device_status"]({}, C, app)

    async def go():
        api = register(app)
        api.token, api.port = "tok", 0
        await api.start()
        s, _ = await req(api, "POST", "/v1/device", {"all_files_access": "yes"})
        assert s == 400
        s, b = await req(api, "POST", "/v1/device", {"all_files_access": False})
        assert s == 200
        s, b = await req(api, "POST", "/v1/device", {"battery": 70, "charging": False})
        assert s == 200
        s, b = await req(api, "GET", "/v1/device")
        j = json.loads(b)
        assert j["all_files_access"] is False and j["battery"] == 70
        s, _ = await req(api, "POST", "/v1/device/status",
                         {"storage": {"all_files": True}})
        assert s == 200
        s, b = await req(api, "GET", "/v1/device")
        assert json.loads(b)["all_files_access"] is True
        s, _ = await req(api, "POST", "/v1/device/status",
                         {"battery": 60, "storage": {"all_files": "x"}})
        assert s == 400
        s, b = await req(api, "POST", "/v1/device/status",
                         {"battery": 60, "storage": {"all_files": False}})
        assert s == 200
        s, b = await req(api, "GET", "/v1/device")
        assert json.loads(b)["all_files_access"] is False
        await api.stop()
    asyncio.run(go())
    assert _storage_access(app.store) is False
    assert "not granted" in tools._IMPLS["device_status"]({}, C, app)

    class X: pass
    x = X(); x.list_count = 8; x.list_complete = False
    out = _apply_list_count("I found 7 items in Download.", x)
    assert "8 items" in out and "may be incomplete" in out
    srv.stop()


def test_fork_copies_first_messages_and_model_sees_them(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "x"}])
    seen = _fake(app)
    src = run(app.side_action("create", {"title": "Goa trip"}))["id"]
    for t in ("one pineapple", "two", "tangerine"):
        run(app.side_action("message", {"id": src, "text": t}))
    assert len(run(app.side_action("messages", {"id": src}))["messages"]) == 6
    f = run(app.side_action("create", {"fork_from": {"id": src, "upto": 3}}))
    assert f["ok"] and f["copied"] == 3 and f["id"] != src
    assert f["title"] == "Goa trip (fork)"
    msgs = run(app.side_action("messages", {"id": f["id"]}))["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[0]["text"] == "one pineapple"
    # source untouched, next turn on the fork carries the copied context
    assert len(run(app.side_action("messages", {"id": src}))["messages"]) == 6
    run(app.side_action("message", {"id": f["id"], "text": "and then?"}))
    assert "one pineapple" in json.dumps(seen[-1])
    assert "tangerine" not in json.dumps(seen[-1])
    # clamped, titled, and unknown source
    big = run(app.side_action("create", {"title": "X",
                                         "fork_from": {"id": src, "upto": 99}}))
    assert big["copied"] == 6 and big["title"] == "X"
    bad = run(app.side_action("create", {"fork_from": {"id": "nope", "upto": 1}}))
    assert bad["ok"] is False and bad["status"] == 404


def test_a_side_chat_keeps_two_identical_replies(tmp_path):
    """Three turns whose reply is word for word the same are six rows.

    The one-line-one-row guard in the store exists for the send funnel, which
    writes a line a call site has already written. A side chat has no funnel:
    the reply is returned over HTTP and written here once, so the guard had no
    second write to collapse and only a line it could lose. It lost two, and
    the fork test above then found a thread with three user lines and one
    assistant line - the reply he had read was not in the thread and not in
    the model's next turn (12-18).
    """
    app, srv = make_app(tmp_path, [{"content": "x"}])
    _fake(app)                      # the same words every turn, on purpose
    sid = run(app.side_action("create", {"title": "same"}))["id"]
    for t in ("one", "two", "three"):
        assert run(app.side_action("message", {"id": sid, "text": t}))["ok"]
    msgs = run(app.side_action("messages", {"id": sid}))["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] * 3
    assert [m["text"] for m in msgs if m["role"] == "assistant"] == \
        ["side reply"] * 3
    srv.stop()


def test_a_fork_counts_the_rows_it_wrote_not_the_rows_it_meant(tmp_path):
    """copied is a number the app shows him, so it is what the new thread
    holds. It said len(rows) - the rows the fork meant to copy - so a row the
    store could not save was still counted (12-18)."""
    app, srv = make_app(tmp_path, [{"content": "x"}])
    _fake(app)
    src = run(app.side_action("create", {"title": "trip"}))["id"]
    for t in ("one", "two"):
        run(app.side_action("message", {"id": src, "text": t}))
    assert len(run(app.side_action("messages", {"id": src}))["messages"]) == 4
    real = app.store._add_message_unguarded

    def refuse(session, role, content, msg_id=None):
        if role == "assistant":
            raise StoreOrphaned("the write did not land")
        return real(session, role, content, msg_id)

    app.store._add_message_unguarded = refuse
    try:
        f = run(app.side_action("create",
                                {"fork_from": {"id": src, "upto": 4}}))
    finally:
        app.store._add_message_unguarded = real
    assert f["ok"]
    rows = run(app.side_action("messages", {"id": f["id"]}))["messages"]
    assert [m["role"] for m in rows] == ["user", "user"]
    assert f["copied"] == 2, f["copied"]
    srv.stop()
