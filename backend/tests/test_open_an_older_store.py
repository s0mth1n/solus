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

from solus import migrations
from solus.store import Store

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
    con.commit()
    con.close()
    with pytest.raises(migrations.TooNew):
        Store(str(data))
    assert not list(data.glob("solus.db.corrupt-*")), (
        "a too-new store was set aside instead of refused")

