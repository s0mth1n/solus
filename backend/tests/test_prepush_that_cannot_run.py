"""A prepush check that could not run does not read as clean (issue #185).

_git answered "" both when git ran and printed nothing and when git could not
run at all, so a review that never executed was indistinguishable from one that
ran and found nothing. It raises GitUnavailable now, review() answers with a
blocking finding saying the push was not reviewed, and render() says so in its
first line instead of "nothing to push".
"""

import io
import subprocess

import pytest

from solus import prepush


#: One ref line as git hands it to a pre-push hook: a commit being pushed.
PUSH = "refs/heads/main %s refs/heads/main %s\n" % ("a" * 40, "b" * 40)


def _no_git(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory: 'git'")
    monkeypatch.setattr(subprocess, "run", boom)


def test_a_git_that_cannot_run_raises_rather_than_answering_empty(tmp_path,
                                                                 monkeypatch):
    _no_git(monkeypatch)
    with pytest.raises(prepush.GitUnavailable):
        prepush._git(str(tmp_path), ["status"])


def test_a_push_that_could_not_be_reviewed_is_not_a_pass(tmp_path,
                                                         monkeypatch):
    _no_git(monkeypatch)
    got = prepush.review(str(tmp_path), PUSH)
    assert got["blocking"], got
    assert got["blocking"][0]["class"] == "the push was not reviewed"
    assert got["git_error"]


def test_the_hook_blocks_when_the_review_could_not_run(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    monkeypatch.setattr(prepush, "_git_root", lambda: str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(PUSH))
    monkeypatch.delenv(prepush.BYPASS_ENV, raising=False)
    assert prepush.main([]) == 1


def test_the_line_says_not_run_and_never_nothing_to_push(tmp_path,
                                                         monkeypatch):
    _no_git(monkeypatch)
    text = prepush.render(prepush.review(str(tmp_path), PUSH))
    assert "NOT RUN" in text
    assert "nothing to push" not in text.lower()


def test_a_real_push_with_no_commits_still_says_nothing_to_push(tmp_path):
    """The other direction: an honest empty review keeps its own sentence."""
    import os
    root = str(tmp_path)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "init", "-q", root], check=True)
    got = prepush.review(root, "")
    assert not got.get("git_error")
    assert "nothing to push" in prepush.render(got).lower()
