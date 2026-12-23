"""An older store opens with its rows, and a newer one is refused.

Live on the box (main 12-16, from 53fbe5aa): declaring messages.msg_id in
SCHEMA and creating an index on it in the same schema text meant the CREATE
INDEX ran at open, before the column was adopted. On a store whose messages
table predated the column that raised "no such column: msg_id" - a
DatabaseError, which the open path took for corruption: it renamed his store
to solus.db.corrupt-<stamp>, made a clean one, and migration then reported 0
to 4, so /status read "The store is at schema version 4 ... The last start
brought it from 0 to 4" on a store it had just replaced.

Two properties are pinned here, and the second is the one that was silently
lost: an older store keeps every row it had, and a store written by a NEWER
build is refused before any DDL can fail on it - otherwise the downgrade guard
is bypassed by the same bug and a downgrade discards the store instead of
refusing it.
"""

import pathlib
import shutil
import sqlite3

import pytest

from stick import migrations
from stick.store import Store

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "store-before-depth.db"


def _data_dir(tmp_path, name="data"):
    d = tmp_path / name
    d.mkdir()
    return d


def test_an_older_store_keeps_its_rows_after_open(tmp_path):
    data = _data_dir(tmp_path)
    shutil.copy(FIXTURE, data / "solus.db")
    st = Store(str(data))
    assert st.recovered_from is None, (
        f"the store was set aside as {st.recovered_from}")
    assert not list(data.glob("solus.db.corrupt-*")), "his store was renamed"
    assert st.db.execute(
        "SELECT count(*) FROM messages").fetchone()[0] == 1, "the message is gone"
    assert st.db.execute(
        "SELECT count(*) FROM tasks").fetchone()[0] == 1, "the task is gone"
    assert st.migration.get("from") == 3, st.migration


def test_a_newer_store_is_refused_before_any_schema_runs(tmp_path):
    data = _data_dir(tmp_path)
    shutil.copy(FIXTURE, data / "solus.db")
    con = sqlite3.connect(str(data / "solus.db"))
    con.execute(f"PRAGMA user_version={migrations.CURRENT + 1}")
    # A TABLE THIS BUILD'S SCHEMA CREATES, REMOVED FIRST (12-19). "Before any
    # schema runs" was in this test's name and nowhere in its assertions: with
    # the version check deleted the test still passed, because migrations.apply
    # refuses the store a second time further down and TooNew is TooNew. The
    # ordering is what the live bug was - executescript(SCHEMA) ran on a store
    # this build cannot read, and the DDL is what raised the DatabaseError the
    # open path took for corruption. So a table SCHEMA would create is dropped
    # here, and after the refusal it must still be gone.
    con.execute("DROP TABLE IF EXISTS kv")
    con.commit()
    con.close()
    with pytest.raises(migrations.TooNew):
        Store(str(data))
    assert not list(data.glob("solus.db.corrupt-*")), (
        "a too-new store was set aside instead of refused")
    con = sqlite3.connect(str(data / "solus.db"))
    try:
        made = con.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='kv'").fetchone()[0]
    finally:
        con.close()
    assert made == 0, (
        "the refusal came after the schema had already run on it: the table "
        "SCHEMA creates is in a store this build must not write to")



def test_a_schema_error_does_not_set_the_store_aside(tmp_path, monkeypatch):
    """The structural half: a DatabaseError is not evidence of corruption.

    A missing column is a DatabaseError, and the corrupt-store branch used to
    take it: the store was renamed and an empty one came up. Here the open
    raises exactly that error, and the file must still be in place afterwards -
    the failure is handed on to the migration path, which can name the column.
    """
    data = _data_dir(tmp_path)
    shutil.copy(FIXTURE, data / "solus.db")
    calls = {"n": 0}
    real = Store._open

    def boom(self, path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("no such column: msg_id")
        return real(self, path)

    monkeypatch.setattr(Store, "_open", boom)
    with pytest.raises(sqlite3.OperationalError):
        Store(str(data))
    assert (data / "solus.db").exists(), "his store was moved out of the way"
    assert not list(data.glob("solus.db.corrupt-*")), "his store was renamed"


def test_a_damaged_file_is_still_set_aside(tmp_path):
    """And the branch that must keep working still does: a file sqlite cannot
    read is set aside and the box starts clean rather than crash-looping."""
    data = _data_dir(tmp_path)
    (data / "solus.db").write_bytes(b"this is not a database at all" * 40)
    st = Store(str(data))
    assert st.recovered_from, "a damaged store was not set aside"
    assert list(data.glob("solus.db.corrupt-*")), "nothing was kept aside"
