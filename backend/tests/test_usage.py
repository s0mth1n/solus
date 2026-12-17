import json

import pytest

from solus import usage
from solus.config import Provider
from solus.llm import AllProvidersDown, BudgetPaused, LLM
from solus.store import Store
from test_appapi import make, req
from test_core import make_cfg, run
from test_core import MockLLMServer


def P(**kw):
    return Provider(name="p1", base_url="http://x", api_key_env="K", model="m", **kw)


def test_record_and_cost(tmp_path):
    st = Store(str(tmp_path))
    p = P(price_in=2.0, price_out=10.0)
    usage.record(st, p, 1000, 500, task_id=7)
    usage.record(st, p, 1000, 500, task_id=7)
    usage.record(st, p, 100, 0, task_id=None)
    t = usage.day_total(st)
    assert t["calls"] == 3 and t["tokens"] == 3100
    assert t["cost"] == pytest.approx(2 * (0.002 + 0.005) + 0.0002)
    s = usage.summary(st)
    assert s["by_provider"][0]["provider"] == "p1"
    assert s["by_task"][0]["task_id"] == 7 and s["by_task"][0]["calls"] == 2
    assert s["by_day"][0]["tokens"] == 3100


def test_budget_validation_and_pause_rules(tmp_path):
    st = Store(str(tmp_path))
    assert not usage.over_budget(st)
    usage.set_budget(st, usd=0.01)
    usage.record(st, P(price_in=10.0), 2000, 0)       # $0.02
    assert usage.over_budget(st)
    assert usage.paused_for(st, owner=False)
    assert not usage.paused_for(st, owner=True)
    usage.set_budget(st, usd=0)
    assert not usage.over_budget(st)
    usage.set_budget(st, tokens=1000)
    assert usage.over_budget(st)
    for bad in (-1, "5", True):
        with pytest.raises(ValueError):
            usage.set_budget(st, usd=bad)


def test_llm_pauses_background_but_not_owner(tmp_path):
    import os
    os.environ["K1"] = "t"
    srv = MockLLMServer([{"content": "hi"}, {"content": "hi2"}])
    cfg = make_cfg(tmp_path, [Provider(name="p", base_url=srv.url,
                                       api_key_env="K1", model="m")])
    st = Store(cfg.data_dir)
    llm = LLM(cfg)
    llm.usage_store = st
    usage.set_budget(st, tokens=1)
    usage.record(st, P(), 5, 0)                       # over the cap
    msgs = [{"role": "user", "content": "x"}]
    with pytest.raises(BudgetPaused):
        run(llm.chat(msgs, background=True))
    assert issubclass(BudgetPaused, AllProvidersDown)
    # a non-owner task context is paused too
    async def non_owner():
        usage.CTX.set((3, False))
        return await llm.chat(msgs)
    with pytest.raises(BudgetPaused):
        run(non_owner())
    assert srv.requests == []
    # the owner's own call goes through and is recorded under its provider
    out = run(llm.chat(msgs))
    assert out["content"] == "hi" and srv.requests
    srv.stop()


