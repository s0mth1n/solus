"""The installed pre-push hook is made to fire (issue #214).

`test_pre_push_review.py` installs the hook and then reads the file back. That
proves the installer writes what it should and says nothing about whether a
push would ever meet it - and this box carries
`GIT_CONFIG_PARAMETERS='core.hookspath=/dev/null'`, so a hook that could not
run at all reads exactly the same as one that does.

These tests push into a bare remote with `hooks_live`, which removes that
suppression and proves a hook fires, and then assert what the hook DID: a push
whose commit trips the review is blocked and the commit never lands, and the
named bypass lets it through and leaves its line. The file-read assertions in
the other file stay, as the readability check.
"""
import os
import subprocess

from solus import prepush as pp

CLEAN = "def work(fn):\n    return fn()\n"
SWALLOW = ("def work(fn):\n    try:\n        return fn()\n"
           "    except Exception:\n        pass\n")


def _git(root, *args, check=True):
    return subprocess.run(["git"] + list(args), cwd=str(root),
                          capture_output=True, text=True, check=check)


def _pair(tmp_path):
    """A bare remote, and a repo whose one clean commit is already pushed."""
    remote = tmp_path / "remote.git"
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "a.py").write_text(CLEAN, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "clean")
    _git(root, "remote", "add", "origin", str(remote))
    _git(root, "push", "-q", "-u", "origin", "HEAD:main")
    return root, remote


def _swallow_commit(root):
    (root / "b.py").write_text(SWALLOW, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "swallow")


def test_the_installed_hook_blocks_a_push_that_trips_the_review(
        hooks_live, tmp_path):
    """The hook's behaviour, not its bytes: the push is refused and the
    commit is not on the remote afterwards."""
    root, remote = _pair(tmp_path)
    pp.install(str(root))
    _swallow_commit(root)

    res = _git(root, "push", "origin", "HEAD:main", check=False)
    assert res.returncode != 0, (res.stdout, res.stderr)
    said = res.stdout + res.stderr
    assert "swallowed exception" in said, said
    assert "swallow" not in _git(remote, "log", "--oneline", "main").stdout


def test_the_bypass_lets_the_push_through_and_leaves_a_line(
        hooks_live, tmp_path, monkeypatch):
    """The way past it is named, recorded, and really is a way past it."""
    root, remote = _pair(tmp_path)
    pp.install(str(root))
    _swallow_commit(root)

    monkeypatch.setenv(pp.BYPASS_ENV, "1")
    res = _git(root, "push", "origin", "HEAD:main", check=False)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert "swallow" in _git(remote, "log", "--oneline", "main").stdout

    # hooks_dir answers with git's own --git-dir, which is relative to the
    # repository when it is asked from there: join it back onto the repo
    log = os.path.join(str(root), pp.hooks_dir(str(root)), pp.LOG)
    assert os.path.exists(log), "the bypass left no record"
    with open(log, encoding="utf-8") as fh:
        assert "bypassed the pre-push review" in fh.read()
