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

from stick import shellrun, tools
from stick.store import Store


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


def test_a_required_box_refuses_when_no_rung_can_confine_it(monkeypatch,
                                                           tmp_path,
                                                           no_sandbox):
    """A REQUIRED BOX IS SATISFIED BY ANY PROVEN RUNG, AND BY NOTHING LESS
    (12-19). Landlock counts as confinement, so the ladder has to be taken
    down entirely before this refusal is the answer - which is the box this
    test is about."""
    from stick import confinement, landlock, sandbox
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0, "why": ""})
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "not attempted"})

    def _no_firejail(*a, **k):
        raise sandbox.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(sandbox, "resolve_launcher", _no_firejail)
    confinement.reset()
    out = asyncio.run(tools.run_tool("shell", {"command": "echo hi"},
                                     _ctx(tmp_path, required=True)))
    assert out.startswith("exit 126"), out
    assert "refused" in out, out
    assert "\nhi" not in out, out


def test_a_box_with_no_rung_left_runs_and_says_nothing_confined_it(monkeypatch,
                                                           tmp_path,
                                                           no_sandbox):
    """THE LAST RUNG RUNS THE COMMAND AND SAYS PLAINLY WHAT IT IS (12-19).

    This test used to assert that the note was a parenthetical nobody had to
    read. The rung is still a run, because refusing every command turns a
    missing package into an agent that does not work, but the sentence now
    names all three rungs and says what running unconfined means. The refusal
    is the required box's answer, tested above.
    """
    from stick import confinement, landlock, sandbox
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0,
                                 "why": "no landlock here"})

    def _no_firejail(*a, **k):
        raise sandbox.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(sandbox, "resolve_launcher", _no_firejail)
    confinement.reset()
    out = asyncio.run(tools.run_tool("shell", {"command": "echo hi"},
                                     _ctx(tmp_path, required=False)))
    assert out.startswith("exit 0"), out
    assert "hi" in out, out
    assert "no sandbox on this box" in out, out
    assert "nothing confined this command" in out, out
    assert "bubblewrap" in out and "landlock" in out and "firejail" in out, out


def test_an_optional_box_with_a_wall_says_the_wall_is_what_confines_it(
        monkeypatch, tmp_path, no_sandbox):
    """The other sentence, and the reason it exists: a note that says nothing
    confines the command, printed next to a landlock wall, is false in the
    other direction - and the network half of it is not withheld by a wall
    either, so the note has to say which one it has.
    """
    from stick import landlock
    if not landlock.probe()["available"]:
        # THE SENTENCE THIS TEST ASSERTS NEEDS A KERNEL THAT CAN BUILD THE
        # WALL. Forcing the probe to say yes on a kernel with no landlock
        # makes the child fail closed (126, "the filesystem wall could not be
        # applied") - a refusal, not the note - so the assertion below would
        # be measuring this box's kernel rather than the code.
        pytest.skip("no landlock on this kernel: the wall cannot be built "
                    "here, so this box cannot produce the sentence")
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "Solus-live"))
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