def test_usage_endpoints(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        usage.record(api.store, P(price_in=1.0), 1000, 0, task_id=2)
        await api.start()
        s, b = await req(api, "GET", "/v1/usage?days=3")
        d = json.loads(b)
        assert s == 200 and d["today"]["tokens"] == 1000 and d["days"] == 3
        s, b = await req(api, "POST", "/v1/usage/budget", {"usd": 0.5, "tokens": 0})
        assert s == 200 and json.loads(b)["budget"] == {"usd": 0.5, "tokens": 0}
        s, b = await req(api, "POST", "/v1/usage/budget", {"usd": -3})
        assert s == 400
        s, b = await req(api, "GET", "/v1/usage?days=x")
        assert s == 400
        s, _ = await req(api, "GET", "/v1/usage", token="bad")
        assert s in (401, 403)
        await api.stop()
    run(go())


def test_budget_rejects_nan_inf_and_huge(tmp_path):
    st = Store(str(tmp_path))
    for bad in (float("nan"), float("inf"), float("-inf"), 1e30):
        with pytest.raises(ValueError):
            usage.set_budget(st, usd=bad)
        with pytest.raises(ValueError):
            usage.set_budget(st, tokens=bad)
    assert usage.get_budget(st) == {"usd": 0.0, "tokens": 0}


def test_bad_prices_fail_config(tmp_path):
    import os
    os.environ["K1"] = "t"
    for bad in (-1, float("nan"), float("inf")):
        cfg = make_cfg(tmp_path, [Provider(name="p", base_url="http://x",
                                           api_key_env="K1", model="m",
                                           price_in=bad)])
        with pytest.raises(ValueError, match="price_in"):
            cfg.validate()


def test_unpriced_warning_and_estimates(tmp_path):
    st = Store(str(tmp_path))
    usage.record(st, P(), 100, 50)                       # unpriced
    # HALF A PRICE IS NOT A PRICE (row 86, 12-17): a provider that prices
    # input and not output leaves the completion spend invisible, so this
    # call counts unpriced too - the flag is per dimension now, ported from
    # zeroclaw's unpriced_tokens/dimensions, where "any price set" used to
    # be enough to call a call priced.
    usage.record(st, P(price_in=1.0), 100, 50, estimated=True)
    usage.record(st, P(price_in=1.0, price_out=2.0), 100, 50)   # priced
    s = usage.summary(st)
    assert s["unpriced_calls"] == 2 and s["estimated_calls"] == 1
    assert s["warnings"] == []
    usage.set_budget(st, usd=1.0)
    s = usage.summary(st)
    assert s["warnings"] and "p1" in s["warnings"][0]


def test_notices_once_per_day_at_80_and_cap(tmp_path):
    st = Store(str(tmp_path))
    usage.set_budget(st, tokens=1000)
    assert usage.pending_notices(st) == []
    usage.record(st, P(), 800, 0)
    assert usage.pending_notices(st) == ["80"]
    assert usage.pending_notices(st) == []
    usage.record(st, P(), 300, 0)
    assert usage.pending_notices(st) == ["cap"]
    assert usage.pending_notices(st) == []


def test_old_rows_pruned_and_timezone_day(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute("INSERT INTO usage(day, provider) VALUES ('2000-01-01','x')")
    st.db.commit()
    usage.record(st, P(), 1, 1)
    assert not st.db.execute("SELECT 1 FROM usage WHERE day='2000-01-01'").fetchall()
    usage.configure("Pacific/Kiritimati")
    d1 = usage.today()
    usage.configure("Pacific/Pago_Pago")
    d2 = usage.today()
    usage.configure(None)
    assert d1 != d2                      # 26 hours apart, never the same date


def test_llm_estimates_when_provider_reports_no_usage(tmp_path):
    import os
    os.environ["K1"] = "t"
    srv = MockLLMServer([{"content": "hello there friend"}])
    cfg = make_cfg(tmp_path, [Provider(name="p", base_url=srv.url,
                                       api_key_env="K1", model="m")])
    st = Store(cfg.data_dir)
    llm = LLM(cfg)
    llm.usage_store = st
    notes = []
    llm.on_usage_notice = notes.append
    usage.set_budget(st, tokens=5)
    run(llm.chat([{"role": "user", "content": "x" * 400}]))
    t = usage.day_total(st)
    assert t["tokens"] > 5 and usage.summary(st)["estimated_calls"] == 1
    assert notes == ["cap"]
    srv.stop()


def test_paused_task_finishes_cleanly_and_schedule_is_paused(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [{"content": "x"}] * 4)
    usage.set_budget(app.store, tokens=1)
    usage.record(app.store, P(), 10, 0)
    tid = app.store.task_create("sched check", "b")        # no origin: not the owner's
    run(app._worker(tid, "sched check", "b"))
    row = app.store.db.execute("SELECT status, result FROM tasks WHERE id=?",
                               (tid,)).fetchone()
    assert row["status"] == "cancelled" and row["result"] == "paused: daily budget reached"
    assert not srv.requests
    assert tid not in app._waiting
    srv.stop()


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K']:
        monkeypatch.setenv(_v, "test-key")
