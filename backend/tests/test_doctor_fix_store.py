"""doctor --fix repairs the store's own safe problems, and says so first.

Row 99: doctor names what is wrong; --fix repairs only what it can prove and
never touches what it cannot. Two things are added here - a schema version
behind this build, and the dry run that must change nothing - each planted for
real in a temp data dir, and each red without the repair.
"""
import os

from tests.test_fixes import make_app
from stick import doctor, migrations


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    return app, srv


def _repairs(app, **kw):
    return {r["id"]: r for r in doctor.repair(app, **kw)}


def test_a_schema_version_behind_this_build_is_reapplied(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert migrations.version(app.store.db) == migrations.CURRENT
        migrations._set_version(app.store.db, migrations.CURRENT - 1)
        app.store.db.commit()
        got = _repairs(app)
        assert got.get("schema", {}).get("ok"), got
        assert migrations.version(app.store.db) == migrations.CURRENT
        assert "migration" in got["schema"]["action"]
    finally:
        srv.stop()


def test_a_dry_run_lists_what_it_would_change_and_changes_nothing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        migrations._set_version(app.store.db, migrations.CURRENT - 1)
        app.store.db.commit()
        os.chmod(app.cfg.data_dir, 0o755)
        got = doctor.repair(app, dry_run=True)
        assert any("would" in (r.get("action") or "") for r in got), got
        # nothing moved: not the version, not the mode
        assert migrations.version(app.store.db) == migrations.CURRENT - 1
        assert (os.stat(app.cfg.data_dir).st_mode & 0o777) == 0o755
    finally:
        srv.stop()


def test_a_missing_data_folder_reads_as_a_plan_not_a_report(tmp_path):
    """The line the operator reads before saying yes says "would create".

    The data_dir repair is the one call to do() that cannot build its would
    form from the past-tense action by prefixing "would " - that gave "would
    created", in the one sentence the dry run exists to print.
    """
    app, srv = _app(tmp_path)
    try:
        fresh = os.path.join(str(tmp_path), "brand-new-data")
        app.cfg.data_dir = fresh
        got = _repairs(app, dry_run=True)
        assert got["data_dir"]["action"] == f"would create {fresh} (0700)", got
        assert not os.path.isdir(fresh)
    finally:
        srv.stop()


def test_a_dry_run_does_not_call_the_folder_it_would_create_missing(tmp_path):
    """With no data folder, the plan stays quiet about what is inside it.

    The real pass creates the folder and then judges its mode and its temp
    files; a listing that stats the absent folder reported two failures that
    will not exist, which is a plan that teaches the operator to ignore it.
    """
    app, srv = _app(tmp_path)
    try:
        app.cfg.data_dir = os.path.join(str(tmp_path), "brand-new-data")
        got = _repairs(app, dry_run=True)
        failed = {k: v for k, v in got.items() if not v.get("ok")}
        assert failed == {}, failed
        assert not any(k.startswith(("perm:data_dir", "tmp")) for k in got), got
    finally:
        srv.stop()


def test_the_schema_repair_backs_up_the_database_it_read(tmp_path, monkeypatch):
    """#160: the store open at a path other than <data_dir>/stick.db is the
    one repaired and the one copied first; a stick.db sitting at the
    configured path is not touched and is not what the backup is taken from.
    """
    from stick.store import Store
    app, srv = _app(tmp_path)
    try:
        decoy = os.path.join(app.cfg.data_dir, "stick.db")
        before = open(decoy, "rb").read()
        other = Store(str(tmp_path / "elsewhere"))
        app.store = other
        migrations._set_version(other.db, migrations.CURRENT - 1)
        other.db.commit()
        seen = []
        real = migrations.apply

        def spy(db, db_path, data_dir, schema):
            seen.append(db_path)
            return real(db, db_path, data_dir, schema)
        monkeypatch.setattr(migrations, "apply", spy)
        got = _repairs(app)
        assert got.get("schema", {}).get("ok"), got
        real_path = os.path.realpath(str(tmp_path / "elsewhere" / "stick.db"))
        assert [os.path.realpath(p) for p in seen] == [real_path], seen
        assert migrations.version(other.db) == migrations.CURRENT
        assert open(decoy, "rb").read() == before
    finally:
        srv.stop()


CLI_CONFIG = """paths:
  data: {data}
providers:
  - name: p1
    base_url: https://example.invalid/v1
    api_key_env: K1
    model: m1
approval_mode: smart
timezone: Asia/Calcutta
heartbeat_minutes: 60
services:
  app_api: true
  app_port: 8799
"""


def test_the_cli_dry_run_repairs_nothing(tmp_path, monkeypatch, capsys):
    """The door the operator actually uses: `stick doctor --dry-run`.

    The dry-run test above calls doctor.repair directly, so a call site that
    passed dry_run=False would repair for real and leave it green. This drives
    doctor.main, which is what the flag reaches, and plants the repair it must
    not make: a data folder that is missing and would be created.
    """
    monkeypatch.setenv("K1", "test")
    data = tmp_path / "data"
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CLI_CONFIG.format(data=data))
    assert doctor.main(str(cfg), dry_run=True) in (0, 1)
    out = capsys.readouterr().out
    assert "would" in out, out
    assert not data.exists(), (
        "the CLI dry run repaired the folder it was only meant to list")
