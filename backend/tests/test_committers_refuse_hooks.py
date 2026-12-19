"""Every module that commits refuses the repository's own hooks.

#184: the codebase decided a repo's hooks must not run while an agent
commits, and applied that to one of the three modules that commit. A hook is
code from the repository, executed with the agent's privileges, which is what
the sandbox work exists to keep out.

THIS BOX DISABLES HOOKS FOR EVERY GIT CALL (12-19): the environment carries
`GIT_CONFIG_PARAMETERS='core.hookspath=/dev/null'`, so a hook test here passes
whether or not the code guards anything. Each test therefore removes that
variable, proves with a plain commit that the hook is live, and only then
commits through the module. If the control commit does not fire the hook, the
test skips with the reason instead of passing on nothing.
"""
import os
import subprocess
import sys

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

from solus import fixbatch, gitrun, vault, worktree  # noqa: E402


@pytest.fixture(autouse=True)
def hooks_allowed(monkeypatch):
    """Undo the box's blanket hook suppression for the duration of a test."""
    for name in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)


def _hook(repo, marker):
    path = os.path.join(str(repo), ".git", "hooks", "pre-commit")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\necho ran > %s\n" % marker)
    os.chmod(path, 0o755)


def _repo(tmp_path, name="r"):
    root = tmp_path / name
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"],
                   check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"],
                   check=True)
    (root / "a.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "a.txt"], check=True)
    return root


def _head(root):
    return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()


def _hooks_are_live(root, marker):
    """A plain commit in this repo: the hook must fire, or the test below
    would pass on a box where hooks never run."""
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "control"],
                   capture_output=True, text=True)
    return marker.exists()


def test_the_hardened_argv_carries_the_hook_guard():
    argv = gitrun.argv(["commit", "-m", "x"])
    assert argv[:3] == ["git", "-c", "core.hooksPath=/dev/null"], argv
    assert gitrun.NO_PROMPT["GIT_TERMINAL_PROMPT"] == "0"
    assert gitrun.env()["GIT_CONFIG_NOSYSTEM"] == "1"


def test_worktree_commits_without_running_a_repo_hook(tmp_path):
    root = _repo(tmp_path)
    marker = tmp_path / "hook-ran"
    _hook(root, marker)
    if not _hooks_are_live(root, marker):
        pytest.skip("hooks do not run on this box, so the guard proves nothing")
    marker.unlink()
    (root / "b.txt").write_text("y", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "b.txt"], check=True)
    worktree._git(["commit", "-q", "-m", "from worktree"], cwd=str(root))
    assert not marker.exists(), "the repo's hook ran for a worktree commit"
    assert _head(root), "nothing was committed, so the test proves nothing"


def test_fixbatch_commits_without_running_a_repo_hook(tmp_path):
    root = _repo(tmp_path)
    marker = tmp_path / "hook-ran"
    _hook(root, marker)
    if not _hooks_are_live(root, marker):
        pytest.skip("hooks do not run on this box, so the guard proves nothing")
    marker.unlink()
    (root / "b.txt").write_text("y", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "b.txt"], check=True)
    fixbatch._git(str(root), ["commit", "-q", "-m", "from fixbatch"])
    assert not marker.exists(), "the repo's hook ran for a fixbatch commit"
    assert _head(root), "nothing was committed, so the test proves nothing"


def test_the_vault_commits_without_running_a_repo_hook(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert vault.git_init(str(data)), "the vault repo was not made"
    repo = os.path.join(str(data), "vault")
    with open(os.path.join(repo, "note.md"), "w", encoding="utf-8") as fh:
        fh.write("a fact\n")
    marker = tmp_path / "hook-ran"
    _hook(repo, marker)
    if not _hooks_are_live(repo, marker):
        pytest.skip("hooks do not run on this box, so the guard proves nothing")
    marker.unlink()
    with open(os.path.join(repo, "note2.md"), "w", encoding="utf-8") as fh:
        fh.write("another fact\n")
    assert vault.git_commit(str(data), "from the vault")
    assert not marker.exists(), "the repo's hook ran for a vault commit"
    assert _head(repo), "nothing was committed, so the test proves nothing"
