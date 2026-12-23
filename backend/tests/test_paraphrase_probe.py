import asyncio, json, time
from stick import dream
from stick.store import Store
from test_appapi import make, req, run


def _chat(reply):
    async def chat(msgs):
        return reply
    return chat


def test_probe_hits_and_misses(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "owner is allergic to peanuts")
    st.remember("fact", "owner banks with HDFC")
    async def chat(msgs):          # answer in the order the facts were listed
        qs = ["which nuts make him sick, allergic?" if "peanuts" in ln
              else "where is his account" for ln in msgs[0]["content"].split("\n")[1:]]
        return json.dumps(qs)
    out = asyncio.run(dream.paraphrase_probe(st, chat, 8, 0.9))
    assert out["ran"] and out["tested"] == 2
    assert out["hits"] == 1 and out["revisit"] is True      # one miss: rate .5 < .9
    assert json.loads(st.kv_get("paraphrase_probe"))["tested"] == 2


def test_probe_edges(tmp_path):
    st = Store(str(tmp_path))
    assert asyncio.run(dream.paraphrase_probe(st, _chat("[]")))["why"] == "no_facts"
    st.remember("fact", "owner likes jazz music")
    assert asyncio.run(dream.paraphrase_probe(st, _chat("garbage")))["why"] == "no_questions"
    assert asyncio.run(dream.paraphrase_probe(st, _chat('{"a":1}')))["ran"] is False
    async def boom(m):
        raise RuntimeError("x")
    assert asyncio.run(dream.paraphrase_probe(st, boom))["why"].startswith("model_error")
    assert dream.parse_probe('["a", 3, null]', 5) == ["a", "", ""]


def test_probe_api(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, r = await req(api, "GET", "/v1/memory/probe")
        assert s == 200 and json.loads(r)["last"] == {}
        api.store.kv_set("paraphrase_probe", json.dumps({"rate": 0.5}))
        assert json.loads((await req(api, "GET", "/v1/memory/probe"))[1])["last"]["rate"] == 0.5
    run(go())


# ---- the row's claim is the SCHEDULED probe, not only the function ----
#
# Row 28 says Solus has a memory self-probe: probe_enabled, the route, and
# probe_min_rate. Until 12-19 nothing tested that the nightly job calls it,
# so the cell's three names were the whole claim and the wiring could have
# been deleted with the suite still green. These pin the wiring: when it
# runs, what turns it off, and that a probe which did not run does not
# spend the week.

from test_core import make_app, run


def _nightly(app):
    return run(app._nightly_run({"id": 1, "name": "nightly",
                                 "text": "nightly"}))


def _script():
    return {"front": [{"content": "x"}], "worker": [{"content": "x"}]}


def test_the_nightly_job_runs_the_probe_and_the_week_is_weekly(tmp_path):
    app, srv = make_app(str(tmp_path), _script())
    calls = []

    async def probe():
        calls.append(time.time())
        return {"ran": True, "tested": 2, "hits": 2, "rate": 1.0}

    app.probe_pass = probe
    _nightly(app)
    assert len(calls) == 1, "the nightly job did not run the probe"
    assert app.store.kv_get("last_probe", ""), "the probe ran and left no stamp"
    _nightly(app)
    assert len(calls) == 1, ("the probe ran again on the next night: this is "
                             "a weekly check riding the nightly job, not a "
                             "nightly one")
    app.store.kv_set("last_probe", str(time.time() - 7 * 86400))
    _nightly(app)
    assert len(calls) == 2, "a week later the probe still did not run"
    srv.stop()


def test_the_switch_off_means_no_probe_and_no_stamp(tmp_path):
    app, srv = make_app(str(tmp_path), _script())
    app.cfg.probe_enabled = False
    calls = []

    async def probe():
        calls.append(1)
        return {"ran": True}

    app.probe_pass = probe
    _nightly(app)
    assert calls == [], "memory.probe_enabled=False still probed"
    assert not app.store.kv_get("last_probe", ""), \
        "a probe that is switched off wrote the week's stamp"
    srv.stop()


def test_a_probe_that_did_not_run_does_not_spend_the_week(tmp_path):
    """A failed probe is not coverage. The stamp used to be written before
    the call, so one model error bought six and a half days of silence that
    read as a weekly check, and the route kept answering with the previous
    week's rate."""
    app, srv = make_app(str(tmp_path), _script())
    calls = []

    async def probe():
        calls.append(1)
        return {"ran": False, "why": "model_error:TimeoutError"}

    app.probe_pass = probe
    _nightly(app)
    assert len(calls) == 1
    assert not app.store.kv_get("last_probe", ""), \
        "a probe that never ran spent the week"
    _nightly(app)
    assert len(calls) == 2, "the next night did not try again"
    srv.stop()


def test_a_probe_that_raises_does_not_spend_the_week_either(tmp_path):
    app, srv = make_app(str(tmp_path), _script())
    calls = []

    async def probe():
        calls.append(1)
        raise RuntimeError("boom")

    app.probe_pass = probe
    _nightly(app)
    assert len(calls) == 1
    assert not app.store.kv_get("last_probe", "")
    _nightly(app)
    assert len(calls) == 2, "an exception bought the probe a week off"
    srv.stop()


def test_the_registered_probe_pass_is_the_real_probe_with_his_knobs(tmp_path):
    """The wiring names dream's probe, not a lookalike: the registered
    callable reads memory.probe_facts and memory.probe_min_rate and stores
    its result where GET /v1/memory/probe reads it."""
    app, srv = make_app(str(tmp_path), [
        {"content": '["which nuts make him sick?", "where is his account?"]'}])
    app.store.remember("fact", "owner is allergic to peanuts")
    app.store.remember("fact", "owner banks with HDFC")
    app.cfg.probe_facts = 1
    app.cfg.probe_min_rate = 0.9
    out = run(app.probe_pass())
    assert out["ran"] and out["tested"] == 1, \
        "probe_facts was not the cap the registered probe used"
    stored = json.loads(app.store.kv_get("paraphrase_probe"))
    assert stored["tested"] == 1 and stored["revisit"] == (stored["rate"] < 0.9)
    srv.stop()
