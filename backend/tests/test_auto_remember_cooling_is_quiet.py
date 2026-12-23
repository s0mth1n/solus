"""A fact the extractor could not reach is queued, not reported lost (B11,
12-19).

The phone logged auto_remember_error "all providers unavailable, retry in
5s". The memory step handles that by queueing his words in
auto_remember_pending and draining them on the next turn or the pending
timer. But _auto_remember swallows the failure and returns normally, so the
stated-not-stored check right after it ran on an empty store and told him "I
did not keep what you told me about ... Say it again and I will." for a fact
that was sitting in the retry queue: asking him to repeat himself, and then
storing it anyway when the drain landed.

The properties: while the providers are cooling he hears nothing about the
memory step and the fact is in the queue; once a provider is back the drain
stores it; and if the drain runs and the value still does not land, he is
told then, so deferring the line never turns into losing it.
"""
import asyncio
import json

import pytest

from test_core import make_app, run

import stick.agent as agent_mod
from stick.llm import AllProvidersDown

FACT = "my rent is 25000 rupees"


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _not_kept(texts):
    return [t for t in texts if "did not keep" in t.lower()
            or "did not make it into memory" in t.lower()]


@pytest.fixture
def cooled(tmp_path, monkeypatch):
    real_sleep = asyncio.sleep

    async def fast_sleep(s, *a, **k):     # the one patient retry, no 6s wait
        return await real_sleep(0)

    monkeypatch.setattr(agent_mod.asyncio, "sleep", fast_sleep)
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "memory": [], "supersede": []})
    app.cfg.auto_memory = True
    state = {"down": True, "answer": "fact: the owner's rent is 25000 rupees"}

    async def extract(text, one_thought=False):
        if state["down"]:
            raise AllProvidersDown(5.0, reason="cooling")
        return {"content": state["answer"]}

    app._auto_remember_call = extract

    async def go():
        await app._front_turn(FACT, None, 1)
        if app._memory_task is not None:
            await asyncio.wait({app._memory_task}, timeout=10)
    run(asyncio.wait_for(go(), timeout=30))
    yield app, state
    srv.stop()


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


def test_a_cooling_extraction_is_queued_and_he_is_not_told_it_was_lost(
        cooled):
    app, _ = cooled
    pend = json.loads(app.store.kv_get("auto_remember_pending", "[]") or "[]")
    assert any((p.get("text") or "") == FACT for p in pend), pend
    assert not _not_kept(_texts(app)), _texts(app)


def test_the_queued_fact_lands_when_a_provider_is_back(cooled):
    app, state = cooled
    state["down"] = False
    run(asyncio.wait_for(app._drain_pending(), timeout=30))
    assert any("25000" in t for t in _live(app)), _live(app)
    assert not _not_kept(_texts(app)), _texts(app)
    assert json.loads(app.store.kv_get("auto_remember_pending", "[]")
                      or "[]") == []


def test_a_drained_value_that_still_does_not_land_is_reported(cooled):
    app, state = cooled
    state["down"] = False
    _remember = app.store.remember

    def refuse_the_rent(*a, **kw):          # the write that does not land
        if "25000" in str(a[1] if len(a) > 1 else kw.get("text", "")):
            return None
        return _remember(*a, **kw)
    app.store.remember = refuse_the_rent
    run(asyncio.wait_for(app._drain_pending(), timeout=30))
    assert not any("25000" in t for t in _live(app)), _live(app)
    told = _not_kept(_texts(app))
    assert len(told) == 1, _texts(app)
