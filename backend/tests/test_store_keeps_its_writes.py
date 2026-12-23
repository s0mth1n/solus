"""A write must not be reported as saved when it went into a file nobody else
can see.

Live 12-18 on his box, 06:55 IST: health said the agent's descriptors pointed
at /var/lib/stick/data/stick.db-shm (deleted) and stick.db-wal (deleted) and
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

from stick.store import Store


def _unlink_sides(data_dir):
    """The event: the live -wal and -shm are removed under the connection."""
    gone = []
    for suf in ("-wal", "-shm"):
        p = os.path.join(str(data_dir), "stick.db" + suf)
        if os.path.exists(p):
            os.unlink(p)
            gone.append(p)
    return gone


def _read(db_dir, key):
    """What any other process sees: a read-only connection, as health uses."""
    con = sqlite3.connect(
        "file:%s?mode=ro" % os.path.join(str(db_dir), "stick.db"),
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


def test_a_detection_with_an_empty_wal_is_still_recorded(tmp_path):
    """THE CASE NOBODY HAD PINNED (12-18).

    A checkpoint leaves the WAL at zero bytes, so a detection can have nothing
    to keep. The incident still happened and still has to be written down: on
    the live box there were four detections, no orphans directory and no
    record at all, and from the outside it was impossible to say whether the
    store had decided there was nothing to say. No directory is correct here.
    No record is not.
    """
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    st.wal_checkpoint("TRUNCATE")
    wal = os.path.join(str(tmp_path), "stick.db-wal")
    assert os.path.getsize(wal) == 0, "the fixture left frames in the WAL"

    _unlink_sides(tmp_path)
    assert st.orphaned(), "the fixture did not orphan the store"
    res = st.reopen("its files were replaced under it")

    assert res["ok"], res
    # THE RECORD FIRST: it is the thing that was missing on the box, and it is
    # what this test exists for
    events = [e.get("event") for e in _log(tmp_path)]
    assert "store_orphan_recorded" in events, (
        "a detection with nothing to keep left no line: %r" % (events,))
    rec = _read(tmp_path, "store_orphan_last")
    assert rec, "a detection with an empty WAL left no record of itself"
    # and the directory is the one thing that may legitimately be absent
    assert (res.get("kept") or {}).get("bytes") == 0, res
    assert not os.path.isdir(os.path.join(str(tmp_path), "orphans")), (
        "a directory was created for a WAL that held nothing")
    got = json.loads(rec)
    assert got.get("reopened") is True, got
    assert (got.get("kept") or {}).get("bytes") == 0, got
    assert any(t.endswith("-wal") for t in got.get("targets") or []), got


def test_a_reunlink_inside_the_record_cannot_nest_the_reconnect(tmp_path,
                                                              monkeypatch):
    """The loop's path calls reopen() directly, so the incident was written
    with no recovery in flight. A re-unlink inside that write sent the commit
    back through the settle path and into another reopen: one nesting per
    re-unlink, which is unreachable at the box's 25 minute rhythm and
    reachable by anything unlinking in a tight loop.
    """
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    calls = []
    real_reopen = Store.reopen

    def counting(self, why=""):
        calls.append(why)
        return real_reopen(self, why)

    monkeypatch.setattr(Store, "reopen", counting)
    real_log = Store._log_line
    fired = {"done": False}

    def log(self, event, **fields):
        if event == "store_reopened" and not fired["done"]:
            fired["done"] = True
            _unlink_sides(tmp_path)      # the files go again, mid-record
        return real_log(self, event, **fields)

    monkeypatch.setattr(Store, "_log_line", log)
    _unlink_sides(tmp_path)
    res = st.reopen("its files were replaced under it")

    assert res["ok"], res
    assert len(calls) == 1, (
        "a re-unlink inside the incident record nested the reconnect: %d "
        "reconnects for one detection" % len(calls))
    # and the store heals on the next write rather than staying dead
    st.kv_set("marker", "after")
    assert _read(tmp_path, "marker") == "after"


def test_a_reconnect_that_fails_leaves_the_store_able_to_try_again(tmp_path,
                                                                  monkeypatch):
    """A failed reconnect must not turn the fault into a dead end.

    _reopen used to close the old handle and only then connect. When the
    connect failed, the store was left pointing at a closed connection: every
    later write raised "Cannot operate on a closed database", the settle path
    never ran again, and nothing retried the reconnect until a restart. Now the
    new handle is opened first, so a failure leaves the old one in place and
    the next write finds the orphan and tries again.
    """
    import pytest
    import stick.store as sm

    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)

    real = sm.sqlite3.connect
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("unable to open database file")
        return real(*a, **k)

    monkeypatch.setattr(sm.sqlite3, "connect", flaky)
    with pytest.raises(sm.StoreOrphaned):
        st.kv_set("marker", "during")       # the write that cannot reconnect
    monkeypatch.setattr(sm.sqlite3, "connect", real)

    st.kv_set("marker", "after")            # must reconnect, not hit a closed
    assert _read(tmp_path, "marker") == "after"   # handle


def test_taking_a_corrupt_store_aside_is_written_down(tmp_path):
    """The one path in the app that removes the -wal and -shm by name.

    It moves the database and both sides to *.corrupt-<stamp> before it starts
    clean, and it used to leave no line in log.jsonl: the only trace was the
    boot sentence to him. That made it impossible to rule in or out from the
    journal, which is where anyone investigating this fault looks first.
    """
    (tmp_path / "stick.db").write_bytes(b"this is not a database\n" * 200)
    st = Store(str(tmp_path))
    try:
        events = _log(tmp_path)
        line = [e for e in events
                if e.get("event") == "store_corruption_set_aside"]
        assert line, (
            "the store set a database aside and left no line saying so: %r"
            % ([e.get("event") for e in events],))
        got = line[0]
        # WHAT A PERSON NEEDS AT 3AM: which file, moved where, why it thought
        # it was corrupt, what came back, and whether anything was lost
        assert got.get("aside"), got
        assert [m for m in got.get("moved") or [] if m.endswith("stick.db")], \
            got
        assert got.get("why"), got
        assert got.get("reopened_with"), got
        left = [p.name for p in tmp_path.iterdir() if ".corrupt-" in p.name]
        assert left, "no copy of the damaged file was left beside the store"
        assert st.recovered_from, st.recovered_from
    finally:
        st.close()


def test_a_store_it_cannot_check_is_not_taken_aside(tmp_path, monkeypatch):
    """A check that cannot look is not a check that found something.

    The branch asked "does sqlite complain", and every complaint that was not
    "ok" counted as corruption: a disk I/O error on the way to the integrity
    check renamed a store aside and replaced it with an empty one. Now that
    answer is "unknown", and unknown refuses to touch the data.
    """
    import pytest
    import stick.store as sm

    (tmp_path / "stick.db").write_bytes(b"this is not a database\n" * 200)
    real = sm.sqlite3.connect

    def io_error(*a, **k):
        raise sm.sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(sm.sqlite3, "connect", io_error)
    with pytest.raises(Exception):
        Store(str(tmp_path))
    monkeypatch.setattr(sm.sqlite3, "connect", real)

    assert (tmp_path / "stick.db").exists(), (
        "the store was renamed aside on a check it could not make")
    left = [p.name for p in tmp_path.iterdir() if ".corrupt-" in p.name]
    assert not left, (
        "a store that could not be checked was moved aside as if it were "
        "corrupt: %r" % (left,))


def test_the_loop_detecting_first_still_leaves_a_record(tmp_path):
    """THE LOOP RUNS WHETHER OR NOT ANYTHING IS WRITTEN.

    On the live box the unlink happened while the store was idle, so the alive
    loop found it on its twenty-second pass and the write path never saw it.
    That path calls reopen() with no transaction to replay. The record must
    still be written: it is the only trace a live detection leaves that health
    and the doctor can read, and a detection that leaves no trace is the
    silence this whole file is about.
    """
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")        # something for the WAL to hold
    _unlink_sides(tmp_path)
    assert st.orphaned(), "the fixture did not orphan the store"

    # exactly what the alive loop does, with no write in between
    res = st.reopen("its files were replaced under it")

    assert res["ok"], res
    events = [e.get("event") for e in _log(tmp_path)]
    assert "store_orphan_recorded" in events, (
        "the loop's detection left no line: %r" % (events,))
    rec = _read(tmp_path, "store_orphan_last")
    assert rec, "a detection by the loop left no record of itself"
    got = json.loads(rec)
    assert any(t.endswith("-wal") for t in got.get("targets") or []), got
    assert got.get("reopened") is True, got


def test_the_loop_detecting_first_still_keeps_the_bytes(tmp_path):
    """THE KEEP STEP HAS TO RUN BEFORE THE OLD HANDLE IS CLOSED.

    The frames in the WAL nobody can see are the only copy of what was written
    since the last checkpoint, and closing the old handle is what makes them
    unreachable. If the keep ran after the close, an idle store would lose them
    every time the loop found the fault first - which, on this box, is the
    common case.
    """
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    st.kv_set("marker2", "before2")
    _unlink_sides(tmp_path)
    assert st.orphaned(), "the fixture did not orphan the store"

    res = st.reopen("its files were replaced under it")

    kept = res.get("kept") or {}
    assert kept.get("bytes", 0) > 0, (
        "the WAL the loop found held frames and none were kept, so the only "
        "copy of them is gone")
    assert os.path.exists(kept["path"]), kept
    magic = _wal_bytes(kept["path"])
    assert magic in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"), (
        "the kept file is not a SQLite WAL (magic %r)" % (magic,))
    rec = json.loads(_read(tmp_path, "store_orphan_last"))
    assert rec["kept"]["bytes"] == kept["bytes"], rec


def _record(tmp_path):
    raw = _read(tmp_path, "store_orphan_last")
    return json.loads(raw) if raw else {}


def test_an_empty_wal_says_there_was_nothing_to_keep(tmp_path):
    """kept_bytes 0 used to mean three different things. This is the healthy
    one: the WAL held nothing, so there was nothing to keep, and the record
    says so in words a person can act on."""
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    st.wal_checkpoint("TRUNCATE")
    _unlink_sides(tmp_path)
    res = st.reopen("its files were replaced under it")

    kept = res["kept"]
    assert kept["bytes"] == 0, kept
    assert kept["why"] == "empty", kept
    assert "empty" in kept["words"], kept
    rec = _record(tmp_path)
    assert rec["kept"]["why"] == "empty", rec
    assert rec["kept"]["words"] == kept["words"], rec


def test_a_keep_that_could_not_be_written_says_so(tmp_path):
    """The WAL held frames and they could not be written beside the store:
    the one case where bytes are lost while the process was still able to read
    them, so it has to be the loudest of the three."""
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    # the orphans path exists and is not a directory: makedirs cannot win
    (tmp_path / "orphans").write_text("not a directory")
    _unlink_sides(tmp_path)
    res = st.reopen("its files were replaced under it")

    kept = res["kept"]
    assert kept["bytes"] == 0, kept
    assert kept["why"] == "failed", kept
    assert "could not be written" in kept["words"], kept
    rec = _record(tmp_path)
    assert rec["kept"]["why"] == "failed", rec


def test_a_wal_it_can_no_longer_reach_says_so(tmp_path, monkeypatch):
    """The frames may have been there and the descriptor is gone, so nothing
    can be kept and nothing later can bring them back. The state is forced
    here by taking the scan's answer away, because a descriptor cannot be made
    to disappear from outside the process."""
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)
    monkeypatch.setattr(Store, "_orphan_wal_fd", lambda self: "")
    res = st.reopen("its files were replaced under it")

    kept = res["kept"]
    assert kept["bytes"] == 0, kept
    assert kept["why"] == "unreachable", kept
    assert "no longer reach" in kept["words"], kept
    rec = _record(tmp_path)
    assert rec["kept"]["why"] == "unreachable", rec


def test_the_three_reasons_are_three_values(tmp_path):
    """The point of the field: a reader must be able to tell them apart. If
    two collapse into one, this fails on the pair."""
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    st.wal_checkpoint("TRUNCATE")
    _unlink_sides(tmp_path)
    empty = st.reopen("its files were replaced under it")["kept"]
    # unreachable, forced
    _unlink_sides(tmp_path)
    real = Store._orphan_wal_fd
    Store._orphan_wal_fd = lambda self: ""
    try:
        unreachable = st.reopen("its files were replaced under it")["kept"]
    finally:
        Store._orphan_wal_fd = real
    assert empty["why"] != unreachable["why"], (empty, unreachable)
    assert {empty["why"], unreachable["why"]} == {"empty", "unreachable"}, (
        empty, unreachable)


def test_the_kept_wal_is_recorded_beside_it(tmp_path):
    """THE ANNOUNCEMENT CANNOT BE A LATER STEP (12-19). On the box an orphan
    file appeared at 20:14:07 with no line anywhere and store_orphan_last
    unmoved: the copy had happened and the process did not live to record it.
    The record is now written by the code that writes the file, before it
    returns, so an orphan cannot exist without one."""
    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)
    res = st.reopen("its files were replaced under it")

    kept = res["kept"]
    assert kept["bytes"] > 0, kept
    side = kept.get("sidecar")
    assert side and os.path.exists(side), (
        "the kept WAL has no record beside it: if this process died before the "
        "log line, nothing would say the orphan exists")
    rec = json.load(open(side))
    assert rec["bytes"] == kept["bytes"], rec
    assert rec["pid"] == os.getpid(), rec
    assert rec["wal"] == kept["path"], rec


def test_health_names_an_orphan_that_was_never_announced(tmp_path):
    """The file is the evidence, not the record: health reads the directory,
    so an orphan kept by a process that died is still named."""
    from stick import health as H

    d = tmp_path / "data"
    (d / "orphans").mkdir(parents=True)
    orphan = d / "orphans" / "stick.db-wal.20261218-201407-503060"
    orphan.write_bytes(b"\x37\x7f\x06\x82" + b"x" * 4000)

    got = H._orphans(str(d))
    assert got["count"] == 1, got
    assert got["unrecorded"], got
    assert got["unrecorded"][0]["file"] == orphan.name, got
    assert got["bytes"] == 4004, got


def test_health_does_not_call_a_recorded_orphan_unannounced(tmp_path):
    """A keep writes its own sidecar and the store's record, so the healthy
    case must not be reported as a silence."""
    from stick import health as H

    st = Store(str(tmp_path))
    st.kv_set("marker", "before")
    _unlink_sides(tmp_path)
    st.reopen("its files were replaced under it")

    got = H._orphans(str(tmp_path))
    assert got["count"] == 1, got
    assert not got["unrecorded"], got
