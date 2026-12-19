"""The two checks area G was missing (rows 82 and 85).

The queue at docs/UNMARKED-ROWS.md lists six rows in G. Four of them were
already checked under other names, and the markers added to docs/COMPARISON.md
cite those rather than a second copy:

- 86 cost caps and windows: tests/test_usage.py::test_budget_validation_and_
  pause_rules, tests/test_cost17.py::test_weekly_digest_two_week_seed, and the
  catalog that makes a price exist at all, tests/test_pricing_catalog.py.
- 88 model catalog: tests/test_modelcaps.py::test_vision_lookup_cache_variant_
  floor_and_unknown, which also pins the unknown model abstaining rather than
  guessing.
- 89 interchangeable keys: tests/test_nim_key_pool.py::test_a_429_key_goes_
  quiet_while_the_others_serve.
- 90 reasoning levels: tests/test_llm_provider.py::test_openrouter_reasoning_
  details_are_read_and_requested.

The two that had nothing behind them are here: a retired model being benched
(82), and the light provider being the caller's request rather than a
detector's guess (85).
"""
import os

import httpx
import pytest

from solus.config import Config, Provider
from solus.llm import LLM

MSG = [{"role": "user", "content": "hi"}]


def _llm(tmp_path, handlers, provs):
    for i in range(len(handlers)):
        os.environ[f"K_G{i}"] = "k"
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=provs, data_dir=str(tmp_path))
    llm = LLM(cfg)

    def route(req):
        return handlers[int(req.url.host[1])](req)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(route))
    return llm


def _ok(text="fine"):
    body = {"choices": [{"message": {"content": text},
                         "finish_reason": "stop"}],
            "usage": {"total_tokens": 5}}
    return lambda req: httpx.Response(200, json=body)


def _prov(i, **kw):
    return Provider(name=f"p{i}", base_url=f"http://p{i}.test/v1",
                    api_key_env=f"K_G{i}", model=f"m{i}", **kw)


# ---- row 82: a retired model is benched, and the bench is read ----

def test_a_retired_model_is_benched_for_a_day_and_not_chosen(tmp_path):
    """Row 82's retired-model half, which nothing asserted.

    A 404 whose body says the model is gone is permanent: the entry is
    benched for a day so every later turn skips it without a doomed call,
    and `_available()` is what makes that real. A test that only checked
    `_down_until` would pass while the chain still offered the dead model.
    """
    import time as _t
    retired = lambda req: httpx.Response(404, json={"error": {"message":
                          "no longer available on OpenRouter: this model is "
                          "retired"}})
    llm = _llm(tmp_path, [retired, _ok("second")],
               [_prov(0), _prov(1)])
    out = llm.chat_sync = None
    import asyncio
    out = asyncio.run(llm.chat(MSG))
    assert out["content"] == "second"          # the turn still lands
    left = llm._down_until.get("p0", 0) - _t.time()
    assert 86000 < left <= 86400, left         # a day, not a short cooldown
    assert [p.name for p in llm._available()] == ["p1"]


# ---- row 85: the caller asks for the light provider ----

def test_the_light_provider_is_asked_for_by_the_caller_not_a_detector(tmp_path):
    """Row 85, the llm layer: LLM.chat classifies nothing on its own.

    The flag is the caller's: `light=True` narrows the chain to the entry
    marked light, and a casual sentence through the ordinary path is served
    by the front provider. If llm.py ever started routing casual turns to the
    light model by itself, the second assertion would go red.

    CORRECTED 12-19 (issue 10): the front agent IS a caller that asks for
    light on short plain chat (_effort_tier in agent.py), so "nothing
    classifies a turn" was never true of the product, only of this layer.
    tests/test_light_provider_reached_first.py pins the front's routing.
    """
    import asyncio
    llm = _llm(tmp_path, [_ok("front"), _ok("small")],
               [_prov(0), _prov(1, light=True)])
    # a light call puts the light entry FIRST and keeps the rest as
    # fallback (picoclaw's routing rule, and the reason a light call
    # never fails when the light entry is cooling); the ordinary path
    # is untouched
    assert [p.name for p in llm._available(light=True)][0] == "p1"
    assert [p.name for p in llm._available()][0] == "p0"
    out = asyncio.run(llm.chat([{"role": "user",
                                 "content": "hey, how's it going?"}]))
    assert out["content"] == "front"           # no detector rerouted it
    assert llm.last_served == "p0"
    out = asyncio.run(llm.chat(MSG, light=True))
    assert out["content"] == "small"           # the caller's request does
    assert llm.last_served == "p1"
