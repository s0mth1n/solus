"""The whole-database comparison, proved on synthetic cases first.

"missing 0" in the importer means no memory row is lost; a WAL carries pages of
every table. These tests build both cases: a store where everything matches,
and a store where a row in another table is gone from live and only the parked
WAL still has it.
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import walcompare
from stick.store import Store


def _park(st, data_dir, name="solus.db-wal.20261218-201407-503060"):
    d = os.path.join(data_dir, "orphans")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name)
    shutil.copy(os.path.join(data_dir, "solus.db-wal"), path)
    return path


def test_a_store_that_matches_everywhere_reports_no_difference(tmp_path):
    data = str(tmp_path)
    st = Store(data)
    st.remember("fact", "the gate code is 9182")
    st.kv_set("marker", "a kv row")
    parked = _park(st, data)
    st.close()
    got = walcompare.compare_one(data, parked)
    assert got["error"] == "", got
    assert got["differing"] == [], got["differing"]
    # and it looked at more than the memory table
    assert "memory" in got["tables"] and "kv" in got["tables"], got["tables"]


def test_a_row_lost_from_another_table_is_named(tmp_path):
    """The case that matters: not a memory row, a different table, and only the
    parked WAL still has it."""
    data = str(tmp_path)
    st = Store(data)
    st.remember("fact", "an ordinary fact")
    st.db.execute("INSERT OR REPLACE INTO kv(k, v) VALUES ('a_job', 'running')")
    st.db.commit()
    parked = _park(st, data)
    # the live store loses that row, as it would if the frame never reached it
    st.db.execute("DELETE FROM kv WHERE k='a_job'")
    st.db.commit()
    st.close()
    got = walcompare.compare_one(data, parked)
    assert got["error"] == "", got
    assert "kv" in got["differing"], got["tables"]
    assert got["tables"]["kv"]["missing"] >= 1, got["tables"]["kv"]
    # the memory table still matches: the loss is elsewhere, and named
    assert got["tables"]["memory"]["missing"] == 0, got["tables"]["memory"]


def test_the_comparison_creates_nothing_in_the_data_dir(tmp_path):
    data = str(tmp_path)
    st = Store(data)
    st.remember("fact", "a fact that stays put")
    parked = _park(st, data)
    st.close()
    before = {n: (os.stat(os.path.join(data, n)).st_ino,
                  os.stat(os.path.join(data, n)).st_size,
                  round(os.stat(os.path.join(data, n)).st_mtime, 3))
              for n in sorted(os.listdir(data))}
    walcompare.compare_all(data)
    after = {n: (os.stat(os.path.join(data, n)).st_ino,
                 os.stat(os.path.join(data, n)).st_size,
                 round(os.stat(os.path.join(data, n)).st_mtime, 3))
             for n in sorted(os.listdir(data))}
    assert after == before, "the comparison wrote to the data dir"
