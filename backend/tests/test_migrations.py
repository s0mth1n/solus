"""The store moves forward a version without losing anything: an old-shaped
database through every migration, a failure that leaves it where it was, a
newer store that refuses to open, the backup, and the one way down.

The old database here is built by hand from the shape a pre-migration build
wrote (a tasks table without the newer columns, no version recorded), then
opened by the real Store.
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import migrations as M
from solus.store import Store, SCHEMA

OLD_SCHEMA = """
CREATE TABLE messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
  role TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL,
  created REAL NOT NULL);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
  prompt TEXT, status TEXT NOT NULL DEFAULT 'queued',
  created REAL NOT NULL, result TEXT);
CREATE TABLE memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed', text TEXT NOT NULL,
  ts REAL NOT NULL, source TEXT);
CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def _old_db(tmp_path, *, done=2, queued=1):
    """A real old-shaped database with rows in it, at no version at all."""
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    path = data / "solus.db"
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    for i in range(5):
        con.execute("INSERT INTO messages(session, role, content, ts) "
                    "VALUES ('main', 'user', ?, 1.0)", (f"old message {i}",))
    for i in range(done):
        con.execute("INSERT INTO tasks(title, prompt, status, created) "
                    "VALUES (?, 'p', 'done', 1.0)", (f"done task {i}",))
    for i in range(queued):
        con.execute("INSERT INTO tasks(title, prompt, status, created) "
                    "VALUES (?, 'p', 'queued', 1.0)", (f"queued task {i}",))
    con.execute("INSERT INTO memory(kind, text, ts) VALUES "
                "('fact', 'he likes tea', 1.0)")
    con.commit()
    assert con.execute("PRAGMA user_version").fetchone()[0] == 0
    con.close()
    return str(data), str(path)


def test_an_old_store_upgrades_through_every_migration_with_its_rows(
        tmp_path):
    data, path = _old_db(tmp_path)
    assert M.version(sqlite3.connect(path)) == 0
    store = Store(data)
    try:
        # the version is the current one, and every migration ran in order
        assert M.version(store.db) == M.CURRENT
        applied = [m["version"] for m in store.migration["applied"]]
        assert applied == [m.version for m in M.MIGRATIONS]
        # its rows are all still there
        assert store.db.execute(
            "SELECT count(*) FROM messages").fetchone()[0] == 5
        assert store.db.execute(
            "SELECT count(*) FROM tasks").fetchone()[0] == 3
        assert store.db.execute(
            "SELECT text FROM memory").fetchone()[0] == "he likes tea"
        # and the migrations did their backfills on the old rows
        done = store.db.execute(
            "SELECT count(*) FROM tasks WHERE status='done' AND "
            "delivered=1").fetchone()[0]
        assert done == 2
        acked = store.db.execute(
            "SELECT count(*) FROM tasks WHERE ack_sent=1").fetchone()[0]
        assert acked == 3
        # a data migration took a verified backup and said where it is
        assert store.migration["backup"]
        assert os.path.exists(store.migration["backup"])
        probe = sqlite3.connect(store.migration["backup"])
        try:
            assert probe.execute("PRAGMA integrity_check").fetchone()[0] \
                == "ok"
            # the backup is the shape *before* the data migration
            assert probe.execute(
                "SELECT count(*) FROM tasks WHERE status='done'").fetchone()[0] \
                == 2
        finally:
            probe.close()
    finally:
        store.close()


def test_the_second_open_has_nothing_to_do(tmp_path):
    data, _path = _old_db(tmp_path)
    Store(data).close()
    again = Store(data)
    try:
        assert again.migration["applied"] == []
        assert again.migration["from"] == M.CURRENT
    finally:
        again.close()


def test_a_failing_migration_leaves_the_store_where_it_was(tmp_path,
                                                           monkeypatch):
    data, path = _old_db(tmp_path)
    # a migration that fails after it has already written something
    nxt = M.CURRENT + 1
    bad = M.Migration(nxt, "broken",
                      lambda db, schema="": (_ for _ in ()).throw(
                          RuntimeError("boom")))
    monkeypatch.setattr(M, "MIGRATIONS", M.MIGRATIONS + [bad])
    monkeypatch.setattr(M, "CURRENT", nxt)
    with pytest.raises(M.MigrationError) as ei:
        Store(data)
    e = ei.value
    assert e.version == nxt and e.name == "broken"
    assert "boom" in str(e)
    assert f"still at version {nxt - 1}" in str(e)     # the plain line
    # the database is readable and at the version it had reached
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == nxt - 1
        assert con.execute("SELECT count(*) FROM messages").fetchone()[0] == 5
    finally:
        con.close()


