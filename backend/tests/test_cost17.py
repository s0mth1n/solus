"""Survey 17: cap-blindness warning and the Sunday spend digest."""
import asyncio
import json
import time
import types

from solus import usage
from solus.store import Store
from test_core import make_app, run


def _prov(name, pin=0.0, pout=0.0, enabled=True, key="k", keyless=False):
    return types.SimpleNamespace(
        name=name, price_in=pin, price_out=pout, enabled=enabled,
        keyless=keyless, api_key=lambda: key)


def test_blind_warning_both_cases(tmp_path):
    st = Store(str(tmp_path))
    cfg = types.SimpleNamespace(providers=[
        _prov("groq"), _prov("paid", 1.0, 2.0), _prov("off", enabled=False),
        _prov("nokey", key=""), _prov("free-local", keyless=True, key="")])
    assert usage.blind_warning(st, cfg) == ""          # no USD cap
    usage.set_budget(st, tokens=100000)
    assert usage.blind_warning(st, cfg) == ""          # token cap only
    usage.set_budget(st, usd=5)
    w = usage.blind_warning(st, cfg)
    assert "groq" in w and "free-local" in w
    assert "paid" not in w and "off" not in w and "nokey" not in w
    assert "token cap" in w
    cfg2 = types.SimpleNamespace(providers=[_prov("paid", 1.0, 2.0)])
    assert usage.blind_warning(st, cfg2) == ""         # all priced


def _boot_sent(app):
    sent = []

    async def cap(text, reply_to=None, buttons=None):
        sent.append(text)
        return 9
    app.tg.send = cap
    run(app._cap_blind_check())
    return sent


def test_warning_sent_once_per_state_and_on_change(tmp_path):
    app, srv = make_app(tmp_path, [])
    app.cfg.providers = [_prov("groq")]
    usage.set_budget(app.store, usd=5)
    sent = _boot_sent(app)
    assert len(sent) == 1 and "groq" in sent[0]
    assert _boot_sent(app) == []                    # same state: quiet
    app.cfg.providers.append(_prov("cerebras"))
    again = _boot_sent(app)
    assert len(again) == 1 and "cerebras" in again[0]   # state changed
    usage.set_budget(app.store, usd=0)
    assert _boot_sent(app) == []                    # cap removed: clears
    assert app.store.kv_get("cap_blind_warned") == ""
    usage.set_budget(app.store, usd=5)
    assert len(_boot_sent(app)) == 1                # new state warns again
    srv.stop()


def _seed(st, day_offset, provider, calls, p, o, cost, unpriced=0):
    st.db.execute(
        "INSERT INTO usage(day, provider, task_id, owner, calls, prompt, "
        "completion, cost, unpriced, estimated) VALUES (?,?,?,?,?,?,?,?,?,0)",
        (usage.today(day_offset), provider, 0, 1, calls, p, o, cost,
         unpriced))
    st.db.commit()


def test_weekly_digest_two_week_seed(tmp_path):
    st = Store(str(tmp_path))
    assert usage.weekly_digest(st) == ""            # nothing at all
    _seed(st, 1, "openrouter", 10, 4000, 1000, 0.40)
    _seed(st, 3, "groq", 20, 9000, 2000, 0.0, unpriced=20)
    _seed(st, 9, "openrouter", 5, 1000, 500, 0.15)  # last week
    d = usage.weekly_digest(st)
    # THE LINE, WHOLE (12-17): four fragments of one sentence let the sentence
    # be reworded around them without a test noticing.
    assert d == ("Weekly spend: 30 calls, 13,000 tokens in, 3,000 out, "
                 "$0.40 this week vs $0.15 last week. Top driver: openrouter "
                 "($0.40). USD leaves out unpriced providers."), d


def test_weekly_digest_free_only_names_most_used(tmp_path):
    st = Store(str(tmp_path))
    _seed(st, 2, "groq", 8, 5000, 500, 0.0, unpriced=8)
    _seed(st, 2, "cerebras", 2, 100, 10, 0.0, unpriced=2)
    d = usage.weekly_digest(st)
    assert "Most used: groq (5,500 tokens)" in d and "$0.00" in d


def test_digest_only_on_sunday_and_once(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    _seed(app.store, 1, "openrouter", 3, 100, 50, 0.1)
    sent = []

    async def cap(text, reply_to=None, buttons=None):
        sent.append(text)
        return 9
    app.tg.send = cap

    day = [2]
    monkeypatch.setattr(usage, "weekday", lambda: day[0])
    run(app._weekly_digest())
    assert sent == []                               # Wednesday: quiet
    day[0] = 6                                      # Sunday
    run(app._weekly_digest())
    assert len(sent) == 1 and sent[0].startswith("Weekly spend:")
    run(app._weekly_digest())
    assert len(sent) == 1                           # once per day
    srv.stop()


def test_budget_post_triggers_the_check(tmp_path):
    from test_appapi import make, req
    calls = []

    async def go():
        api, _ = make(tmp_path, on_budget_change=lambda: calls.append(1))
        await api.start()
        s, _b = await req(api, "POST", "/v1/usage/budget", {"usd": 3})
        assert s == 200
        s, _b = await req(api, "POST", "/v1/usage/budget", {"usd": -1})
        assert s == 400
    run(go())
    assert calls == [1]                 # only the accepted change
