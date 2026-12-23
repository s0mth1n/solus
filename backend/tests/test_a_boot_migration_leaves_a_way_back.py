"""A schema that moved at boot still has a way back.

main 8-26, from the version-bump rehearsal: install.sh's 4c/9 refuses to
migrate while a live process holds the data dir, the installer then starts the
agent, and the agent's own Store() migrates on open. The box ends correct and
the record has no backup, so rollback_plan refuses with "no pre-migration
backup was recorded: restore one by hand" on the one day he needs to go back.

Two paths can move the schema. Whichever one does it, the record has to hold a
backup that matches the data it was taken from - and the backup is taken for
every pending migration, not only the ones a classifier called data=True,
because rollback must not depend on that classification being right.
"""
import glob
import json
import os

import pytest

from stick import migrations, store, upgrade


def _store_at_current(tmp_path):
    d = tmp_path / "data"
    s = store.Store(str(d))
    s.kv_set("k", "v")
    s.close()
    return str(d)


def _bump_to_5(monkeypatch, data=True):
    """The next release: one version past CURRENT, one trivial migration.

    The version is computed rather than written as 5 (12-17): the test used to
    hard-code the number, so the day a real migration 5 landed the fixture was
    describing the current release instead of the next one and both tests here
    went red for a reason that had nothing to do with backups.
    """
    nxt = int(migrations.CURRENT) + 1
    def _step(db, schema: str = "") -> None:
        cols = [r[1] for r in db.execute("PRAGMA table_info(kv)")]
        if "probe_marker" not in cols:
            db.execute("ALTER TABLE kv ADD COLUMN probe_marker TEXT")

    # migrations.CURRENT is the version; store.SCHEMA is the DDL text and
    # must be left alone
    monkeypatch.setattr(migrations, "CURRENT", nxt, raising=False)
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        list(migrations.MIGRATIONS)
                        + [migrations.Migration(nxt, "probe.added", _step,
                                                data=data, what="a column")],
                        raising=False)


def _backups(d):
    return sorted(glob.glob(os.path.join(d, "backups",
                                         "pre-migration-v*.db")))


def test_a_boot_migration_takes_its_own_backup_and_records_it(tmp_path,
                                                              monkeypatch):
    d = _store_at_current(tmp_path)
    assert not _backups(d)
    _bump_to_5(monkeypatch)
    s = store.Store(d)                     # no installer anywhere in this
    s.close()
    made = _backups(d)
    assert made, "the boot migration took no backup"
    rec = json.load(open(os.path.join(d, ".previous-version")))
    assert rec["backup"] == made[0], rec
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "restore", plan
    assert plan["backup"] == made[0], plan
    assert "no pre-migration backup" not in plan["reason"], plan


def test_a_schema_only_migration_still_leaves_a_way_back(tmp_path,
                                                        monkeypatch):
    """data=False used to mean no backup, and rollback then refused.

    The refusal is right; what was wrong is that it fires for a migration that
    changed nothing but a number, so the operator cannot tell "no backup
    needed" from "no backup was taken" - the same sentence either way."""
    d = _store_at_current(tmp_path)
    _bump_to_5(monkeypatch, data=False)
    s = store.Store(d)
    s.close()
    made = _backups(d)
    assert made, "a schema-only migration left no backup"
    rec = json.load(open(os.path.join(d, ".previous-version")))
    assert rec["backup"] == made[0], rec
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "restore", plan


def test_a_store_with_data_and_no_recorded_version_still_gets_a_record(tmp_path,
                                                                     monkeypatch):
    """The case the first cut missed, and it would have shipped silent.

    `found > 0` is not "this store has something of his in it": a data dir with
    rows and PRAGMA user_version=0 is a real case, and the narrower test took
    the backup, wrote no record, and left rollback_plan answering "no previous
    version recorded" while the copies sat on disk. The predicate is the same
    one the notice two lines above already uses.
    """
    import sqlite3
    d = _store_at_current(tmp_path)
    con = sqlite3.connect(os.path.join(d, "solus.db"))
    con.execute("PRAGMA user_version=0")
    con.commit()
    con.close()
    assert sqlite3.connect(os.path.join(d, "solus.db")).execute(
        "SELECT count(*) FROM kv").fetchone()[0] >= 1
    _bump_to_5(monkeypatch)
    s = store.Store(d)
    s.close()
    made = _backups(d)
    assert made, "a store with data and no version got no backup"
    rec = json.load(open(os.path.join(d, ".previous-version")))
    # in made, not made[0]: a store with rows and no recorded version walks
    # every step, and more than one backup can be taken on the way (12-17).
    # What the test is about is that the record names a real backup and
    # rollback can find it, which is what the two lines below assert.
    assert rec["backup"] in made, rec
    plan = upgrade.rollback_plan(d)
    assert plan["action"] == "restore", plan
