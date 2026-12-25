"""Doctor has to say which code is on the box.

Three deploys tonight landed a different commit from the one that was named,
and nothing on the box ever said so - it was found by reading install logs and
comparing shas by hand. A doctor line that prints the deployed commit, whether
the tree is dirty and whether that commit is behind the branch tip would have
caught all three in one read (main 12-16).

And the rule that makes it worth having: a doctor that cannot tell you which
code is running must say it cannot tell you, never print nothing and look
healthy.
"""

import subprocess

from stick import doctor


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, check=True).stdout


def _repo(tmp_path):
    repo = tmp_path / "stick"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a").write_text("one\n")
    _git(repo, "add", "a")
    _git(repo, "commit", "-q", "-m", "one")
    return repo


def test_a_box_on_the_tip_says_so(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    rep = doctor.code_state(str(repo), "main")
    assert rep["level"] == "ok", rep
    assert "on the tip" in rep["line"]
    assert rep["sha"] and rep["sha"] in rep["line"]


def test_a_box_behind_the_tip_says_how_far(tmp_path):
    repo = _repo(tmp_path)
    (repo / "a").write_text("two\n")
    _git(repo, "commit", "-q", "-am", "two")
    # the deployed commit is the first one, the tip is the second
    first = _git(repo, "rev-parse", "HEAD~1").strip()
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "reset", "-q", "--hard", first)
    rep = doctor.code_state(str(repo), "main")
    assert rep["level"] == "warn", rep
    assert "behind the tip by 1 commit" in rep["line"], rep["line"]


def test_local_changes_are_named(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "a").write_text("edited\n")
    rep = doctor.code_state(str(repo), "main")
    assert "local change" in rep["line"], rep["line"]


def test_a_tree_it_cannot_read_never_reads_as_fine(tmp_path):
    not_a_repo = tmp_path / "nothing"
    not_a_repo.mkdir()
    rep = doctor.code_state(str(not_a_repo), "main")
    assert rep["level"] != "ok", rep
    assert "cannot" in rep["line"].lower() or "could not" in rep["line"].lower(), \
        rep["line"]


def test_an_unreadable_tip_never_reads_as_on_the_tip(tmp_path):
    repo = _repo(tmp_path)
    # no origin/main ref at all: the tip cannot be read
    rep = doctor.code_state(str(repo), "main")
    assert "on the tip" not in rep["line"], rep["line"]
    assert rep["level"] != "ok", rep
