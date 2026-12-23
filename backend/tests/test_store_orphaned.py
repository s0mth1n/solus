"""A store whose -wal is unlinked under it must not go silent.

Live 12-17 on his box: /proc/<pid>/fd showed solus.db-wal (deleted), 362 KB
and still being committed to every 20 s, while the file on disk was a new,
empty one created 3.5 minutes earlier. Every write the agent made from then
on SUCCEEDED, was invisible to health, the doctor and the box report, and was
lost when the process exited. Nothing raised, so nothing was said: no
task_died, no loop_died, no write failure. health read the empty file and
reported "the alive loop and the poll loop have stopped", and the box was
restarted four times for a fault that was in the reading, not in the loops.

The state is what these tests build, not the culprit: a second read-write
opener that closes can cause it, and the tests do not depend on which one did.
"""

import os
import sqlite3
import time

from stick import health
from stick.store import Store


def _unlink_sides(data_dir):
    """The event: the live -wal and -shm are replaced under the connection."""
    gone = []
    for suf in ("-wal", "-shm"):
        p = os.path.join(str(data_dir), "solus.db" + suf)
        if os.path.exists(p):
            os.unlink(p)
            gone.append(p)
    return gone


def _fresh_pulse(data_dir):
    """What any other process sees: a read-only connection, as health uses."""
    con = sqlite3.connect(
        "file:%s?mode=ro" % os.path.join(str(data_dir), "solus.db"),
        uri=True, timeout=2)
    try:
        row = con.execute("SELECT v FROM kv WHERE k='alive_ts'").fetchone()
    finally:
        con.close()
    return "" if row is None else str(row[0])


