"""`solus doctor --fix` (solus/ops): the checks stay read-only, and the
flag repairs only the problems whose fix cannot lose data - a missing
folder, a mode loosened on the data folder or a secrets file, a stale pid
left by a dead process, and a config value the loader replaced with its
default.

Both directions: what --fix changes, and what it must refuse to touch
(a config that does not parse, a warn with no safe repair).
"""
import json
import os

from solus import doctor

BASE = """# my config, comments matter
paths:
  data: {data}   # where the memory lives
providers:
  - name: p1
    base_url: https://example.invalid/v1
    api_key_env: K1
    model: m1
approval_mode: smartt   # typo
timezone: Asia/Calcutta
services:
  app_api: true
  app_port: {port}
gateway:
  enabled: false
  port: 8788
heartbeat_minutes: 60
"""


def _write(tmp_path, port=99999):
    data = tmp_path / "data"
    cfg = tmp_path / "config.yaml"
    cfg.write_text(BASE.format(data=data, port=port))
    return cfg, data


def _ids(report, level=None):
    return {c["id"] for c in report["checks"] if level in (None, c["level"])}


def test_doctor_reports_and_repairs_the_safe_ones(tmp_path, monkeypatch,
                                                 capsys):
    monkeypatch.setenv("K1", "test")
    cfg, data = _write(tmp_path)
    assert doctor.main(str(cfg)) == 1                 # data dir missing
    out = capsys.readouterr().out
    assert "data_dir" in out and "config:approval_mode" in out
    assert not data.exists()                          # report changed nothing

    assert doctor.main(str(cfg), fix=True) == 0
    out = capsys.readouterr().out
    assert "created" in out and "data_dir" in out
    assert data.is_dir() and (data / "out").is_dir() and (data / "backups").is_dir()
    assert (data.stat().st_mode & 0o777) == 0o700
    text = cfg.read_text()
    assert "approval_mode: smart   # typo" in text     # the comment survives
    assert "app_port: 8787" in text
    assert "# my config, comments matter" in text
    assert "timezone: Asia/Calcutta" in text           # untouched keys stay
    # and the report is clean afterwards
    assert doctor.main(str(cfg)) == 0


def test_permissions_and_a_stale_lock_are_repaired(tmp_path, monkeypatch):
    monkeypatch.setenv("K1", "test")
    cfg, data = _write(tmp_path, port=8787)
    data.mkdir()
    os.chmod(data, 0o755)
    for name in ("app_token", "secrets.key"):
        p = data / name
        p.write_text("x")
        os.chmod(p, 0o644)
    (data / "solus.lock").write_text("")            # free: nobody holds it
    (data / "solus.pid").write_text("999999")       # a pid that is gone
    from solus import config as config_mod
    app = doctor._Probe(config_mod.load(str(cfg)))
    rep = doctor.doctor(app, str(cfg))
    assert "perm:app_token" in _ids(rep, "fail")
    assert "perm:data_dir" in _ids(rep, "warn")
    assert "lock" in _ids(rep, "warn")
    done = {d["id"]: d for d in doctor.repair(app, str(cfg))}
    assert (data.stat().st_mode & 0o777) == 0o700
    for name in ("app_token", "secrets.key"):
        assert ((data / name).stat().st_mode & 0o777) == 0o600
        assert done[f"perm:{name}"]["ok"]
    assert not (data / "solus.pid").exists()
    assert "999999" in done["lock"]["action"]
    # re-checking finds nothing left to warn or fail about
    rep = doctor.doctor(app, str(cfg))
    left = _ids(rep, "fail") | _ids(rep, "warn")
    assert not ({"perm:app_token", "perm:secrets.key", "perm:data_dir",
                 "lock"} & left)
    assert "lock" in _ids(rep, "ok")          # free and clean, not stale


