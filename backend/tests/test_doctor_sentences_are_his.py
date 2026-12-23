"""Every sentence the doctor says names no exception class.

doctor.py is the /status body, so its strings are read twice: by him, and by
acceptance judging whether the box is healthy. Nineteen sites interpolated
type(e).__name__ into those strings - "the launcher could not be run
(TimeoutExpired)", "the schema version could not be read (OperationalError)" -
which says nothing a person can act on and, to a reader checking health, names
a Python class where a cause should be (main 12-16).

Each now uses a local _words(e): the exception's own sentence, or "it did not
say why" when it carries none. The static test holds the whole file, because a
driven test per site would be nineteen fixtures and would miss the twentieth.
The driven tests below hold the sentences on the paths that matter, so "no
class name" is not satisfied by an empty string.
"""

import pathlib
import subprocess

import pytest

from stick import doctor


def test_no_sentence_in_the_doctor_interpolates_a_type_name():
    import re
    src = pathlib.Path(doctor.__file__).read_text(encoding="utf-8")
    hits = re.findall(r"type\([a-z_]+\)\.__name__", src)
    assert not hits, f"{len(hits)} type names still in doctor.py: {hits}"


def _boom(*a, **k):
    raise subprocess.TimeoutExpired(cmd="launcher", timeout=10)


def test_a_launcher_that_will_not_run_says_why_not_what(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _boom)
    ok, why = doctor._unshare_ok("launcher")
    assert ok is False
    assert "the launcher could not be run" in why, why
    assert "TimeoutExpired" not in why, why


def test_an_env_file_that_cannot_be_checked_says_why_not_what(monkeypatch,
                                                              tmp_path):
    """The file has to exist first: a path that is not there is the "absent"
    branch, which is a different answer and a correct one."""
    env = tmp_path / "stick.env"
    env.write_text("A=1\n", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", _boom)
    state, why = doctor._env_unreadable_inside("launcher", "/tmp", str(env))
    assert state == "unknown", (state, why)
    assert "the env file could not be checked" in why, why
    assert "TimeoutExpired" not in why, why


def test_a_journal_that_will_not_read_says_why_not_what(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _boom)
    hits, why = doctor._journal_hits(["secret"], timeout=1)
    assert hits is None
    assert "the journal could not be read" in why, why
    assert "TimeoutExpired" not in why, why


def test_a_sandbox_report_that_raises_says_why_not_what(monkeypatch):
    def _raise(*a, **k):
        raise RuntimeError("bubblewrap is not installed")
    monkeypatch.setattr(doctor, "confinement_report", _raise)
    state = doctor._sandbox_state(cfg=None)
    assert state["checked"] is False, state
    reason = state["reason"]
    assert "bubblewrap is not installed" in reason, reason
    assert "RuntimeError" not in reason, reason
