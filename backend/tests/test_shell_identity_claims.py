"""The sentences in docs/SHELL-IDENTITY.md that describe what he is told.

The doc quotes lines the box speaks when the separation is not there. One of
those quotes was not a line the code produces; it is corrected in the doc to
the line the code actually composes, and both are pinned here.

The sandbox sentence (bwrap hands the command a read-only system and a private
/tmp) is pinned by tests/test_shell_isolation.py, which skips on a box with no
bwrap - that file owns it, not this one.
"""
import json
import os

import pytest

from stick import boxreport, shellrun


def test_a_missing_shell_user_is_named_in_the_identity(monkeypatch):
    """The doc's line, as the code composes it: "the shell user <name> is not
    on this box"."""
    monkeypatch.setenv("SOLUS_SHELL_USER", "solus-shell-not-here")
    ident = shellrun.shell_identity()
    assert ident["user"] == "solus-shell-not-here"
    assert ident["runs_as_shell_user"] is False
    assert ident["why"] == ("the shell user solus-shell-not-here is not on "
                            "this box"), ident["why"]


def test_an_unset_shell_user_says_it_runs_as_the_key_holder(monkeypatch):
    """"Unset is an answer, not a gap": the box says which user it runs as
    rather than implying an isolation that is not there."""
    monkeypatch.delenv("SOLUS_SHELL_USER", raising=False)
    ident = shellrun.shell_identity()
    assert ident["set"] is False
    assert ident["runs_as_shell_user"] is False
    assert "no separate shell user" in ident["why"], ident["why"]


def test_a_missing_workspace_folder_is_said_in_the_box_line(tmp_path,
                                                            monkeypatch):
    """The doc's second quoted line: "no workspace folder: <root> is not
    there, so a command has nowhere to write"."""
    # A FOLDER THAT CANNOT BE MADE, NOT THE HOST'S DEFAULT (12-19). This
    # cleared the variable and relied on /var/lib/solus-work not existing and
    # not being creatable: the report's sandbox check calls ensure_workspace,
    # so on a root run it CREATED the live workspace and the line then said
    # nothing was missing. Its parent is a regular file, so makedirs fails on
    # any box, root or not.
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so no folder can be made under it\n")
    missing = str(blocker / "not-there")
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", missing)
    assert shellrun.workspace_ready() is False
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "telegram_token_env": "X", "allowed_users": [1],
        "data_dir": str(tmp_path / "data"),
        "providers": [{"name": "p1", "base_url": "http://127.0.0.1:1",
                       "api_key_env": "K1", "model": "m1"}],
        "services": {"app_api": True},
        "workspace_root": str(tmp_path / "not-there")}))
    rep = boxreport.collect(str(cfg))
    line = next(sec["line"] for sec in rep["sections"]
                if sec["name"] == "shell")
    root = shellrun.workspace_root()
    assert root == missing, root
    assert f"no workspace folder: {root} is not there" in line, line
    assert "nowhere to write" in line, line
