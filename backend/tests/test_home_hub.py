"""His home hub (row 81): off by default, reads apart from writes, a card
before any change, only the configured devices, and a down device is a
sentence.

Every HTTP call here goes to an httpx.MockTransport. Nothing contacts a real
hub, device or service, and the token is a made-up string in a made-up
environment variable.
"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from stick import agent as agent_mod
from stick import config, home, tools
from stick.store import Store
from stick.tools import ToolContext, filter_tools, run_tool, tool_allowed

TOKEN_ENV = "SOLUS_TEST_HOME_TOKEN"
BASE = "http://hub.test:8123"
ENTITIES = [{"id": "light.kitchen", "name": "Kitchen light"},
            "switch.kettle",
            {"id": "climate.hall", "name": "Hall thermostat"}]
HOME_NAMES = {t["function"]["name"] for t in tools.HOME_TOOLS}


def run(c):
    return asyncio.run(c)


class Hub:
    """A fake hub: records every request and answers from a handler."""

    def __init__(self, handler=None):
        self.requests = []
        self._handler = handler or self._ok

    @staticmethod
    def _ok(request):
        if request.method == "GET":
            return httpx.Response(200, json={
                "entity_id": request.url.path.rsplit("/", 1)[-1],
                "state": "on", "attributes": {"brightness": 180}})
        return httpx.Response(200, json=[])

    def __call__(self, request):
        self.requests.append(request)
        return self._handler(request)


@pytest.fixture(autouse=True)
def _fresh_hub(monkeypatch):
    monkeypatch.setattr(home, "_DOWN", {})
    monkeypatch.setattr(home, "_TRANSPORT", None)
    monkeypatch.setenv(TOKEN_ENV, "fake-token-for-tests")
    yield


def _install(monkeypatch, hub):
    monkeypatch.setattr(home, "_TRANSPORT", httpx.MockTransport(hub))
    return hub


def _cfg(tmp_path, **kw):
    base = dict(data_dir=str(tmp_path), timezone="Asia/Calcutta",
                home_base_url=BASE, home_token_env=TOKEN_ENV,
                home_entities=list(ENTITIES))
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx(cfg, tmp_path):
    return ToolContext(cfg, Store(str(tmp_path)))


class App:
    """The bits of Solus the home tools touch: the card and the trace."""

    def __init__(self, cfg, grant=True, hub=None):
        self.cfg = cfg
        self.grant = grant
        self.hub = hub
        self.asked = []
        self.sent_before_card = []
        self.traced = []

    async def _ask_approval(self, task_id, text, key="", **kw):
        # what had reached the hub by the time he was asked
        self.sent_before_card.append(
            len(self.hub.requests) if self.hub is not None else 0)
        self.asked.append((text, kw))
        return self.grant

    def _new_request_id(self):
        return 900001

    def trace(self, event, **kw):
        self.traced.append((event, kw))


def _write_config(tmp_path, home_section=None):
    data = {"paths": {"data": str(tmp_path / "data")},
            "services": {"app_api": True},
            "providers": [{"name": "p", "base_url": "https://p.test/v1",
                           "model": "m", "api_key_env": "P_KEY"}]}
    if home_section is not None:
        data["home"] = home_section
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    return str(path)


# ---------- off by default ----------

def test_with_no_endpoint_configured_the_home_tools_are_not_offered(
        tmp_path, monkeypatch):
    hub = _install(monkeypatch, Hub())
    cfg = config.load(_write_config(tmp_path))
    assert cfg.home_base_url == "" and cfg.home_token_env == ""
    assert cfg.home_entities == []
    assert not home.configured(cfg)
    assert tools.home_tools(cfg) == []
    ctx = _ctx(cfg, tmp_path)
    # not in the schema, and not runnable through the door either
    assert filter_tools(tools.HOME_TOOLS, ctx) == []
    for name in HOME_NAMES:
        assert not tool_allowed(name, ctx), name
    out = run(run_tool("home_turn_on", {"device": "light.kitchen"}, ctx,
                       app=App(cfg, hub=hub)))
    assert out.startswith("error:"), out
    assert hub.requests == []
    # one missing piece is enough to keep it off
    for missing in ("home_base_url", "home_token_env", "home_entities"):
        part = _cfg(tmp_path, **{missing: [] if missing == "home_entities"
                                 else ""})
        assert not home.configured(part), missing
        assert filter_tools(tools.HOME_TOOLS, _ctx(part, tmp_path)) == []


def test_the_home_section_is_read_from_config(tmp_path):
    cfg = config.load(_write_config(tmp_path, {
        "base_url": BASE + "/", "token_env": TOKEN_ENV,
        "entities": ENTITIES}))
    assert cfg.home_base_url == BASE
    assert home.configured(cfg)
    assert {t["function"]["name"] for t in tools.home_tools(cfg)} \
        == HOME_NAMES


def test_with_a_hub_configured_reads_and_writes_are_separate_tools(tmp_path):
    cfg = _cfg(tmp_path)
    offered = {t["function"]["name"]
               for t in filter_tools(tools.HOME_TOOLS, _ctx(cfg, tmp_path))}
    assert offered == HOME_NAMES
    assert set(home.READ_TOOLS) | set(home.WRITE_TOOLS) == HOME_NAMES
    assert not set(home.READ_TOOLS) & set(home.WRITE_TOOLS)
    assert tools.TOOLSETS["home"] == HOME_NAMES


# ---------- a change waits for his yes ----------

def test_a_mutating_call_produces_a_card_and_does_nothing_until_approved(
        tmp_path, monkeypatch):
    hub = _install(monkeypatch, Hub())
    cfg = _cfg(tmp_path)
    ctx = _ctx(cfg, tmp_path)

    app = App(cfg, grant=False, hub=hub)
    out = run(run_tool("home_turn_on", {"device": "Kitchen light"}, ctx,
                       app=app))
    assert out.startswith("denied:"), out
    assert hub.requests == [], "a denied change reached the hub"
    assert len(app.asked) == 1
    card, kw = app.asked[0]
    assert "Kitchen light" in card and "light.kitchen" in card
    assert "turn on" in card.lower()
    assert kw.get("target") == "light.kitchen"

    app = App(cfg, grant=True, hub=hub)
    out = run(run_tool("home_set_temperature",
                       {"device": "Hall thermostat", "temperature": 21}, ctx,
                       app=app))
    assert out.startswith("done:"), out
    assert app.sent_before_card == [0], "the hub was called before the card"
    assert "21" in app.asked[0][0] and "climate.hall" in app.asked[0][0]
    assert len(hub.requests) == 1
    req = hub.requests[0]
    assert req.method == "POST"
    assert req.url.path == "/api/services/climate/set_temperature"
    assert json.loads(req.content) == {"entity_id": "climate.hall",
                                       "temperature": 21}
    assert req.headers["Authorization"] == "Bearer fake-token-for-tests"


def test_a_write_with_no_way_to_ask_is_refused(tmp_path, monkeypatch):
    hub = _install(monkeypatch, Hub())
    cfg = _cfg(tmp_path)
    out = run(home.home_turn_off({"device": "switch.kettle"},
                                 _ctx(cfg, tmp_path), app=None))
    assert out.startswith("refused:"), out
    assert hub.requests == []


def test_a_read_asks_nothing_and_reads(tmp_path, monkeypatch):
    hub = _install(monkeypatch, Hub())
    cfg = _cfg(tmp_path)
    app = App(cfg, hub=hub)
    out = run(run_tool("home_state", {"device": "kitchen light"},
                       _ctx(cfg, tmp_path), app=app))
    assert "light.kitchen" in out and "on" in out, out
    assert app.asked == []
    assert [r.method for r in hub.requests] == ["GET"]
    assert hub.requests[0].url.path == "/api/states/light.kitchen"


def test_home_writes_are_consequential_and_reads_are_not(tmp_path):
    fake = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)),
                           mcp=None, _CONSEQUENTIAL_PHONE=())
    for name in home.WRITE_TOOLS:
        assert agent_mod.Stick._is_consequential(fake, name, {}), name
    for name in home.READ_TOOLS:
        assert not agent_mod.Stick._is_consequential(fake, name, {}), name


# ---------- a down device is a sentence ----------

def test_a_failed_device_call_is_a_sentence_and_a_trace_line_not_a_storm(
        tmp_path, monkeypatch):
    def down(request):
        raise httpx.ConnectError("connection refused", request=request)

    hub = _install(monkeypatch, Hub(down))
    cfg = _cfg(tmp_path)
    ctx = _ctx(cfg, tmp_path)
    app = App(cfg, hub=hub)
    outs = [run(run_tool("home_state", {"device": "switch.kettle"}, ctx,
                         app=app)) for _ in range(5)]
    for out in outs:
        assert isinstance(out, str) and out.startswith("error:"), out
        assert "Traceback" not in out
    assert "did not answer" in outs[0]
    # one attempt, then the hub is left alone: five asks, one request
    assert len(hub.requests) == 1, len(hub.requests)
    events = [e for e, _ in app.traced]
    assert events.count("home_call_failed") == 1, events
    assert "home_call_skipped_down" in events
    # a write in the cool-down is refused after his yes without a request
    out = run(run_tool("home_turn_on", {"device": "switch.kettle"}, ctx,
                       app=App(cfg, hub=hub)))
    assert out.startswith("error:") and len(hub.requests) == 1, out


def test_a_hub_error_answer_is_a_sentence(tmp_path, monkeypatch):
    hub = _install(monkeypatch, Hub(lambda r: httpx.Response(500)))
    cfg = _cfg(tmp_path)
    out = run(run_tool("home_turn_off", {"device": "switch.kettle"},
                       _ctx(cfg, tmp_path), app=App(cfg, hub=hub)))
    assert out.startswith("error:") and "500" in out, out


def test_a_token_with_a_trailing_newline_is_sent_trimmed(
        tmp_path, monkeypatch):
    # an env file usually leaves a newline on the value; sent as is the
    # header is illegal and the hub reads as down for a minute
    hub = _install(monkeypatch, Hub())
    monkeypatch.setenv(TOKEN_ENV, "fake-token-for-tests\n")
    cfg = _cfg(tmp_path)
    out = run(run_tool("home_state", {"device": "switch.kettle"},
                       _ctx(cfg, tmp_path), app=App(cfg, hub=hub)))
    assert not out.startswith("error:"), out
    assert hub.requests[0].headers["Authorization"] \
        == "Bearer fake-token-for-tests"


def test_a_malformed_token_is_a_sentence_that_never_carries_the_token(
        tmp_path, monkeypatch):
    # a header error's message and repr carry the header value; neither the
    # sentence nor any trace line may, and a bad token is not a down hub
    hub = _install(monkeypatch, Hub())
    secret = "fake-t\u00f8ken-for-tests"
    monkeypatch.setenv(TOKEN_ENV, secret)
    cfg = _cfg(tmp_path)
    ctx = _ctx(cfg, tmp_path)
    ctx_traced = []
    monkeypatch.setattr(ctx, "trace", lambda ev, **kw:
                        ctx_traced.append((ev, kw)), raising=False)
    app = App(cfg, hub=hub)
    out = run(run_tool("home_state", {"device": "switch.kettle"}, ctx,
                       app=app))
    assert out.startswith("error: the request to the home hub"), out
    everything = out + repr(app.traced) + repr(ctx_traced)
    assert "\u00f8" not in everything and secret not in everything
    assert [e for e, _ in app.traced] == ["home_call_failed"]
    assert home._DOWN == {}, "a bad token started the down cool-down"


# ---------- only the configured devices ----------

def test_a_device_not_in_the_configured_list_cannot_be_addressed(
        tmp_path, monkeypatch):
    hub = _install(monkeypatch, Hub())
    cfg = _cfg(tmp_path)
    ctx = _ctx(cfg, tmp_path)
    app = App(cfg, hub=hub)
    for name, args in (("home_state", {"device": "light.garage"}),
                       ("home_turn_on", {"device": "Garage light"}),
                       ("home_turn_off", {"device": "lock.front_door"}),
                       ("home_set_temperature",
                        {"device": "climate.bedroom", "temperature": 30})):
        out = run(run_tool(name, args, ctx, app=app))
        assert out.startswith("refused:"), (name, out)
        assert "not one of the devices" in out, out
    assert hub.requests == [], "an unlisted device reached the hub"
    assert app.asked == [], "an unlisted device got a card"
    # and the list itself comes from config, never from the hub
    out = run(run_tool("home_devices", {}, ctx, app=app))
    assert "light.kitchen" in out and "climate.hall" in out
    assert hub.requests == []


# ---------- the real turn ----------

def _stick(tmp_path, script, **home_kw):
    from test_core import (APPS, FakeTG, LLM, MockLLMServer, Provider,
                           Stick, key_every_call_to_its_turn, make_cfg)
    import os
    srv = MockLLMServer(script)
    os.environ["K1"] = "test"
    provs = [Provider(name="p1", base_url=srv.url, api_key_env="K1",
                      model="m1")]
    cfg = make_cfg(tmp_path, provs, **home_kw)
    cfg.require_search = False
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    APPS.append(app)
    key_every_call_to_its_turn(app)
    return app, srv


def _front_tool_names(srv):
    names = set()
    for body in srv.requests:
        for t in body.get("tools") or []:
            names.add(t.get("function", {}).get("name"))
    return names


def test_the_running_app_offers_nothing_by_default_and_the_tools_once_set(
        tmp_path, monkeypatch):
    # the app's own model-list probe would reach out to a real host; this
    # test contacts nothing but the loopback model mock and the fake hub
    from stick import modelcaps
    monkeypatch.setattr(modelcaps, "stale", lambda store: False)
    hub = _install(monkeypatch, Hub())
    off, srv_off = _stick(tmp_path / "off", {"front": [{"content": "ok"}]})
    assert not any(t["function"]["name"] in HOME_NAMES
                   for t in off._extra_tools)
    run(asyncio.wait_for(off._front_turn("turn on the kitchen light", None,
                                         1), timeout=25))
    assert srv_off.requests, "the front turn never called the model"
    assert not _front_tool_names(srv_off) & HOME_NAMES

    on, srv_on = _stick(
        tmp_path / "on",
        {"front": [{"tool_calls": [("home_turn_on",
                                    {"device": "Kitchen light"})]},
                   {"content": "He did not approve it."}]},
        home_base_url=BASE, home_token_env=TOKEN_ENV,
        home_entities=list(ENTITIES))
    assert HOME_NAMES <= {t["function"]["name"] for t in on._extra_tools}
    asked = []

    async def no(task_id, text, key="", **kw):
        asked.append(text)
        return False

    on._ask_approval = no
    run(asyncio.wait_for(on._front_turn("turn on the kitchen light", None,
                                        1), timeout=25))
    assert HOME_NAMES <= _front_tool_names(srv_on)
    assert asked and "Kitchen light" in asked[0], asked
    assert hub.requests == [], "the change reached the hub without his yes"
