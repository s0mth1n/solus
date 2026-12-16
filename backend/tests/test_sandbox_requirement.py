"""The note is honest either way; on a REQUIRED box the answer is a refusal.

Two boxes, one difference - whether the sandbox is required - and the answer
has to differ with it (main 12-16). Where it is required and cannot be proven,
a command is refused and does not run; where it is not required, it runs
unconfined and the note says exactly what that means. A note describing a hole
on a required box would be the hole, described.
"""

import asyncio
import types

import pytest

from solus import shellrun, tools
from solus.store import Store


def _ctx(tmp_path, required):
    cfg = types.SimpleNamespace(
        data_dir=str(tmp_path), timezone="UTC", shell_timeout=30,
        shell_sandbox=True, shell_sandbox_required=required,
        shell_mem_mb=512, shell_env_pass=(), shell_network_unsandboxed=False,
        code_exec_network=False, code_exec_nproc=64, approval_mode="smart",
        shell_enabled=True)
    ctx = tools.ToolContext(cfg, Store(str(tmp_path)))
    ctx.is_worker = True
    ctx.task_id = 1
    return ctx


@pytest.fixture
def no_sandbox(monkeypatch):
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.setattr(shellrun, "_STATE", {}, raising=False)


def test_a_required_box_refuses_instead_of_running(monkeypatch, tmp_path,
                                                   no_sandbox):
    out = asyncio.run(tools.run_tool("shell", {"command": "echo hi"},
                                     _ctx(tmp_path, required=True)))
    assert out.startswith("exit 126"), out
    assert "refused" in out, out
    assert "\nhi" not in out, out


def test_an_optional_box_runs_and_says_what_that_means(monkeypatch, tmp_path,
                                                       no_sandbox):
    out = asyncio.run(tools.run_tool("shell", {"command": "echo hi"},
                                     _ctx(tmp_path, required=False)))
    assert out.startswith("exit 0"), out
    assert "hi" in out
    assert "no sandbox" in out and "no network is withheld" in out, out
