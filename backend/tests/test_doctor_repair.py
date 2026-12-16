"""The doctor acts, and it tells the truth about what it cannot do (12-16).

Each failure is planted for real - a config that does not parse, a store
that will not open, an audit row with no actor, a missing key, a temp file
a crash left behind - and the report must name it, say what it means for
him and the one fix, while repairing only what is provably safe.
"""
import json
import os
import time

from tests.test_fixes import make_app, run
from solus import doctor


def _ids(report, level=None):
    return {c["id"] for c in report["checks"] if level in (None, c["level"])}


def _check(report, cid):
    return [c for c in report["checks"] if c["id"] == cid][0]


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    return app, srv


# ---- the checks that actually break -------------------------------------

def test_a_config_that_does_not_parse_is_a_fail_not_a_pass(tmp_path):
    app, srv = _app(tmp_path)
    cfg = tmp_path / "config.yaml"
    cfg.write_text("providers:\n  - name: [unclosed\n")
    app.cfg._loaded_from = str(cfg)
    c = _check(doctor.doctor(app), "config_parse")
    srv.stop()
    assert c["level"] == "fail" and "does not parse" in c["message"]
    assert "not touched" in c["fix"]


def test_a_store_that_will_not_open_is_a_fail(tmp_path):
    app, srv = _app(tmp_path)
    db = os.path.join(app.cfg.data_dir, "solus.db")
    app.store.close()
    with open(db, "wb") as f:
        f.write(b"this is not a database" * 100)
    c = _check(doctor.doctor(app), "store")
    srv.stop()
    assert c["level"] == "fail"
    assert "backup" in c["fix"].lower() or "restore" in c["fix"].lower()


def test_an_audit_row_with_no_actor_is_a_fail(tmp_path):
    app, srv = _app(tmp_path)
    app.store.db.execute("INSERT INTO audit(ts, actor, action, detail, ok)"
                         " VALUES (?,?,?,?,1)", (time.time(), "", "shell",
                                                 "x"))
    app.store.db.commit()
    c = _check(doctor.doctor(app), "audit")
    srv.stop()
    assert c["level"] == "fail" and "missing" in c["message"]


def test_a_missing_provider_key_is_named_with_the_env_var(tmp_path,
                                                          monkeypatch):
    app, srv = _app(tmp_path)
    monkeypatch.delenv("K1", raising=False)
    rep = doctor.doctor(app)
    srv.stop()
    assert "providers" in _ids(rep, "fail")
    key = [c for c in rep["checks"] if c["id"].startswith("key:")][0]
    assert "K1" in key["message"] and "Set K1" in key["fix"]


def test_the_decoders_and_the_sandbox_are_checked_not_assumed(tmp_path):
    app, srv = _app(tmp_path)
    rep = doctor.doctor(app)
    srv.stop()
    dec = _check(rep, "decoders")
    sand = _check(rep, "sandbox")
    assert dec["level"] in ("ok", "warn", "skip") and dec["message"]
    assert sand["level"] in ("ok", "warn", "skip")
    if sand["level"] == "warn":
        assert "bubblewrap" in sand["fix"].lower()


def test_a_check_that_cannot_run_says_so_instead_of_passing(tmp_path):
    app, srv = _app(tmp_path)
    app.cfg._loaded_from = ""              # nothing to read
    rep = doctor.doctor(app)
    srv.stop()
    assert _check(rep, "config_parse")["level"] == "skip"
    assert "no hash chain" in _check(rep, "audit_chain")["message"]
    assert _check(rep, "audit_chain")["level"] == "skip"
    assert rep["summary"]["skip"] >= 2


def test_a_fresh_box_reports_skip_not_fail_for_a_store_it_has_not_made(tmp_path):
    from solus import doctor as d
    app, srv = _app(tmp_path)
    app.store.close()
    os.remove(os.path.join(app.cfg.data_dir, "solus.db"))
    rep = d.doctor(app)
    srv.stop()
    assert _check(rep, "store")["level"] == "skip"
    assert _check(rep, "audit")["level"] == "skip"


# ---- repairs: only the provably safe ones -------------------------------

def test_a_stale_temp_file_is_removed_and_a_fresh_one_is_not(tmp_path):
    app, srv = _app(tmp_path)
    data = app.cfg.data_dir
    old = os.path.join(data, "config.yaml.setting-tmp")
    new = os.path.join(data, "search.tmp")
    for p in (old, new):
        open(p, "w").write("x")
    os.utime(old, (time.time() - 3 * 86400,) * 2)
    done = {d["id"]: d for d in doctor.repair(app)}
    srv.stop()
    assert not os.path.exists(old)
    assert os.path.exists(new)                    # today's: not ours to guess
    assert any(k.startswith("tmp:") for k in done)


def test_repair_never_touches_the_config_the_store_or_his_files(tmp_path):
    app, srv = _app(tmp_path)
    cfg = tmp_path / "config.yaml"
    cfg.write_text("approval_mode: smartt\nservices:\n  app_port: 99999\n")
    app.cfg._loaded_from = str(cfg)
    before_cfg = cfg.read_text()
    keep = os.path.join(app.cfg.data_dir, "notes.txt")
    open(keep, "w").write("his file")
    n_before = app.store.db.execute("SELECT COUNT(*) FROM kv").fetchone()[0]
    doctor.repair(app)
    srv.stop()
    assert cfg.read_text() == before_cfg
    assert os.path.exists(keep) and open(keep).read() == "his file"
    assert app.store.db.execute("SELECT COUNT(*) FROM kv").fetchone()[0] \
        == n_before


def test_the_report_is_fast_enough_for_a_boot(tmp_path):
    app, srv = _app(tmp_path)
    app.cfg.app_api = True            # a healthy box has a front door
    t0 = time.time()
    rep = doctor.doctor(app)
    took = time.time() - t0
    srv.stop()
    assert rep["ok"] is True
    assert took < 1.0                            # a boot check, not a scan


# ---- the boot hook ------------------------------------------------------

def test_the_boot_doctor_runs_off_the_critical_path_and_traces(tmp_path):
    app, srv = _app(tmp_path)
    app.cfg.app_api = True            # healthy: nothing to report
    app.trace = lambda *a, **k: None
    app._say = _say_recorder(app)
    run(app._doctor_boot())
    srv.stop()
    assert app.said == []             # a healthy box says nothing
    assert app.store.kv_get("doctor_fails") in (None, "", "None")


def _say_recorder(app):
    app.said = []

    async def say(text, **kw):
        app.said.append(text)
        return True
    return say


def test_a_boot_failure_is_told_once_not_every_boot(tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    app.trace = lambda *a, **k: None
    app._say = _say_recorder(app)
    monkeypatch.delenv("K1", raising=False)      # no provider key: a fail
    run(app._doctor_boot())
    first = list(app.said)
    run(app._doctor_boot())                      # same failure, second boot
    srv.stop()
    assert first and "self-check failed" in first[0].lower()
    assert len(app.said) == len(first)           # not repeated


def test_the_summary_counts_skips_separately_from_ok(tmp_path):
    app, srv = _app(tmp_path)
    rep = doctor.doctor(app)
    srv.stop()
    s = rep["summary"]
    assert set(s) == {"fail", "warn", "ok", "skip"}
    assert s["skip"] >= 1 and s["ok"] >= 1
    assert len(rep["checks"]) == sum(s.values())
