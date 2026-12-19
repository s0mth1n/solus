"""The harness can run a git hook, and says so when it cannot.

#212: this box sets GIT_CONFIG_PARAMETERS='core.hookspath=/dev/null', so a
hook never fires and every hook test is green on nothing. The `hooks_live`
fixture in conftest removes that variable and proves a hook fires with a real
commit; these tests hold both halves of that promise, so the fixture itself
cannot rot into a quiet pass.
"""
import subprocess

import pytest


def test_the_fixture_really_runs_a_hook(hooks_live):
    """If this fails, every hook test that asks for the fixture is lying."""
    marker = hooks_live / "ran"
    assert marker.exists(), "the fixture did not make a hook run"
    assert marker.read_text().strip() == "ran"


def test_a_plain_commit_runs_the_hook_the_fixture_installed(hooks_live):
    marker = hooks_live / "ran"
    marker.unlink()
    (hooks_live / "b.txt").write_text("y", encoding="utf-8")
    subprocess.run(["git", "-C", str(hooks_live), "add", "b.txt"], check=True,
                   capture_output=True, text=True)
    subprocess.run(["git", "-C", str(hooks_live), "commit", "-q", "-m", "x"],
                   check=True, capture_output=True, text=True)
    assert marker.exists(), "the hook did not fire for a plain commit"


def test_the_probe_says_no_when_the_box_disables_hooks(tmp_path, monkeypatch):
    """The other half: the probe must see the suppression, or the fixture
    would hand a test a repo whose hooks are quietly dead."""
    from conftest import hooks_can_run
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.hookspath'='/dev/null'")
    probe = tmp_path / "p"
    probe.mkdir()
    ok, why = hooks_can_run(probe)
    assert not ok, "the probe passed on a box that suppresses hooks"
    assert "do not run" in why, why