def test_a_store_whose_files_were_unlinked_says_so(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", "1")
    assert st.orphaned() == {}, "a healthy store was reported as orphaned"
    assert _unlink_sides(tmp_path), "the fixture did not remove anything"
    got = st.orphaned()
    assert got, ("the store did not notice that its -wal/-shm were replaced: "
                 "every write it makes from here is invisible and will be "
                 "lost at the next restart")
    assert any(t.endswith("-wal") for t in got["targets"]), got
    assert any(t.endswith("-shm") for t in got["targets"]), got


def test_the_pulse_is_visible_again_after_the_reconnect(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", "1")
    _unlink_sides(tmp_path)
    assert st.orphaned(), "the fixture did not orphan the store"
    res = st.reopen("its files were replaced under it")
    assert res["ok"], res
    st.kv_set("alive_ts", "2")
    assert _fresh_pulse(tmp_path) == "2", (
        "the pulse written after the reconnect is still invisible to another "
        "process: the connection is writing into a deleted inode")


def test_while_orphaned_a_connection_writes_where_nobody_can_read(tmp_path):
    """The trap, stated at the level it is true at: the write SUCCEEDS and
    nobody else sees it.

    THE STORE IS NO LONGER THE THING THAT SHOWS THIS (12-18). It repairs
    itself now, so a store write after the unlink lands where it should - see
    test_store_keeps_its_writes.py. The fault is still real, and it is still
    what an ordinary sqlite3 connection does when its -wal is removed under
    it, which is the shape of every second writer on the box. That is what
    this asserts, so the fixture is proven to reproduce the incident even
    though the product no longer falls into it.

    On the box this is what the record holds. Another process reading the
    store got stale values (that is how health reported the pulse frozen at
    23:50:09 for four minutes), and the process's own checkpoint, which opens
    a second connection, got "OperationalError: disk I/O error" with 2.8 GB
    free. Neither of those is a read that works.
    """
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", "1")
    db = os.path.join(str(tmp_path), "solus.db")
    other = sqlite3.connect(db)             # a plain connection, as a second
    try:                                    # writer opens this store
        other.execute("SELECT 1 FROM kv").fetchone()
        _unlink_sides(tmp_path)
        other.execute("INSERT OR REPLACE INTO kv(k, v) VALUES('alive_ts','2')")
        other.commit()                      # succeeds, which is the whole trap
        try:
            seen = _fresh_pulse(tmp_path)
        except sqlite3.Error as e:
            seen = "raised %s: %s" % (type(e).__name__, e)
        assert seen != "2", (
            "a pulse written into a deleted -wal was readable by another "
            "process, so the fault this file exists for did not happen in "
            "this fixture")
    finally:
        other.close()


def test_the_reconnect_is_never_silent(tmp_path):
    st = Store(str(tmp_path))
    _unlink_sides(tmp_path)
    assert st.orphaned()
    st.reopen("its files were replaced under it")
    path = os.path.join(str(tmp_path), "log.jsonl")
    body = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
    assert "store_reopened" in body, (
        "the reconnect left no line: a silent reconnect costs a night the "
        "next time it happens")


def test_health_does_not_write_to_a_store_an_agent_holds(tmp_path):
    """The probe is the other half of this fault: it opens the live store
    read-write on its own connection, and a read-write connection that closes
    can unlink the -wal the running agent is holding."""
    import fcntl

    st = Store(str(tmp_path))
    st.kv_set("alive_ts", str(time.time()))
    # THE STORE ABOVE IS THE HOLDER NOW (12-19). This used to take solus.lock
    # by hand to stand in for a live agent; the store takes that claim itself
    # when it opens for writing, so the hand-rolled flock now collides with
    # the claim and blocks. The condition the test needs - a live holder on
    # this directory, in this process - is already true.
    got = health._store(str(tmp_path))
    assert got["writable"] is None, got
    assert not st.orphaned(), (
        "the health check wrote to a store an agent was holding")


def test_health_names_the_orphaned_store_in_the_incidents_own_state(tmp_path):
    """THE FIXTURE HAS TO BE THE INCIDENT, not a convenient version of it.

    On the box the path solus.db-wal was a new, empty file whose mtime was
    frozen at 23:50:28, because the agent was writing into the deleted inode
    it still held open. A rule that compares freshness sees both halves stale
    and says "not orphaned", while every write the agent makes goes nowhere.
    So this fixture unlinks the sides, keeps the writer writing, and pushes
    the on-disk WAL's mtime ten minutes into the past. Only the inode reading
    is true here.
    """
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", "1")
    _unlink_sides(tmp_path)
    # NO STORE WRITE HERE (12-18): the store repairs itself on the next write
    # now, and this test is about the reading, not the repair. The connection
    # is left holding the deleted inode, which is the state the reading has to
    # be right about.
    wal = os.path.join(str(tmp_path), "solus.db-wal")
    # the other process's open created a new, EMPTY -wal at the path; the
    # agent's own descriptors still point at the deleted inode
    open(wal, "w").close()
    old = time.time() - 600
    os.utime(wal, (old, old))           # the incident's frozen on-disk mtime
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["checked"] is True, got
    assert got["orphaned"] is True, (
        "health called an orphaned store healthy: this is the sentence it "
        "said on the box, from a rule that read freshness instead of inodes")
    assert any(t.endswith("-wal (deleted)") for t in got["targets"]), got
    assert got["wal_age_s"] > 60, (
        "fixture: the on-disk WAL is fresh here, so this test cannot catch "
        "the freshness rule it exists for")


def test_a_replayed_write_that_landed_is_not_written_twice(tmp_path):
    """One write, one row, even when the connection was reported orphaned.

    The replay exists for a transaction that went into a connection whose
    files had moved. But a connection can be reported orphaned while its write
    DID land - the -shm is unlinked under it and the data is in an intact
    -wal - and the replay then inserts the same row a second time, with the
    same values and the same timestamp. Measured on main 12-20: removing only
    solus.db-shm and writing one row left TWO identical rows, which is the
    shape tests/test_e2e.py::test_delegate_worker_file_delivery carries on CI
    (two rows for one send, one timestamp).
    """
    st = Store(str(tmp_path))
    st.file_sent("first.pdf", "/x/first.pdf", task_id=1)
    shm = os.path.join(str(tmp_path), "solus.db-shm")
    assert os.path.exists(shm), "the fixture has no -shm to remove"
    os.unlink(shm)
    st.file_sent("second.pdf", "/x/second.pdf", task_id=1)
    con = sqlite3.connect(
        "file:%s?mode=ro" % os.path.join(str(tmp_path), "solus.db"),
        uri=True, timeout=2)
    try:
        rows = [r[0] for r in con.execute(
            "SELECT name FROM sent_files ORDER BY id").fetchall()]
    finally:
        con.close()
    assert rows == ["first.pdf", "second.pdf"], rows
