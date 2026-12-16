"""A sandbox verdict must never stop the unit from starting.

On the box the probe verdict said no_write while printing p:inside=ok, --check
treated that as a hard failure and exited 1, systemd restarted it, NRestarts
climbed 2 3 4, and the daemon never ran at all (main 12-16).

The behaviour that is right is already the one we chose: it boots, says the
shell cannot be sandboxed, and refuses shell commands rather than running them
unconfined. A bot that will not start is strictly worse than a bot whose shell
is refused, because one of them he can still talk to.

So this drives ExecStartPre's --check, not the probe: every sandbox verdict
other than confined must exit 0 with a note that says what is refused.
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


def _drive(monkeypatch, tmp_path, kind, reason):
    monkeypatch.setattr(entry.config_mod, "load", lambda p: _cfg(tmp_path))
    monkeypatch.setattr(shellrun, "bwrap_available", lambda: False)
    monkeypatch.setattr(shellrun, "sandbox_kind", lambda: kind)
    monkeypatch.setattr(shellrun, "sandbox_reason", lambda: reason)
    return entry.check(str(tmp_path / "config.yaml"))


@pytest.mark.parametrize("kind,reason", [
    ("ran", "the sandbox ran and a write inside it did not land"),
    ("missing", "bubblewrap is not installed"),
    ("could_not_run", "the sandbox probe could not run on this box"),
    ("", "the sandbox let a test write outside itself"),
])
def test_any_verdict_but_confined_starts_the_service(
        monkeypatch, tmp_path, kind, reason, capsys):
    rc = _drive(monkeypatch, tmp_path, kind, reason)
    out = capsys.readouterr().out
    assert rc == 0, (rc, out)
    assert "refused" in out.lower(), out
