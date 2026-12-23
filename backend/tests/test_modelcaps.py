"""Model capability probing (pass 13.2): fetch, cache, TTL, floor, and
the vision filter preferring probed caps when the config flag is unset."""
import json
import time

import pytest

from stick import modelcaps
from stick.config import Config, Provider
from stick.llm import LLM
from stick.store import Store

LISTING = {"data": [
    {"id": "stealth/tinsel-alpha",
     "architecture": {"input_modalities": ["text", "image"]},
     "supported_parameters": ["tools", "reasoning"]},
    {"id": "meta/llama-3.1-8b",
     "architecture": {"input_modalities": ["text"]},
     "supported_parameters": ["tools"]},
    {"id": "broken"},                         # tolerated, not fatal
]}


class _Resp:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return LISTING


class _Client:
    def __init__(self):
        self.hits = 0

    async def get(self, url, timeout=0):
        self.hits += 1
        return _Resp()


def run(c):
    import asyncio
    return asyncio.run(c)


def test_refresh_parses_modalities_and_caches(tmp_path):
    st = Store(str(tmp_path))
    n = run(modelcaps.refresh(st, _Client()))
    assert n == 3
    table = modelcaps.cached(st)
    assert table["stealth/tinsel-alpha"] == {"vision": True, "tools": True}
    assert table["meta/llama-3.1-8b"]["vision"] is False
    # a sparse row parses to no caps, never a crash
    assert table["broken"] == {"vision": False, "tools": False}


def test_vision_lookup_cache_variant_floor_and_unknown(tmp_path):
    st = Store(str(tmp_path))
    run(modelcaps.refresh(st, _Client()))
    assert modelcaps.vision(st, "stealth/tinsel-alpha") is True
    # :free / :exacto variants share the base id's modalities
    assert modelcaps.vision(st, "stealth/tinsel-alpha:free") is True
    assert modelcaps.vision(st, "meta/llama-3.1-8b") is False
    # the hand-coded floor holds for ids the probe never lists
    assert modelcaps.vision(
        st, "nvidia/nemotron-3.5-super-vl-120b-a12b") is True
    # unknown ids abstain so the config flag decides
    assert modelcaps.vision(st, "some/self-hosted-model") is None
    assert modelcaps.vision(st, "") is None


def test_stale_cache_abstains(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set(modelcaps._KV, json.dumps({
        "ts": time.time() - modelcaps.TTL_S - 10,
        "models": {"stealth/tinsel-alpha": {"vision": True}}}))
    assert modelcaps.stale(st)
    assert modelcaps.vision(st, "stealth/tinsel-alpha") is None
    # garbage in kv never crashes a photo turn
    st.kv_set(modelcaps._KV, "not json")
    assert modelcaps.vision(st, "stealth/tinsel-alpha") is None


def test_vision_filter_prefers_probed_caps(tmp_path):
    """A provider with vision unset in config serves photos when the
    probe says the model sees images; an explicit flag always stands."""
    import os
    os.environ["K_MC"] = "k"
    provs = [Provider(name="probed", base_url="http://x/v1",
                      api_key_env="K_MC", model="stealth/tinsel-alpha",
                      vision=False),
             Provider(name="flagged", base_url="http://y/v1",
                      api_key_env="K_MC", model="m", vision=True),
             Provider(name="blind", base_url="http://z/v1",
                      api_key_env="K_MC", model="meta/llama-3.1-8b")]
    llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                     providers=provs, data_dir=str(tmp_path)))
    st = Store(str(tmp_path / "s"))
    run(modelcaps.refresh(st, _Client()))
    llm._caps_lookup = lambda m: modelcaps.vision(st, m)
    by = {p.name: p for p in provs}
    assert llm._sees_images(by["flagged"]) is True      # config flag stands
    assert llm._sees_images(by["probed"]) is True       # probe extends it
    assert llm._sees_images(by["blind"]) is False
    # with no lookup wired (tests, pre-boot) the flag alone decides
    llm2 = LLM(Config(telegram_token_env="T", allowed_users=[1],
                      providers=provs, data_dir=str(tmp_path / "2")))
    assert llm2._sees_images(by["probed"]) is False
