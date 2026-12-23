"""The key gateway is an extension, never a requirement (owner, 12-16).

Four rules; this file pins the three that are about absence:

  * off by default: Stick runs on its own provider pool with no gateway
    process, no extra config and no extra dependency;
  * nothing on the turn path imports it or needs it present;
  * enabled but not running: Stick falls back to direct provider calls and
    says so once instead of failing the turn.

The fourth (on by one config block) is the example config asserted here.
"""
import os
import socket

import yaml

from stick.agent import Stick
from stick.config import Provider
from stick.llm import LLM, _gateway_entry
from stick.store import Store
from test_core import FakeTG, make_app, make_cfg, make_unimportable, run


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_the_gateway_is_off_by_default(tmp_path):
    """No gateway block means no gateway: the example config ships it off,
    and a config built without the block keeps it off."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    raw = yaml.safe_load(open(os.path.join(here, "config.example.yaml")))
    assert (raw.get("gateway") or {}).get("enabled") is False
    provs = [Provider(name="p1", base_url="http://127.0.0.1:1/v1",
                      api_key_env="K1", model="m1")]
    assert make_cfg(tmp_path, provs).gateway_enabled is False


def test_a_turn_completes_with_the_gateway_module_absent(tmp_path,
                                                         monkeypatch):
    """The default-off path: with the gateway module unimportable, an app
    builds and a whole front turn completes on the provider pool. If
    anything on the turn path imported stick.gateway, this would raise
    ModuleNotFoundError instead of answering."""
    # both halves of "not importable": sys.modules and the attribute
    # the import machinery leaves on the package (12-19)
    make_unimportable(monkeypatch, "stick.gateway")
    try:
        from stick import gateway  # noqa: F401 - the import IS the test
        raised = False
    except Exception:
        raised = True
    # without this the test is vacuously green on any box where another file
    # has already imported the gateway: the stub is bypassed and the turn is
    # "answered without a gateway" that was in fact loaded (12-19)
    assert raised, "the fake outage did not take"
    app, srv = make_app(tmp_path, [{"content": "answered without a gateway"}])
    assert app.gateway is None
    try:
        run(app.handle({"text": "hello", "message_id": 1}))
        said = " ".join(t for _, t in app.tg.sent)
        assert "answered without a gateway" in said, app.tg.sent
    finally:
        srv.stop()


def test_an_enabled_gateway_that_cannot_start_leaves_turns_working(tmp_path):
    """Enabled but not running: the port is already taken, so start() fails.
    The app says so once, and a turn still completes on the providers."""
    port = _free_port()
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", port))
    blocker.listen(1)
    try:
        from test_core import MockLLMServer
        srv = MockLLMServer([{"content": "still here"}])
        provs = [Provider(name="p1", base_url=srv.url, api_key_env="K1",
                          model="m1")]
        os.environ["K1"] = "test"
        cfg = make_cfg(tmp_path, provs, gateway_enabled=True,
                       gateway_host="127.0.0.1", gateway_port=port,
                       gateway_probe=False)
        app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
        assert app.gateway is not None           # built, but not serving
        run(app.gateway.serve_guarded(app))      # returns instead of raising
        assert "key gateway is off" in app.gateway_absent
        said = [t for _, t in app.tg.sent]
        assert any("key gateway is off" in t for t in said), said
        run(app.handle({"text": "hello", "message_id": 1}))
        assert any("still here" in t for t in [x for _, x in app.tg.sent])
        srv.stop()
    finally:
        blocker.close()


def test_a_provider_pointing_at_an_absent_gateway_falls_back(tmp_path):
    """A deployment that points a provider at the gateway, with the gateway
    not running: that entry is skipped with no cooldown, the direct provider
    answers the turn, and the reason is recorded once."""
    dead = _free_port()
    from test_core import MockLLMServer
    srv = MockLLMServer([{"content": "direct provider answered"},
                         {"content": "direct provider answered"}])
    provs = [Provider(name="gw", base_url=f"http://127.0.0.1:{dead}/v1",
                      api_key_env="K1", model="m1"),
             Provider(name="direct", base_url=srv.url, api_key_env="K1",
                      model="m2")]
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, provs, gateway_enabled=True,
                   gateway_host="127.0.0.1", gateway_port=dead)
    events = []
    llm = LLM(cfg)
    llm.on_event = lambda ev, **kw: events.append((ev, kw))
    try:
        out = run(llm.chat([{"role": "user", "content": "hi"}]))
        assert out["content"] == "direct provider answered"
        assert llm.last_served == "direct"
        assert "not running" in llm.gateway_absent
        assert [e for e, _ in events].count("gateway_absent") == 1
        assert llm._down_until.get("gw", 0) == 0, "the entry is not benched"
        out2 = run(llm.chat([{"role": "user", "content": "again"}]))
        assert out2["content"] == "direct provider answered"
        assert [e for e, _ in events].count("gateway_absent") == 1
    finally:
        srv.stop()


def test_a_provider_that_is_not_the_gateway_is_not_treated_as_one(tmp_path):
    """Only a loopback entry on the gateway's own port is the gateway; an
    ordinary provider on another port keeps its normal handling."""
    port = _free_port()
    provs = [Provider(name="p1", base_url="http://127.0.0.1:1/v1",
                      api_key_env="K1", model="m1")]
    cfg = make_cfg(tmp_path, provs, gateway_enabled=True,
                   gateway_host="127.0.0.1", gateway_port=port)
    p = cfg.providers[0]
    p.base_url = f"http://127.0.0.1:{port}/v1"
    assert _gateway_entry(p, cfg) is True
    p.base_url = f"http://127.0.0.1:{port + 1}/v1"
    assert _gateway_entry(p, cfg) is False
    cfg.gateway_enabled = False
    p.base_url = f"http://127.0.0.1:{port}/v1"
    assert _gateway_entry(p, cfg) is False
