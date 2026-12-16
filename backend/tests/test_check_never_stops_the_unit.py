"""A sandbox verdict must never stop the unit from starting, and it must be
described by what the probe measured.

On the box the probe verdict said no_write while printing p:inside=ok, --check
treated that as a hard failure and exited 1, systemd restarted it, NRestarts
climbed 2 3 4, and the daemon never ran at all (main 12-16).

Then the first fix inverted the descriptions: sandbox_kind() returns "" for a
box that PASSED, and "" was read as a measured leak, so a healthy box printed
"the agent's shell cannot be sandboxed" at every start while a real leak (kind
"ran") was described as unmeasured.

So these drive sandbox_state() - the value the probe actually reports - and let
sandbox_kind() and sandbox_reason() do their own mapping. A mapping change
cannot invert them again without a failure here.
"""

import types

import pytest

from solus import __main__ as entry
from solus import shellrun


class _Cfg(types.SimpleNamespace):
    """Every setting the preflight reads, and nothing that raises."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return False


def _cfg(tmp_path):
    return _Cfg(
        data_dir=str(tmp_path), telegram_on=True, telegram_token="123:x",
        telegram_token_env="SOLUS_TG_TOKEN", allowed_users=[1],
        telegram_unknown_senders="silent", shell_sandbox_required=True,
        any_usable=lambda: True)


def _drive(monkeypatch, tmp_path, state, reason="", bwrap=True):
    monkeypatch.setattr(entry.config_mod, "load", lambda p: _cfg(tmp_path))
    monkeypatch.setattr(shellrun, "bwrap_available", lambda: bwrap)
    monkeypatch.setattr(shellrun, "_STATE", {}, raising=False)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": state, "reason": reason,
                                 "launcher": "/usr/bin/bwrap"})
    return entry.check(str(tmp_path / "config.yaml"))


def test_a_healthy_box_says_nothing_about_the_sandbox(monkeypatch, tmp_path,
                                                      capsys):
    rc = _drive(monkeypatch, tmp_path, "passed")
    out = capsys.readouterr().out
    assert rc == 0
    # the allowlist line is normal; nothing about the sandbox may follow it
    assert "sandbox" not in out.lower(), out
    assert out.strip().splitlines()[-1] == "ok", out


def test_a_measured_leak_is_named_as_a_leak(monkeypatch, tmp_path, capsys):
    rc = _drive(monkeypatch, tmp_path, "unavailable", "probe_leaked")
    out = capsys.readouterr().out
    assert rc == 0
    assert "did not hold" in out or "cannot be sandboxed" in out, out
    assert "could not be proven" not in out, out


@pytest.mark.parametrize("reason", ["launcher_missing", "probe_could_not_run",
                                    "probe_self_contradiction",
                                    "probe_no_proc_failed"])
def test_an_unmeasured_box_says_it_could_not_be_proven(monkeypatch, tmp_path,
                                                       reason, capsys):
    rc = _drive(monkeypatch, tmp_path, "unavailable", reason)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "could not be proven" in out or "cannot be sandboxed" in out, out


def test_it_asks_whether_or_not_bwrap_is_installed(monkeypatch, tmp_path,
                                                   capsys):
    """The silent start: with bubblewrap on PATH and a leak measured, the old
    code printed "ok" and exited 0 with nothing about the sandbox."""
    rc = _drive(monkeypatch, tmp_path, "unavailable", "probe_leaked",
                bwrap=True)
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() != "ok", out


def test_a_crashed_check_is_not_a_pass(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(entry.config_mod, "load", lambda p: _cfg(tmp_path))
    monkeypatch.setattr(shellrun, "bwrap_available", lambda: True)

    def _boom():
        raise RuntimeError("the probe went sideways")

    monkeypatch.setattr(shellrun, "sandbox_state", _boom)
    rc = entry.check(str(tmp_path / "config.yaml"))
    out = capsys.readouterr().out
    assert rc == 0
    assert "could not be completed" in out and "RuntimeError" in out, out
    assert out.strip() != "ok", out
