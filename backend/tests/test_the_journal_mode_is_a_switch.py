"""The journal mode is a switch, and the safety checks follow it.

Main 12-19: WAL maps the wal-index from solus.db-shm, and a write to a mapped
page the filesystem cannot back is a SIGBUS rather than an error - five of those
killed the agent. A rollback journal has no wal-index and nothing mapped. It is
off by default; these tests prove the switch works at every site that sets the
mode, and that the checks which caught real faults do not go blind when it is
on.
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import consent, store as store_mod
from stick.store import Store, wanted_journal_mode


def test_the_default_is_still_wal(tmp_path, monkeypatch):
    monkeypatch.delenv(store_mod.JOURNAL_ENV, raising=False)
    st = Store(str(tmp_path))
    try:
        assert wanted_journal_mode(str(tmp_path)) == "WAL"
        assert st.journal_mode() == "wal"
        assert st.in_wal() is True
    finally:
        st.close()


def test_the_switch_turns_the_store_to_a_rollback_journal(tmp_path, monkeypatch):
    monkeypatch.setenv(store_mod.JOURNAL_ENV, "DELETE")
    st = Store(str(tmp_path))
    try:
        assert st.journal_mode() == "delete", st.journal_mode()
        assert st.in_wal() is False
        # nothing mapped: no wal-index, no -wal
        names = os.listdir(str(tmp_path))
        assert not any(n.endswith("-shm") or n.endswith("-wal") for n in names), \
            names
        st.remember("fact", "a fact in a rollback journal")
        assert st.recall("rollback journal")
        # the WAL machinery is inert rather than removed
        got = st.wal_checkpoint("TRUNCATE")
        assert got.get("skipped") is True
        assert "not in WAL mode" in (got.get("why") or ""), got
    finally:
        st.close()


def test_the_reconnect_path_also_honours_the_switch(tmp_path, monkeypatch):
    """store._reopen sets the mode on the new connection; a switch that only
    covered the first open would flip back to WAL on the first reconnect."""
    monkeypatch.setenv(store_mod.JOURNAL_ENV, "DELETE")
    st = Store(str(tmp_path))
    try:
        assert st.journal_mode() == "delete"
        res = st.reopen("test: the switch must survive a reconnect")
        assert res.get("ok"), res
        assert st.journal_mode() == "delete", (
            "the reconnect put the store back on WAL")
    finally:
        st.close()


def test_the_consent_store_honours_the_switch(tmp_path, monkeypatch):
    """consent.py sets its own mode on its own database."""
    monkeypatch.setenv(store_mod.JOURNAL_ENV, "DELETE")
    data = str(tmp_path)
    consent.configure(data, base_url="http://127.0.0.1:9")
    con = consent._connect()
    try:
        got = con.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(got).lower() == "delete", got
    finally:
        con.close()


def test_the_descriptor_check_still_catches_a_replaced_file(tmp_path,
                                                            monkeypatch):
    """The check that caught the real fault once must not go blind just because
    the side is called -journal instead of -wal."""
    monkeypatch.setenv(store_mod.JOURNAL_ENV, "DELETE")
    data = str(tmp_path)
    st = Store(data)
    try:
        st.remember("fact", "a fact that will be replaced under the connection")
        assert st.sides_moved() is False
        db = os.path.join(data, "solus.db")
        keep = os.path.join(str(tmp_path.parent), "keep.db")
        shutil.copy2(db, keep)
        os.rename(db, db + ".moved")      # the descriptor keeps the old file
        shutil.copy2(keep, db)            # and the path gets a new one
        assert st.sides_moved() is True
        got = st.orphaned()
        assert got.get("replaced"), got
        assert any(p.endswith("solus.db") for p in got["replaced"]), got
    finally:
        st.close()
