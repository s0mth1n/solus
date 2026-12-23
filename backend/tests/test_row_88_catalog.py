"""Row 88, model catalog and capability probing: the catalog decides.

tests/test_modelcaps.py pins modelcaps on its own (parse, TTL, floor) and
the LLM's vision filter with a lookup the test wires by hand. Neither shows
the agent's own path: the boot probe fetching the public catalog through the
LLM's client, the agent handing photo routing the probed table, the cache
keeping the next boot off the network, and a model the catalog does not list
falling back to the owner's config flag. That path is what this file pins,
through Stick._probe_model_caps, Stick._wire_model_caps and
LLM._sees_images - the call photo routing makes.

Red by stubbing modelcaps.vision (every probed provider reads as blind), by
emptying Stick._wire_model_caps (the lookup is never set, so the config flag
alone decides), or by dropping the stale() check in _probe_model_caps (the
second probe fetches again).
"""
import asyncio
import json
import time

from stick import modelcaps
from stick.agent import Stick
from stick.config import Config, Provider
from stick.llm import LLM
from stick.store import Store

# the OpenRouter /api/v1/models shape: modalities under architecture
CATALOG = {"data": [
    {"id": "stealth/tinsel-alpha",
     "architecture": {"input_modalities": ["text", "image"]},
     "supported_parameters": ["tools"]},
    {"id": "meta/llama-3.1-8b",
     "architecture": {"input_modalities": ["text"]},
     "supported_parameters": ["tools"]},
]}


class _Resp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


class _Client:
    """Stands in for llm._client; counts fetches, never touches a network."""

    def __init__(self, body=CATALOG, fail=False):
        self.body, self.fail, self.urls = body, fail, []

    async def get(self, url, timeout=0):
        self.urls.append(url)
        if self.fail:
            raise OSError("no route to host")
        return _Resp(self.body)


def _agent(tmp_path, monkeypatch):
    monkeypatch.setenv("K_R88", "k")
    provs = [
        # vision unset in config; the catalog lists the base id with image
        # input, and the :free suffix shares its modalities
        Provider(name="probed", base_url="http://a/v1", api_key_env="K_R88",
                 model="stealth/tinsel-alpha:free", vision=False),
        # the catalog lists it as text only
        Provider(name="blind", base_url="http://b/v1", api_key_env="K_R88",
                 model="meta/llama-3.1-8b", vision=False),
        # not in the catalog at all: the config flag decides, both ways
        Provider(name="selfhosted", base_url="http://c/v1",
                 api_key_env="K_R88", model="local/unlisted", vision=False),
        Provider(name="flagged", base_url="http://d/v1", api_key_env="K_R88",
                 model="local/unlisted-vl", vision=True),
    ]
    a = object.__new__(Stick)
    a.store = Store(str(tmp_path / "store"))
    a.llm = LLM(Config(telegram_token_env="T", allowed_users=[1],
                       providers=provs, data_dir=str(tmp_path)))
    a.traced = []
    a.trace = lambda ev, **kw: a.traced.append((ev, kw))
    return a, {p.name: p for p in provs}


def _sees(a, by):
    return {n: a.llm._sees_images(p) for n, p in by.items()}


def test_boot_probe_catalog_decides_photo_routing(tmp_path, monkeypatch):
    a, by = _agent(tmp_path, monkeypatch)
    client = _Client()
    a.llm._client = client

    # before the probe and the wiring, only the config flag speaks
    assert _sees(a, by) == {"probed": False, "blind": False,
                            "selfhosted": False, "flagged": True}

    asyncio.run(a._probe_model_caps())
    assert client.urls == [modelcaps.URL]          # the public catalog
    assert ("model_caps", {"models": 2}) in a.traced
    a._wire_model_caps()

    # the catalog's modalities now decide: image input -> photos route
    # there; text-only stays blind; an unlisted id falls back to the flag
    assert _sees(a, by) == {"probed": True, "blind": False,
                            "selfhosted": False, "flagged": True}

    # cached: a second boot inside the TTL does not fetch again
    asyncio.run(a._probe_model_caps())
    assert client.urls == [modelcaps.URL]

    # the catalog changes its mind and the cache goes stale: the next probe
    # fetches, and the new answer is the one photo routing reads
    a.store.kv_set(modelcaps._KV, json.dumps({
        "ts": time.time() - modelcaps.TTL_S - 1,
        "models": json.loads(a.store.kv_get(modelcaps._KV))["models"]}))
    client.body = {"data": [
        {"id": "stealth/tinsel-alpha",
         "architecture": {"input_modalities": ["text"]}},
        {"id": "meta/llama-3.1-8b",
         "architecture": {"input_modalities": ["text", "image"]}},
    ]}
    asyncio.run(a._probe_model_caps())
    assert client.urls == [modelcaps.URL, modelcaps.URL]
    assert _sees(a, by) == {"probed": False, "blind": True,
                            "selfhosted": False, "flagged": True}


def test_failed_probe_leaves_the_config_flag_in_charge(tmp_path, monkeypatch):
    """No network at boot: the probe is best-effort, never raises, and with
    no fresh table every provider is judged by its config flag alone."""
    a, by = _agent(tmp_path, monkeypatch)
    a.llm._client = _Client(fail=True)
    asyncio.run(a._probe_model_caps())             # must not raise
    assert [ev for ev, _ in a.traced] == ["model_caps_failed"]
    a._wire_model_caps()
    assert _sees(a, by) == {"probed": False, "blind": False,
                            "selfhosted": False, "flagged": True}


def test_boot_wires_the_probed_table_into_photo_routing():
    """The two tests above call _wire_model_caps by hand because booting the
    whole agent is not a unit test. This pins that the boot path itself
    makes the call, so the catalog cannot quietly stop deciding in
    production while the unit tests stay green."""
    import inspect
    src = inspect.getsource(Stick.run_forever)
    assert "self._wire_model_caps()" in src
    assert "self._probe_model_caps()" in src
