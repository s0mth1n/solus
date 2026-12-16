"""A box updates itself from chat, behind a card (12-16).

An upgrade is the same install command again, which needs a shell on the box
and a token in the environment. `/update` says what is installed and what the
box would run; `/update now` puts that exact command behind an approval card
and then runs it. Nothing here pulls anything itself: the installer already
fetches, preflights the migration on a copy, records what it replaces and
restarts, and a second implementation of that would be a second way to lose his
data.

These tests cover the module the command calls: what it says on a box that was
not installed by the installer, what it says when there is no token, and that
it refuses to run rather than half-run.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import update


def _checkout(tmp_path, installer=True):
    p = tmp_path / "opt" / "solus"
    (p / "backend").mkdir(parents=True)
    if installer:
        (p / "deploy").mkdir()
        (p / "deploy" / "install.sh").write_text("#!/bin/sh\nexit 0\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=p, check=True)
    (p / "VERSION").write_text("1.0.0\n")
    subprocess.run(["git", "add", "-A"], cwd=p, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one"], cwd=p, check=True)
    return str(p)


def test_a_box_the_installer_never_touched_says_so(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
    st = update.state(str(tmp_path / "nothing-here"))
    assert st["managed"] is False
    assert "no install at" in st["why"]
    assert "cannot update itself" in update.report(st)
    r = update.run(str(tmp_path / "nothing-here"))
    assert r["ok"] is False and r["rc"] == -1


def test_a_checkout_without_the_installer_is_not_updatable(tmp_path,
                                                           monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
    prefix = _checkout(tmp_path, installer=False)
    st = update.state(prefix)
    assert st["managed"] is False
    assert "no deploy/install.sh" in st["why"]


def test_without_a_token_it_says_why_it_cannot_fetch(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
    prefix = _checkout(tmp_path)
    st = update.state(prefix)
    assert st["managed"] is True
    assert st["revision"]                     # a real short rev
    assert st["branch"] == "main"
    assert st["can_run"] is False
    assert "no GitHub token" in st["why"]
    text = update.report(st)
    assert "Installed:" in text and "cannot update this box yet" in text
    r = update.run(prefix)
    assert r["ok"] is False


def test_the_card_quotes_the_command_that_will_actually_run(tmp_path,
                                                            monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    token = tmp_path / "git-token"
    token.write_text("not-a-real-token\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    prefix = _checkout(tmp_path)
    st = update.state(prefix)
    assert st["can_run"] is True
    # the command is the installer's own upgrade, named in full
    assert st["command"] == f"bash {prefix}/deploy/install.sh --upgrade"
    text = update.report(st)
    assert st["command"] in text
    assert "/update now" in text
    assert "not-a-real-token" not in text


def test_it_runs_the_installer_rather_than_pulling_by_itself(tmp_path,
                                                             monkeypatch):
    """The fake installer writes what it was asked to do, so the test can see
    that the upgrade ran the installer's own path and nothing else."""
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    marker = tmp_path / "ran.txt"
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write(f'#!/bin/sh\nprintf "%s\\n" "$*" > {marker}\nexit 0\n')
    token = tmp_path / "git-token"
    token.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    r = update.run(prefix)
    assert r["ok"] is True, r
    assert marker.read_text().strip() == "--upgrade"
    assert "Updated." in update.summary(r, prefix)


def test_a_failed_update_says_nothing_was_replaced(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write("#!/bin/sh\necho 'the preflight failed (above). Nothing was "
                "started.'\nexit 1\n")
    token = tmp_path / "git-token"
    token.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(token))
    r = update.run(prefix)
    assert r["ok"] is False
    text = update.summary(r, prefix)
    assert "did not finish" in text and "preflight failed" in text
