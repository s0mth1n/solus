"""The update line names a change it saw, not one it assumed (12-19).

`summary()` read the revision after the installer ran and said "Updated. Now on
<that revision>" - true only if the revision moved. An installer that exits 0
with the checkout where it was (nothing new to fetch, an upgrade that stopped
after its preflight, a prefix this process cannot see) got the same sentence as
a real update, and when the revision could not be read at all the line said
"the new revision", which claims a version nobody saw.

The exit code and HEAD are two different facts: `run()` records both sides of
the second one, and the sentence is built from the comparison.
"""
import os

from solus import update

from test_update import _checkout, _fake_sudo


def _token(tmp_path, monkeypatch):
    tok = tmp_path / "git-token"
    tok.write_text("x\n")
    monkeypatch.setenv("SOLUS_GIT_TOKEN_FILE", str(tok))
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    return tok


def _installer(prefix, body="exit 0"):
    with open(os.path.join(prefix, "deploy", "install.sh"), "w") as f:
        f.write(f"#!/bin/sh\n{body}\n")


def test_an_installer_that_exits_clean_without_moving_the_revision_is_not_updated(
        tmp_path, monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    _token(tmp_path, monkeypatch)
    _installer(prefix)                      # exits 0, changes nothing
    r = update.run(prefix)
    assert r["ok"] is True
    assert r["before"] and r["before"] == r["after"]
    line = update.summary(r, prefix)
    assert "Updated." not in line
    assert "did not move" in line and r["after"] in line


def test_a_moved_revision_is_named_with_the_one_it_replaced(tmp_path,
                                                            monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    _token(tmp_path, monkeypatch)
    _installer(prefix,
               f"git -C {prefix} -c user.email=a@b -c user.name=a commit "
               "--allow-empty -qm two")
    r = update.run(prefix)
    assert r["ok"] is True
    assert r["after"] and r["after"] != r["before"]
    line = update.summary(r, prefix)
    assert line.startswith("Updated.")
    assert r["after"] in line and r["before"] in line


def test_a_revision_it_could_not_read_is_never_called_the_new_one(tmp_path,
                                                                 monkeypatch):
    monkeypatch.delenv("SOLUS_GIT_TOKEN", raising=False)
    prefix = _checkout(tmp_path)
    _fake_sudo(tmp_path, monkeypatch)
    _token(tmp_path, monkeypatch)
    _installer(prefix)
    monkeypatch.setattr(update, "_revision", lambda prefix="": "")
    r = update.run(prefix)
    assert r["ok"] is True
    line = update.summary(r, prefix)
    assert "the new revision" not in line
    assert "Updated." not in line
    assert "cannot read the revision" in line
