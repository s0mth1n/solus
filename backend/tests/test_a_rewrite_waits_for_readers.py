"""A rewrite waits for readers, and VACUUM is off unless asked for.

VACUUM rewrites the whole database in place; a TRUNCATE checkpoint cuts the WAL
down. Both are safe for this connection and unsafe for any other process with
the file open, because SQLite memory-maps the -shm and a mapping whose backing
goes away is a SIGBUS, not an error. The claim keeps other WRITERS out; readers
take no claim (a shared lock cannot be granted against an exclusive one), so the
question is asked of the system with the holder scan health already has.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.store import Store

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_vacuum_is_off_unless_asked_for(tmp_path, monkeypatch):
    data = str(tmp_path)
    monkeypatch.delenv("STICK_VACUUM", raising=False)
    st = Store(data)
    try:
        assert st.vacuum_enabled() is False
        st.kv_set("vacuum_enabled", "1")
        assert st.vacuum_enabled() is True
        st.kv_set("vacuum_enabled", "0")
        assert st.vacuum_enabled() is False
    finally:
        st.close()
    monkeypatch.setenv("STICK_VACUUM", "1")
    st2 = Store(data)
    try:
        assert st2.vacuum_enabled() is True
    finally:
        st2.close()


def test_a_checkpoint_does_not_truncate_while_another_process_reads(tmp_path):
    """The reader is a real second process with the store open."""
    data = str(tmp_path)
    st = Store(data)
    try:
        for i in range(50):
            st.remember("fact", "a fact worth checkpointing %d" % i)
        st.db.commit()
        reader = subprocess.Popen(
            [sys.executable, "-c",
             "import sys, time\n"
             "sys.path.insert(0, %r)\n" % _HERE
             + "import sqlite3\n"
               "con = sqlite3.connect('file:%s/stick.db?mode=ro', uri=True)\n"
             % data
             + "con.execute('SELECT count(*) FROM memory').fetchone()\n"
               "print('READING', flush=True)\n"
               "time.sleep(20)\n"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            assert "READING" in reader.stdout.readline()
            got = st.wal_checkpoint("TRUNCATE")
            assert got.get("skipped") is True, got
            assert "another process" in (got.get("why") or ""), got
        finally:
            reader.kill()
            reader.wait(timeout=10)
    finally:
        st.close()


def test_a_checkpoint_truncates_when_nothing_else_has_it(tmp_path):
    data = str(tmp_path)
    st = Store(data)
    try:
        st.remember("fact", "a fact worth checkpointing")
        st.db.commit()
        got = st.wal_checkpoint("TRUNCATE")
        assert not got.get("skipped"), got
        assert got["ok"] or got["busy"] is not None, got
    finally:
        st.close()


def test_prune_does_not_vacuum_unless_enabled(tmp_path, monkeypatch):
    """The behaviour, not just the switch: a store with more than a quarter of
    its pages free runs prune, and VACUUM does not run."""
    monkeypatch.delenv("STICK_VACUUM", raising=False)
    data = str(tmp_path)
    st = Store(data)
    try:
        for i in range(200):
            st.remember("fact", ("a row that will be deleted %d " % i)
                        + "padding " * 400)
        st.db.commit()
        st.db.execute("DELETE FROM memory")
        st.db.commit()
        pages = st.db.execute("PRAGMA page_count").fetchone()[0]
        free = st.db.execute("PRAGMA freelist_count").fetchone()[0]
        assert free / pages > 0.25, (free, pages)
        out = st.prune(days=365)
        assert out.get("vacuumed") in (False, None), out
        free_after = st.db.execute("PRAGMA freelist_count").fetchone()[0]
        assert free_after > 0, "the store rewrote itself with vacuum off"
    finally:
        st.close()