def test_a_newer_store_refuses_to_open_with_a_plain_line(tmp_path):
    data, path = _old_db(tmp_path)
    con = sqlite3.connect(path)
    con.execute(f"PRAGMA user_version={M.CURRENT + 5}")
    con.commit()
    con.close()
    with pytest.raises(M.TooNew) as ei:
        Store(data)
    line = str(ei.value)
    assert f"schema version {M.CURRENT + 5}" in line
    assert f"this build knows {M.CURRENT}" in line
    assert "will not touch it" in line
    # and it was not touched: still the newer version, rows intact
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == \
            M.CURRENT + 5
        assert con.execute("SELECT count(*) FROM messages").fetchone()[0] == 5
    finally:
        con.close()


def test_the_last_migration_can_be_undone_and_no_further(tmp_path):
    data, path = _old_db(tmp_path)
    store = Store(data)
    try:
        assert M.version(store.db) == M.CURRENT
        res = M.downgrade(store.db, path, data)
        assert res["from"] == M.CURRENT and res["to"] == M.CURRENT - 1
        assert res["undone"] == "tasks.ack_sent"
        assert os.path.exists(res["backup"])
        assert M.version(store.db) == M.CURRENT - 1
        # one more step needs a restore, and says so
        with pytest.raises(M.NeedRestore) as ei:
            M.downgrade(store.db, path, data)
        assert "no down path" in str(ei.value)
        assert "Restore the database instead" in str(ei.value)
        # the rows never moved
        assert store.db.execute(
            "SELECT count(*) FROM messages").fetchone()[0] == 5
    finally:
        store.close()


def test_the_version_list_is_ordered_and_unique():
    versions = [m.version for m in M.MIGRATIONS]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)
    assert versions == list(range(1, M.CURRENT + 1))
    # only the last one has a way down
    assert [m.version for m in M.MIGRATIONS if m.down] == [M.CURRENT]


def test_describe_lists_every_migration():
    rows = M.describe()
    assert len(rows) == M.CURRENT
    assert rows[0]["version"] == 1 and rows[0]["what"]
    assert rows[-1]["has_down"] is True


# ---- a migration on a connection that is already mid-transaction --------

class _Bare:
    """The smallest thing migrations.apply needs: execute, and the raw
    connection behind it, the same shape Store.db has."""

    def __init__(self, con):
        self._raw = con

    def execute(self, sql, *args):
        return self._raw.execute(sql, *args)


def test_an_upgrade_runs_when_the_connection_has_pending_work(tmp_path):
    """The store does not autocommit, so a write it made after the last
    commit leaves an implicit transaction open. The upgrade then could not
    take its own, and said "cannot start a transaction within a
    transaction" instead of moving the store forward."""
    data, path = _old_db(tmp_path)
    con = sqlite3.connect(path)
    try:
        con.execute("INSERT INTO messages(session, role, content, ts) "
                    "VALUES ('main', 'user', 'said after the last commit', "
                    "2.0)")
        assert con.in_transaction, "the write should leave a transaction open"
        db = _Bare(con)
        out = M.apply(db, path, data, SCHEMA)
        assert out["to"] == M.CURRENT, out
        assert M.version(db) == M.CURRENT
    finally:
        con.close()


def test_an_undo_runs_when_the_connection_has_pending_work(tmp_path):
    data, path = _old_db(tmp_path)
    store = Store(data)
    try:
        store.db.execute(
            "INSERT INTO memory(kind, text, ts) VALUES ('fact', 'pending', "
            "1.0)")
        assert store.db._raw.in_transaction, "boot should leave work open"
        res = M.downgrade(store.db, path, data)
        assert res["to"] == M.CURRENT - 1, res
        assert M.version(store.db) == M.CURRENT - 1
    finally:
        store.close()
