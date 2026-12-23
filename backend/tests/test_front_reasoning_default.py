"""A front turn must not pay for thinking it does not need.

Measured live 12-15 with the real NIM model, same prompt, same provider
slot: a NON-light front turn sent nothing and the provider's default
(thinking on) returned 25.3s and 1337 reasoning chunks; the same turn with
reasoning_effort "none" returned in 0.6s with zero reasoning chunks and made
the same tool call. So the front lane's default effort is a config value,
with the per-chat level and a worker's own level still winning.
"""
import pytest

from stick import llm as llm_mod
from stick.config import Provider
from test_core import make_app


def _prov(levels):
    # no key is set and none is needed: these cases only build a request body
    # and never open a connection, so the env name says the key is absent.
    return Provider(name="nim-main", base_url="https://integrate.api.nvidia.com/v1",
                    api_key_env="NOKEY_UNSET", model="m1", reasoning_levels=levels)


def _front(app):
    """the front lane: not a worker, reasoning not disabled for the turn"""
    llm_mod.FRONT_REASONING.set("")
    llm_mod.WORKER_LEVEL.set(None)
    llm_mod.LIGHT_TURN.set(False)
    return app.llm


def test_a_non_light_front_turn_sends_none_by_default(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    srv.stop()
    body = {}
    _front(app)._apply_reasoning(_prov(["none", "low", "medium", "high"]), body)
    assert body.get("reasoning_effort") == "none", body


def test_an_explicit_level_still_wins(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    srv.stop()
    llm = _front(app)
    llm.reasoning_level = "low"
    body = {}
    llm._apply_reasoning(_prov(["none", "low"]), body)
    assert body.get("reasoning_effort") == "low", body


def test_a_provider_without_the_level_is_untouched(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    srv.stop()
    body = {}
    _front(app)._apply_reasoning(_prov(["low", "medium"]), body)
    assert "reasoning_effort" not in body, body


def test_an_empty_default_keeps_the_provider_default(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    srv.stop()
    app.cfg.front_reasoning_default = ""
    body = {}
    _front(app)._apply_reasoning(_prov(["none", "low"]), body)
    assert "reasoning_effort" not in body, body


def test_a_workers_own_level_is_not_overridden(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    srv.stop()
    llm = app.llm
    llm_mod.FRONT_REASONING.set(None)     # a worker call, not a front turn
    llm_mod.WORKER_LEVEL.set("medium")
    body = {}
    llm._apply_reasoning(_prov(["none", "low", "medium"]), body)
    assert body.get("reasoning_effort") == "medium", body
