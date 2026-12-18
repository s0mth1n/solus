"""`/update` asks on a card, and nothing runs until he says yes (12-16).

The card quotes the exact command that will run, because an update replaces the
code that is answering him. These tests drive the real command handler with the
approval stubbed, so what is checked is the handler: no card, no update; a
denied card, no update; an approved card, the installer's own upgrade and a
report back.
"""
import os
import sys

import pytest

from tests.test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('solus/agent.py')

def _app(tmp_path, monkeypatch, prefix, token=True, sudo=True):
    """An app whose /update looks at a fake install rather than this checkout."""
    import solus.update as update_mod
    monkeypatch.setenv("SOLUS_PREFIX", prefix)
    if token:
        tok = tmp_path / "git-token"
        tok.write_text("x\n")
        monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(tok))
    else:
        monkeypatch.delenv("SOLUS_GIT_TOKEN_FILE", raising=False)
        monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    # a privilege route, or /update would refuse before it ever asked
    # OUTSIDE THE DATA FOLDER, on purpose (main 12-16). The app hardens every
    # file under its data folder to 0600 at boot - which is right, and which
    # took the exec bit off this fake sudo, so shutil.which stopped finding it
    # and /update refused before it ever offered a card. The fixture puts its
    # binaries where the hardening does not reach instead of re-asserting the
    # mode after the boot, because a re-asserted mode is lost again on the
    # next boot and the test would go red in a way nobody could explain.
    b = tmp_path.with_name(tmp_path.name + "-bin")
    b.mkdir(exist_ok=True)
    sd = b / "sudo"
    sd.write_text("#!/bin/sh\n"
                  + ('if [ "$2" = "-l" ]; then exit 0; fi\nshift 1\nexec "$@"\n'
                     if sudo else "exit 1\n"))
    os.chmod(sd, 0o755)
    monkeypatch.setenv("PATH", f"{b}:{os.environ['PATH']}")
    app, _srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    asked = []

    async def _ask(task_id, command, action_key="", **k):
        asked.append({"task": task_id, "command": command, "key": action_key})
        return app._approve_answer

    app._ask_approval = _ask
    return app, said, asked


def _install(tmp_path, marker):
    prefix = tmp_path / "opt" / "solus"
    (prefix / "deploy").mkdir(parents=True)
    (prefix / "backend").mkdir()
    (prefix / "deploy" / "install.sh").write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> {marker}\nexit 0\n')
    import subprocess
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=prefix, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "one", "--allow-empty"], cwd=prefix,
                   check=True)
    return str(prefix)


def test_update_without_now_only_reports(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    assert run(app._command("/update", {"message_id": 1})) is True
    assert asked == []                       # no card, because nothing runs
    assert "Installed:" in said[0]
    assert not marker.exists()


def test_update_now_asks_first_and_a_denial_runs_nothing(tmp_path,
                                                        monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = False
    assert run(app._command("/update now", {"message_id": 7})) is True
    assert len(asked) == 1
    assert asked[0]["command"].endswith(
        f"bash {prefix}/deploy/install.sh --upgrade")
    assert "-n bash" in asked[0]["command"]   # it will really run as root
    assert "Not updating" in said[-1]
    assert not marker.exists()


def test_an_approved_update_runs_the_installer_and_reports(tmp_path,
                                                           monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    assert run(app._command("/update now", {"message_id": 9})) is True
    assert marker.read_text().strip() == "--upgrade"
    assert any("Updating" in s for s in said)
    # THE INSTALLER IN THIS FIXTURE MOVES NOTHING (12-19): it writes the marker
    # and exits 0. The report may not say the box was updated when the
    # revision it can read did not change - that sentence was the defect.
    assert any("revision did not move" in s for s in said)
    assert not any("Updated." in s for s in said)


def test_without_a_token_it_does_not_ask_at_all(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix, token=False)
    app._approve_answer = True
    assert run(app._command("/update now", {"message_id": 3})) is True
    assert asked == []
    assert "cannot update this box yet" in said[-1]
    assert not marker.exists()


def test_without_root_it_does_not_raise_a_card_that_cannot_work(tmp_path,
                                                                monkeypatch):
    """The service user cannot run the installer. The card must not appear at
    all: a card that offers a command which cannot work is worse than none."""
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix, sudo=False)
    app._approve_answer = True
    assert run(app._command("/update now", {"message_id": 5})) is True
    assert asked == []
    assert "cannot update this box yet" in said[-1]
    assert "needs root" in said[-1]
    assert not marker.exists()
