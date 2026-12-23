"""A mode that could not be read is not a private file (12-19).

`doctor._mode_ok` returned True on any OSError, on the reasoning that a missing
file is not a permissions problem. OSError also covers a stat that failed for
another reason - a parent directory the app cannot search, a loop, a file
deleted between the caller's exists() and this call - and a secrets file whose
mode was never read was reported as fine.

Missing is the caller's own case (it tests os.path.exists first); everything
else is None now, and the doctor says it could not read the mode instead of
adding an "ok" line about a check that did not happen.
"""
import os

from stick import doctor
from test_core import make_app


def _stat_that_refuses(target):
    real = os.stat

    def fake(path, *a, **kw):
        if str(path) == str(target):
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **kw)
    return fake


def test_mode_ok_says_it_does_not_know(tmp_path, monkeypatch):
    p = tmp_path / "secrets.json"
    p.write_text("x")
    monkeypatch.setattr(os, "stat", _stat_that_refuses(p))
    assert doctor._mode_ok(str(p)) is None
    # a file that is simply not there is still not a permissions problem
    assert doctor._mode_ok(str(tmp_path / "absent.json")) is True


def test_the_doctor_does_not_call_a_secret_private_when_it_could_not_look(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    tok = os.path.join(app.cfg.data_dir, "app_token")
    with open(tok, "w") as f:
        f.write("x")
    os.chmod(tok, 0o600)
    monkeypatch.setattr(os, "stat", _stat_that_refuses(tok))
    d = doctor.doctor(app)
    srv.stop()
    got = [c for c in d["checks"] if c["id"] == "perm:app_token"]
    assert got, [c["id"] for c in d["checks"]]
    assert got[0]["level"] == "warn"
    assert "could not read" in got[0]["message"]
    # and nothing claims the file is private
    assert not [c for c in d["checks"]
                if c["id"] == "perm:app_token" and c["level"] == "ok"]
