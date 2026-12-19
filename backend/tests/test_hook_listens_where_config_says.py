"""The hook endpoint's host and port are settings in config.yaml (#186).

hooks.py read SOLUS_HOOK_HOST and SOLUS_HOOK_PORT and nothing wrote either, so
the one authenticated inbound POST could not be pointed anywhere a person
could reach. These load a real config file and check where the server binds.
"""

import asyncio
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import config as config_mod  # noqa: E402
from solus import hooks  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.store = None
        self.turns = []

    async def _delegate_fresh(self, title, brief):
        self.turns.append((title, brief))
        return (len(self.turns), True)

    def trace(self, *a, **k):
        pass


def _cfg(tmp_path, extra=""):
    p = tmp_path / "config.yaml"
    p.write_text(
        "telegram:\n  enabled: true\n  allowed_users: [123456789]\n"
        f"paths:\n  data: \"{tmp_path / 'data'}\"\n"
        "providers:\n  - name: p1\n    base_url: \"http://127.0.0.1:1\"\n"
        "    api_key_env: K1\n    model: m1\n" + extra, encoding="utf-8")
    return config_mod.load(str(p))


def _bound(app):
    async def go():
        srv = hooks.register(app)
        await hooks.start(app)
        try:
            return srv.host, srv.port
        finally:
            await hooks.stop(app)
    return asyncio.run(go())


def test_the_config_file_sets_where_the_hook_listens(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_HOOK_SECRET", "s")
    monkeypatch.delenv("SOLUS_HOOK_HOST", raising=False)
    monkeypatch.delenv("SOLUS_HOOK_PORT", raising=False)
    port = _free_port()
    cfg = _cfg(tmp_path, f"hook:\n  host: 127.0.0.1\n  port: {port}\n")
    assert (cfg.hook_host, cfg.hook_port) == ("127.0.0.1", port)
    assert _bound(App(cfg)) == ("127.0.0.1", port)


def test_the_environment_still_overrides_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_HOOK_SECRET", "s")
    env_port, file_port = _free_port(), _free_port()
    monkeypatch.setenv("SOLUS_HOOK_PORT", str(env_port))
    cfg = _cfg(tmp_path, f"hook:\n  port: {file_port}\n")
    assert _bound(App(cfg))[1] == env_port


def test_with_nothing_set_the_default_is_unchanged(tmp_path):
    cfg = _cfg(tmp_path)
    assert (cfg.hook_host, cfg.hook_port) == (hooks.DEFAULT_HOST,
                                              hooks.DEFAULT_PORT)
