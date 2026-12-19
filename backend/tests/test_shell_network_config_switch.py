"""limits.shell_network_unsandboxed reaches the card gate, as the variable does
(main 12-19).

The card gate asked shellrun.network_when_unsandboxed(), which read only
SOLUS_SHELL_NETWORK_UNSANDBOXED. A deployment that set the documented config
switch alone was refused at the card with "cannot prove its sandbox" while
the runner, handed the config value, would have run the command. These pin
that the config switch and the variable mean the same thing at the gate, and
that with neither set the refusal stands.
"""
import asyncio
from types import SimpleNamespace

import pytest

from solus import agent, shellrun, tools
from solus.store import Store

CURL = "curl -s --max-time 2 https://api.github.com/zen"


def _cfg(data_dir, switch):
    return SimpleNamespace(data_dir=data_dir, timezone="UTC",
                           shell_timeout=20, shell_sandbox=True,
                           shell_sandbox_required=False, shell_mem_mb=512,
                           shell_env_pass=(), shell_network_unsandboxed=switch,
                           code_exec_network=False, code_exec_nproc=64,
                           approval_mode="smart", shell_enabled=True)


@pytest.fixture(autouse=True)
def _no_proven_sandbox(monkeypatch):
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.delenv("SOLUS_SHELL_NETWORK_UNSANDBOXED", raising=False)


def test_the_config_switch_alone_opens_the_gate(tmp_path):
    cfg = _cfg(str(tmp_path), True)
    assert shellrun.network_needs_a_sandbox(cfg) is False
    # the front turn and the task path build their card through this helper
    assert agent._network_without_a_sandbox(CURL, cfg) == ""


def test_the_shell_tool_cards_instead_of_refusing_with_the_switch(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    ctx = tools.ToolContext(_cfg(str(d), True), Store(str(d)))
    ctx.is_worker = True
    ctx.task_id = 1
    out = asyncio.run(tools.run_tool("shell", {"command": CURL}, ctx))
    # still not run without the per-call approval, but not the sandbox wall
    assert out.startswith("I didn't run that"), out
    assert "cannot prove its sandbox" not in out, out
    assert "approved" in out, out


def test_with_neither_set_the_gate_still_refuses(tmp_path):
    cfg = _cfg(str(tmp_path), False)
    assert shellrun.network_needs_a_sandbox(cfg) is True
    assert shellrun.network_needs_a_sandbox() is True
    assert "cannot prove its sandbox" in agent._network_without_a_sandbox(
        CURL, cfg)


def test_the_variable_still_opens_it_without_a_config(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_SHELL_NETWORK_UNSANDBOXED", "1")
    assert shellrun.network_needs_a_sandbox() is False
    assert shellrun.network_needs_a_sandbox(_cfg(str(tmp_path), False)) \
        is False


def test_a_truthy_non_bool_is_not_the_switch(tmp_path):
    # config.py loads it as a bool; anything else (a mock, a string) must not
    # open the network by accident
    assert shellrun.network_needs_a_sandbox(
        SimpleNamespace(shell_network_unsandboxed="false")) is True
