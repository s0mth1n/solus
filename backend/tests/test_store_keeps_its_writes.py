"""A write must not be reported as saved when it went into a file nobody else
can see.

Live 12-18 on his box, 06:55 IST: health said the agent's descriptors pointed
at /var/lib/solus/data/solus.db-shm (deleted) and solus.db-wal (deleted) and
told the operator to restart it, which the operator did. The restart is the
proof the process could not repair itself: every write it made between the
unlink and the restart went into an inode no other process could open, and
every one of those writes returned success.

The state these tests build is the incident's: the live -wal and -shm are
removed by name under the connection and the process keeps writing. They do
not depend on who removed them, which is still open (12-18).

What the fix may and may not claim is here too: writes made before the
detection are gone from the database, so the bytes are kept in a file a person
can find and the loss is written down. What must never happen is the other
thing - a write that says it worked and cannot be read back by anyone else.
"""

import json
import os
import sqlite3

from solus.store import Store


def _unlink_sides(data_dir):
    """The event: the live -wal and -shm are removed under the connection."""
    gone = []
    for suf in ("-wal", "-shm"):
        p = os.path.join(str(data_dir), "solus.db" + suf)
        if os.path.exists(p):
            os.unlink(p)
            gone.append(p)
    return gone


def _read(db_dir, key):
    """What any other process sees: a read-only connection, as health uses."""
    con = sqlite3.connect(
        "file:%s?mode=ro" % os.path.join(str(db_dir), "solus.db"),
        uri=True, timeout=2)
    try:
        row = con.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    finally:
        con.close()
    return None if row is None else str(row[0])


def _log(data_dir):
    path = os.path.join(str(data_dir), "log.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(ln) for ln in fh if ln.strip()]


def _wal_bytes(path):
    with open(path, "rb") as fh:
        return fh.read(4)


def test_a_write_after_the_wal_is_unlinked_lands_and_is_readable(tmp_path):
    """THE INCIDENT, AS A TEST. The next write after the unlink must reach the
    file other processes read, with no restart and no operator.

    Red before the fix: kv_set returns, nothing raises, and the value another
    process reads is the one from before the unlink - the write went into the
    deleted inode.
    """
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    assert _read(tmp_path, "marker") == "before"
    assert _unlink_sides(tmp_path), "the fixture did not remove anything"

    st.kv_set("marker", "after")        # must not vanish

    assert _read(tmp_path, "marker") == "after", (
        "the write made after the -wal was unlinked is not in the database "
        "another process reads: it was reported as saved and went into a "
        "deleted inode")


def test_a_write_that_cannot_be_made_durable_is_not_reported_as_success(tmp_path):
    """The other half, and the one that cannot be faked green: when there is
    nothing left to reconnect to, the write must fail loudly.

    Red before the fix: with the data dir gone, kv_set returns success while
    writing into an inode that no longer has a name.
    """
    import shutil

    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)
    # nothing to reconnect onto: the whole directory goes, as it does when a
    # mount drops or an operator removes the data dir
    shutil.rmtree(str(tmp_path))

    failed = None
    try:
        st.kv_set("marker", "after")
    except Exception as e:          # noqa: BLE001 - the point is that it raises
        failed = e
    assert failed is not None, (
        "a write into a deleted file with no store left to reconnect to was "
        "reported as success")
    assert "store" in str(failed).lower(), (
        "the failure does not say it was the store that could not be "
        "written: %r" % (failed,))


def test_the_bytes_it_could_not_save_are_kept_where_a_person_can_find_them(tmp_path):
    """Writes made before the detection are gone from the database, so they
    are not thrown away: the frames are copied out of the deleted inode into a
    file in the data dir, and the file is a real WAL (its own magic), not a
    stub or a copy of the database.

    Red before the fix: nothing is kept, because nothing notices.
    """
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)
    st.kv_set("marker", "after")

    orphans = os.path.join(str(tmp_path), "orphans")
    kept = sorted(os.listdir(orphans)) if os.path.isdir(orphans) else []
    assert kept, ("the WAL that was lost was not kept anywhere: the writes it "
                  "held are unrecoverable and nobody was told where they went")
    path = os.path.join(orphans, kept[0])
    assert os.path.getsize(path) > 0, "the kept file is empty"
    magic = _wal_bytes(path)
    assert magic in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"), (
        "the kept file is not a SQLite WAL (magic %r), so it is not the bytes "
        "that were lost" % (magic,))


def test_the_recovery_is_written_down_where_the_next_person_looks(tmp_path):
    """The log line and the record the store keeps of it: what was orphaned,
    what was kept, whether the reconnect worked. A silent reconnect costs the
    next night the same way."""
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)
    st.kv_set("marker", "after")

    events = [e.get("event") for e in _log(tmp_path)]
    assert "store_orphaned" in events, events
    assert "store_reopened" in events, events

    rec = _read(tmp_path, "store_orphan_last")
    assert rec, "the store kept no record of the incident"
    got = json.loads(rec)
    assert any(t.endswith("-wal") for t in got.get("targets") or []), got
    assert got.get("kept"), got
    assert os.path.exists(got["kept"]["path"]), got


def test_a_healthy_store_is_never_reconnected(tmp_path):
    """The guard against a fix that reopens on every write: a store whose
    files are the ones on disk keeps its connection, and says nothing."""
    st = Store(str(tmp_path))
    raw = st.db._raw
    for i in range(50):
        st.kv_set("k%d" % i, str(i))
    assert st.db._raw is raw, "the connection was replaced on a healthy store"
    assert _read(tmp_path, "k49") == "49"
    events = [e.get("event") for e in _log(tmp_path)]
    assert "store_orphaned" not in events, events
