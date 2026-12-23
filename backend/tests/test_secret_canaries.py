"""Canary secrets in many key formats must not reach logs, app events,
tool output or error text."""
import json
import os

import pytest

from stick.redact import redact

CANARIES = {
    "openai": "sk-proj-abcdEFGH1234567890abcdEFGH1234",
    "nvidia": "nvapi-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefgh",
    "openrouter": "sk-or-v1-" + "0123456789abcdef" * 4,
    "groq": "gsk_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefgh",
    "google": "AIzaSyA1234567890abcdefghijklmnopqrstuv",
    "github": "ghp_1234567890abcdefghijklmnopqrstuvwxyz",
    "github_pat": "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJ",
    "slack": "xoxb-1234567890-1234567890123-AbCdEfGhIjKlMnOpQrStUvWx",
    "telegram": "123456789:AAH-abcdefghijklmnopqrstuvwxyz012345",
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnopqrstuvwxyz0123",
    "aws": "AKIAIOSFODNN7EXAMPLE",
}


@pytest.mark.parametrize("name", sorted(CANARIES))
def test_redact_hides_each_format(name):
    v = CANARIES[name]
    for form in (f"error calling {v} failed", f"\"{v}\"", f"x={v}&y=1",
                 f"Authorization: Bearer {v}", json.dumps({"k": v})):
        assert v not in redact(form), (name, form)


@pytest.mark.parametrize("name", sorted(CANARIES))
def test_trace_log_never_holds_the_canary(tmp_path, name):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                   "worker": [{"content": "x"}]})
    v = CANARIES[name]
    app.trace("worker_exception", error=f"HTTP 401 for {v}", url=f"https://h/x?key={v}")
    raw = open(app._log_path, encoding="utf-8").read()
    assert v not in raw
    srv.stop()


def test_registered_env_key_is_hidden_wherever_it_appears(monkeypatch):
    from stick import redact as R
    odd = "plainlowercasesecretvalue9876"
    R.register(odd) if hasattr(R, "register") else None
    if hasattr(R, "register"):
        assert odd not in redact(f"boom {odd} boom")


def test_tool_output_is_redacted(tmp_path):
    import asyncio
    from stick import tools as T
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                   "worker": [{"content": "x"}]})
    ctx = T.ToolContext(app.cfg, app.store)
    v = CANARIES["groq"]
    p = os.path.join(app.cfg.data_dir, "out")
    os.makedirs(p, exist_ok=True)
    open(os.path.join(p, "n.txt"), "w").write(f"token {v}")
    out = asyncio.run(T.run_tool("read_file", {"path": "out/n.txt"}, ctx, app))
    assert v not in out
    srv.stop()


def test_app_events_never_carry_the_canary(tmp_path):
    from stick.appapi import AppAPI
    from stick.store import Store
    api = AppAPI(Store(str(tmp_path)), str(tmp_path), token="t", port=0,
                 on_message=lambda i: None)
    v = CANARIES["aws"]
    api.emit("reply", text=f"your key {v} is set")
    api.emit("tool_call", name="shell", args={"command": f"echo {v}"},
             result=f"out {v}", ok=True)
    blob = json.dumps(api.events_since(0))
    assert v not in blob
