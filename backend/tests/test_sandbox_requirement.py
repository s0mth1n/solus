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
    """Nothing confines the command, and the note has to say so.

    THE KERNEL DECIDES WHICH SENTENCE THIS BOX SAYS (12-17), so the test has
    to decide the kernel: without this, a machine with landlock got the wall's
    sentence and this one went red for a reason that has nothing to do with
    the code under test. No wall is forced here, so the note must claim
    nothing confines the command.
    """
    from solus import landlock
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0})
    out = asyncio.run(tools.run_tool("shell", {"command": "echo hi"},
                                     _ctx(tmp_path, required=False)))
    assert out.startswith("exit 0"), out
    assert "hi" in out
    assert "no sandbox" in out and "no network is withheld" in out, out
    assert "nothing confines this command" in out, out
    assert "landlock confines" not in out, out


def test_an_optional_box_with_a_wall_says_the_wall_is_what_confines_it(
        monkeypatch, tmp_path, no_sandbox):
    """The other sentence, and the reason it exists: a note that says nothing
    confines the command, printed next to a landlock wall, is false in the
    other direction - and the network half of it is not withheld by a wall
    either, so the note has to say which one it has.
    """
    from solus import landlock
    if not landlock.probe()["available"]:
        # THE SENTENCE THIS TEST ASSERTS NEEDS A KERNEL THAT CAN BUILD THE
        # WALL. Forcing the probe to say yes on a kernel with no landlock
        # makes the child fail closed (126, "the filesystem wall could not be
        # applied") - a refusal, not the note - so the assertion below would
        # be measuring this box's kernel rather than the code.
        pytest.skip("no landlock on this kernel: the wall cannot be built "
                    "here, so this box cannot produce the sentence")
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "Solus-live"))
    (tmp_path / "Solus-live").mkdir()
    (tmp_path / "out").mkdir(exist_ok=True)
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": True, "abi": 6})
    out = asyncio.run(tools.run_tool("shell", {"command": "echo hi"},
                                     _ctx(tmp_path, required=False)))
    assert out.startswith("exit 0"), out
    assert "hi" in out
    assert "no bubblewrap sandbox" in out, out
    assert "landlock confines this command" in out, out
    assert "nothing confines this command" not in out, out
