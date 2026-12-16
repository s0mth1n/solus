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


# one case per reason sandbox_kind can carry, with the sentence it must
# produce. No "or": an assertion that accepts either sentence is how the wrong
# one passed four cuts in a row.
LEAK = "the agent's shell cannot be sandboxed because the probe ran and the " \
       "confinement did not hold"
WORKSPACE = "the sandbox could not be shown to work here"
UNPROVEN = "note: the sandbox could not be proven here"

EXPECTED = [
    ("launcher_missing", UNPROVEN),
    ("path_unavailable", UNPROVEN),
    ("not_executable", UNPROVEN),
    ("platform_unsupported", UNPROVEN),
    ("probe_could_not_run", UNPROVEN),
    ("probe_self_contradiction", UNPROVEN),
    ("probe_no_proc_failed", UNPROVEN),
    ("probe_leaked", LEAK),
    ("probe_no_write", WORKSPACE),
    ("probe_workspace_unwritable", WORKSPACE),
]


@pytest.mark.parametrize("reason,want", EXPECTED)
def test_each_reason_gets_its_own_sentence(monkeypatch, tmp_path, reason,
                                           want, capsys):
    rc = _drive(monkeypatch, tmp_path, "unavailable", reason)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert want in out, (reason, want, out)
    # and not one of the other sentences
    for other in (LEAK, WORKSPACE, UNPROVEN):
        if other != want:
            assert other not in out, (reason, other, out)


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
