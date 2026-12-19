"""doctor --fix repairs the store's own safe problems, and says so first.

Row 99: doctor names what is wrong; --fix repairs only what it can prove and
never touches what it cannot. Two things are added here - a schema version
behind this build, and the dry run that must change nothing - each planted for
real in a temp data dir, and each red without the repair.
"""
import os

from tests.test_fixes import make_app
from solus import doctor, migrations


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
