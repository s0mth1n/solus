"""The facts in a parked WAL can be imported, and never by replaying onto live.

Measured 12-19: a parked WAL dropped next to a database that has moved on does
not error, it silently rolls the database back to the WAL's point in time (a
copy went from 31 rows to 1, no warning). So the importer replays into a
scratch copy, diffs the rows, and inserts only what is missing.
"""
import os
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import walimport
from solus.store import Store


def _park(store, data_dir, name="solus.db-wal.20261218-201407-503060"):
    """Copy the store's live WAL into orphans/, the way the store does when it
    finds its own files gone."""
    d = os.path.join(data_dir, "orphans")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name)
    shutil.copy(os.path.join(data_dir, "solus.db-wal"), path)
    return path


def test_a_fact_only_in_the_parked_wal_is_imported(tmp_path):
    data = str(tmp_path)
    st = Store(data)
    try:
        st.remember("fact", "the spare key is under the violet orchid")
        parked = _park(st, data)
        assert os.path.getsize(parked) > 0
        # the live store loses it, as it would if the frames never reached the
        # main file: the import is the only way back
        st.db.execute("DELETE FROM memory WHERE text LIKE '%violet orchid%'")
        st.db.commit()
        assert not st.recall("violet"), "fixture: the fact is gone"

        dry = walimport.import_one(st, parked, dry_run=True)
        assert dry["missing"] == 1, dry
        assert dry["imported"] == 0, "a dry run wrote something"
        assert not st.recall("violet"), "a dry run wrote something"

        got = walimport.import_one(st, parked, dry_run=False)
        assert got["imported"] == 1, got
        hits = st.recall("violet")
        assert hits, "the imported fact is not findable"
        # provenance: the row says where it came from
        row = st.db.execute(
            "SELECT source FROM memory WHERE text LIKE '%violet orchid%'").fetchone()
        assert row["source"].startswith("imported:"), row["source"]
    finally:
        st.close()


def test_an_empty_diff_writes_nothing(tmp_path):
    """The case that proves it will not double-write: the parked WAL's facts
    are all already in the live store."""
    data = str(tmp_path)
    st = Store(data)
    try:
        st.remember("fact", "a fact that is already stored")
        parked = _park(st, data)
        before = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
        got = walimport.import_one(st, parked, dry_run=False)
        after = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
        assert got["missing"] == 0, got
        assert got["imported"] == 0, got
        assert before == after, (before, after)
        assert len(st.recall("already stored")) == 1, "the fact was duplicated"
    finally:
        st.close()


def test_the_live_database_is_never_written_by_the_replay(tmp_path):
    """The parked WAL is only ever put next to a scratch copy. If it were put
    next to the live file, SQLite would roll the live database back to the
    WAL's point in time and everything after it would be gone."""
    data = str(tmp_path)
    st = Store(data)
    try:
        st.remember("fact", "the early fact")
        parked = _park(st, data)
        for i in range(20):
            st.remember("fact", "later fact %d" % i)
        st.db.commit()
        before = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
        walimport.import_one(st, parked, dry_run=False)
        after = st.db.execute("SELECT count(*) FROM memory").fetchone()[0]
        assert after >= before, (
            "the replay rolled the live database back: %d -> %d"
            % (before, after))
        assert st.db.execute(
            "SELECT count(*) FROM memory WHERE text LIKE 'later fact %'"
        ).fetchone()[0] == 20, "later facts were lost to the replay"
    finally:
        st.close()


def test_an_unreadable_or_empty_file_is_reported_not_guessed(tmp_path):
    data = str(tmp_path)
    st = Store(data)
    try:
        d = os.path.join(data, "orphans")
        os.makedirs(d, exist_ok=True)
        empty = os.path.join(d, "solus.db-wal.20261218-000000-1")
        open(empty, "wb").close()
        got = walimport.import_one(st, empty, dry_run=False)
        assert got["imported"] == 0 and "empty" in got["error"], got
        junk = os.path.join(d, "solus.db-wal.20261218-000001-2")
        with open(junk, "wb") as fh:
            fh.write(b"not a wal at all" * 100)
        got2 = walimport.import_one(st, junk, dry_run=False)
        assert got2["imported"] == 0, got2
        assert got2["error"], got2
    finally:
        st.close()


def test_a_dry_run_opens_no_store_and_writes_nothing(tmp_path):
    """Main 12-19: a command whose name says it will not write must not be able
    to. The first version opened a full Store - migrations and boot repair
    included - to answer a question about not changing anything."""
    data = str(tmp_path)
    st = Store(data)
    st.remember("fact", "a fact that stays put")
    parked = _park(st, data)
    st.close()
    before = {n: (os.stat(os.path.join(data, n)).st_ino,
                  os.stat(os.path.join(data, n)).st_size,
                  round(os.stat(os.path.join(data, n)).st_mtime, 3))
              for n in sorted(os.listdir(data))}
    got = walimport.import_all(data, data, dry_run=True)
    after = {n: (os.stat(os.path.join(data, n)).st_ino,
                 os.stat(os.path.join(data, n)).st_size,
                 round(os.stat(os.path.join(data, n)).st_mtime, 3))
             for n in sorted(os.listdir(data))}
    assert got["files"] and got["files"][0]["file"], got
    assert set(after) == set(before), (
        "a dry run created or removed files: %s -> %s"
        % (sorted(before), sorted(after)))
    assert after == before, "a dry run changed a file in the data dir"


def test_a_dry_run_works_while_the_store_is_held(tmp_path):
    """It takes no claim, because it is not a writer: on a live box the dry run
    must answer, not be refused."""
    data = str(tmp_path)
    holder = Store(data)
    try:
        holder.remember("fact", "the live store holds this")
        parked = _park(holder, data)
        got = walimport.import_one(data, parked, dry_run=True)
        assert got["error"] == "", got
        assert got["rows_in_wal"] >= 1, got
        assert got["imported"] == 0
    finally:
        holder.close()