def test_a_live_pid_is_never_called_a_stale_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("K1", "test")
    cfg, data = _write(tmp_path, port=8787)
    data.mkdir()
    (data / "solus.lock").write_text("")
    (data / "solus.pid").write_text(str(os.getpid()))   # this test process
    from solus import config as config_mod
    app = doctor._Probe(config_mod.load(str(cfg)))
    rep = doctor.doctor(app, str(cfg))
    assert "lock" in _ids(rep, "ok")
    doctor.repair(app, str(cfg))
    assert (data / "solus.pid").exists()


def test_a_config_that_does_not_parse_is_not_repaired(tmp_path, monkeypatch,
                                                     capsys):
    monkeypatch.setenv("K1", "test")
    cfg = tmp_path / "config.yaml"
    body = BASE.format(data=tmp_path / "data", port=8787) \
        + "heartbeat_minutes: -5\n"          # the loader refuses this
    cfg.write_text(body)
    assert doctor.main(str(cfg), fix=True) == 1
    out = capsys.readouterr().out
    assert "not repaired" in out and "heartbeat_minutes" in out
    assert cfg.read_text() == body           # byte for byte


def test_report_only_checks_are_left_alone(tmp_path, monkeypatch):
    """A warn with no safe repair stays a warn: no backup yet, no db
    surgery, nothing 'fixed' behind the owner's back."""
    monkeypatch.setenv("K1", "test")
    cfg, data = _write(tmp_path, port=8787)
    data.mkdir()
    from solus import config as config_mod
    app = doctor._Probe(config_mod.load(str(cfg)))
    done = doctor.repair(app, str(cfg))
    assert not [d for d in done if d["id"].startswith("backup")]
    assert "backup" in _ids(doctor.doctor(app, str(cfg)), "warn")


def test_set_scalar_edits_one_line_and_refuses_a_missing_key():
    text = ("a: 1\napproval_mode: junk  # keep me\nservices:\n"
            "  app_api: true\n  app_port: 1\n")
    out = doctor._set_scalar(text, None, "approval_mode", "smart")
    assert "approval_mode: smart  # keep me" in out
    assert "a: 1" in out and "app_port: 1" in out
    out2 = doctor._set_scalar(text, "services", "app_port", 8787)
    assert "  app_port: 8787" in out2 and "approval_mode: junk" in out2
    assert doctor._set_scalar(text, "services", "nope", 1) is None
    assert doctor._set_scalar(text, "nosuch", "app_port", 1) is None
    # a top-level key is never found by a section scan, and the other way
    assert doctor._set_scalar("services:\n  app_port: 1\n", None,
                              "app_port", 2) is None


def test_set_scalar_handles_the_apps_json_config():
    text = json.dumps({"paths": {"data": "/tmp/x"}, "approval_mode": "lax",
                       "services": {"app_api": True, "app_port": 0}})
    out = doctor._set_scalar(text, "services", "app_port", 8787)
    assert json.loads(out)["services"]["app_port"] == 8787
    assert json.loads(out)["approval_mode"] == "lax"      # only one key
    assert doctor._set_scalar(text, "services", "nope", 1) is None


def test_json_output_carries_the_report_and_the_repairs(tmp_path, monkeypatch,
                                                        capsys):
    monkeypatch.setenv("K1", "test")
    cfg, _ = _write(tmp_path)
    assert doctor.main(str(cfg), fix=True, as_json=True) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True and "checks" in doc and "summary" in doc
    ids = {r["id"] for r in doc["repaired"]}
    assert {"data_dir", "config:approval_mode", "config:services.app_port"} <= ids


def test_a_bad_timezone_is_reported_but_not_guessed(tmp_path, monkeypatch,
                                                    capsys):
    """No default is obvious for a wrong zone (the right one depends on
    where the box is), so it stays report-only."""
    monkeypatch.setenv("K1", "test")
    cfg, _ = _write(tmp_path, port=8787)
    cfg.write_text(cfg.read_text().replace("Asia/Calcutta", "IST-ish"))
    assert doctor.main(str(cfg), fix=True) == 0
    out = capsys.readouterr().out
    assert "config:timezone" in out
    assert "timezone: IST-ish" in cfg.read_text()     # left as the owner set it
