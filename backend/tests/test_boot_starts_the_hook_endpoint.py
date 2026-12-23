"""A live boot binds the hook endpoint (#158).

hooks.register() builds the server in Stick.__init__; until run_forever called
hooks.start() nothing listened, so a configured webhook answered nothing. This
drives the boot path itself (run_forever, halted just after the early starts)
and then knocks on the port, so removing the start call turns it red.
"""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from stick import hooks  # noqa: E402
from stick.agent import Stick  # noqa: E402
from stick.llm import LLM  # noqa: E402
from stick.store import Store  # noqa: E402
from test_core import (APPS, FakeTG, MockLLMServer, Provider,  # noqa: E402
                       make_cfg)


class _Stop(Exception):
    pass


def test_run_forever_binds_the_hook_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("STICK_HOOK_SECRET", "test-secret")
    monkeypatch.setenv("STICK_HOOK_NAMES", "github")
    monkeypatch.setenv("STICK_HOOK_PORT", "0")
    srv = MockLLMServer([])
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [Provider(name="p1", base_url=srv.url,
                                       api_key_env="K1", model="m1")])
    cfg.require_search = False
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    APPS.append(app)
    assert app.hooks is not None, "the hook server was not even registered"

    async def _halt():
        raise _Stop()
    app._boot_recovery = _halt

    async def go():
        with pytest.raises(_Stop):
            await app.run_forever()
        try:
            port = app.hooks.port
            assert port, "the hook server never bound a port"
            _, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), 2)
            writer.close()
        finally:
            await hooks.stop(app)

    try:
        asyncio.run(go())
    finally:
        srv.stop()
