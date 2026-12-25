"""Are the backups any good? A backup nobody has restored is a hope, so this
opens the newest snapshot in a temp dir with a real sqlite connection and
says what is in it.
"""
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import backupcheck as B
from stick.store import Store


class Store_:
    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=""):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


def _live(tmp_path, messages=5, facts=3):
    """A real store with rows, which the backup is taken from."""
    data = tmp_path / "data"
    os.makedirs(data / "backups")
    s = Store(str(data))
    try:
        for i in range(messages):
            s.add_message("main", "user", f"message {i}")
        for i in range(facts):
            s.remember("fact", "confirmed", f"fact {i}", source="chat",
                       trust="owner")
    finally:
        s.close()
    return str(data)


def _backup(data, *, age_days=1, name=None, truncate=0):
    """A snapshot taken the way the weekly job takes it.

    THE NAME CARRIES THE AGE (12-24). The check reads a backup's age from the
    stamp in its name, and the default name was a fixed 20261216-000000: a
    "fresh" backup turned 8 days old on 12-24 and two tests failed from that
    day on (main CI). The default name is now stamped age_days ago."""
    if name is None:
        stamp = time.strftime("%Y%m%d-%H%M%S",
                              time.localtime(time.time() - age_days * 86400))
        name = f"stick-{stamp}.db"
    live = os.path.join(data, "stick.db")
    dst = os.path.join(data, "backups", name)
    src = sqlite3.connect(live)
    try:
        out = sqlite3.connect(dst)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    if truncate:
        size = os.path.getsize(dst)
        with open(dst, "r+b") as f:
            f.truncate(max(0, size - truncate))
    when = time.time() - age_days * 86400
    os.utime(dst, (when, when))
    return dst


def test_a_real_snapshot_restores_and_says_what_is_in_it(tmp_path):
    data = _live(tmp_path)
    # a day old by its own name as well as by its mtime: the name is the
    # app's own record of when it took the copy, so the two must agree
    day = time.strftime("%Y%m%d-%H%M%S",
                        time.localtime(time.time() - 86400))
    _backup(data, age_days=1, name=f"stick-{day}.db")
    r = B.verify(data)
    assert r["ok"] is True
    assert r["rows"]["messages"] == 5
    assert r["rows"]["memory"] >= 1
    assert r["rows"]["schema"] >= 1
    assert r["age_days"] >= 0.9
    line = B.line(r)
    assert line.startswith("backup: newest stick-")
    # NOTHING WAS RESTORED, SO THE LINE DOES NOT SAY IT WAS (12-19): the
    # snapshot is opened read-only and its own integrity check is asked.
    assert "opens and passes its own integrity check" in line
    assert "restores" not in line
    assert "5 messages" in line and "facts" in line
    assert "\n" not in line


def test_the_live_data_is_not_touched_by_a_check(tmp_path):
    data = _live(tmp_path)
    _backup(data)
    before = os.path.getsize(os.path.join(data, "stick.db"))
    B.verify(data)
    assert os.path.getsize(os.path.join(data, "stick.db")) == before
    # and nothing new is left behind in the data dir
    assert not any(f.startswith("restored") or f.startswith("stick-backup")
                   for f in os.listdir(data))


def test_a_truncated_snapshot_is_caught(tmp_path):
    data = _live(tmp_path)
    snap = _backup(data)
    half = os.path.getsize(snap) // 2
    with open(snap, "r+b") as f:
        f.truncate(half)
    r = B.verify(data)
    assert r["ok"] is False
    assert r["error"]
    line = B.line(r)
    assert "does not restore" in line
    assert r["error"][:20] in line


def test_no_backup_at_all_says_so(tmp_path):
    data = _live(tmp_path)
    r = B.verify(data)
    assert r["ok"] is False
    assert "no backup has been taken yet" in r["error"]
    assert "none has been taken yet" in B.line(r)


def test_a_late_backup_is_worth_a_line(tmp_path):
    data = _live(tmp_path)
    young = _backup(data, age_days=1)
    fresh = B.verify(data)
    assert B.late(fresh) is False
    old = _backup(data, age_days=10)
    r = B.verify(data, old)
    assert r["ok"] is True
    assert B.late(r) is True
    # newest wins when nothing is named
    assert B.newest(data).endswith(os.path.basename(young))


def test_the_boot_line_is_said_once_a_day(tmp_path):
    data = _live(tmp_path)
    old = time.strftime("%Y%m%d-%H%M%S",
                        time.localtime(time.time() - 10 * 86400))
    _backup(data, age_days=10, name=f"stick-{old}.db")
    store = Store_()
    first = B.boot_line(store, data)
    assert first.startswith("backup: newest")
    assert B.boot_line(store, data) == ""      # same day, not again


def test_a_fresh_backup_means_no_boot_line(tmp_path):
    data = _live(tmp_path)
    _backup(data, age_days=0)
    assert B.boot_line(Store_(), data) == ""


def test_memory_files_belonging_to_the_snapshot_are_counted(tmp_path):
    data = _live(tmp_path)
    snap = _backup(data)
    stem = os.path.basename(snap)[len("stick-"):-len(".db")]
    with open(os.path.join(data, "backups", f"{stem}-MEMORY.md"), "w") as f:
        f.write("memory")
    r = B.verify(data)
    assert r["ok"] is True
    assert r["memory_files"] == 1
    assert "1 memory files" in B.line(r)


def test_a_copy_taken_before_a_migration_is_a_restore_point(tmp_path):
    """A migration's own pre-flight copy is a copy of his database, and it is
    the one he needs when a migration is what went wrong."""
    data = _live(tmp_path)
    _backup(data, name="pre-migration-tasks.ack_sent-20261216-000000.db")
    points = B.restore_points(data)
    assert len(points) == 1, points
    assert points[0]["kind"] == "pre-migration"
    assert points[0]["tag"] == "tasks.ack_sent"
    r = B.verify(data)
    assert r["ok"] is True
    assert r["kind"] == "pre-migration"
    assert r["rows"]["messages"] == 5
    line = B.line(r)
    assert "pre-migration copy" in line, line
    assert "tasks.ack_sent" in line, line
    assert "opens and passes its own integrity check" in line, line
    assert "restores" not in line, line
    assert "none has been taken yet" not in line, line


def test_the_newest_copy_wins_across_both_kinds(tmp_path):
    data = _live(tmp_path)
    _backup(data, name="stick-20261210-000000.db")
    _backup(data, name="pre-migration-tasks.ack_sent-20261216-000000.db")
    assert B.newest(data).endswith("pre-migration-tasks.ack_sent-"
                                   "20261216-000000.db")
    _backup(data, name="stick-20261218-000000.db")
    assert B.newest(data).endswith("stick-20261218-000000.db")


def test_a_copy_taken_before_a_migration_that_will_not_open_says_so(
        tmp_path):
    data = _live(tmp_path)
    pre = _backup(data, name="pre-migration-tasks.ack_sent-20261216-000000.db",
                  truncate=4096)
    r = B.verify(data)
    assert r["ok"] is False
    assert r["kind"] == "pre-migration"
    line = B.line(r)
    assert "does not restore" in line, line
    assert os.path.basename(str(pre)) in line, line


def test_checking_a_copy_does_not_change_it(tmp_path):
    """Read where it lies, read-only: same bytes, same mtime afterwards."""
    import hashlib
    data = _live(tmp_path)
    snap = str(_backup(data))
    before = hashlib.sha256(open(snap, "rb").read()).hexdigest()
    mtime = os.path.getmtime(snap)
    r = B.verify(data)
    assert r["ok"] is True
    after = hashlib.sha256(open(snap, "rb").read()).hexdigest()
    assert after == before
    assert os.path.getmtime(snap) == mtime


def test_a_copy_being_written_is_not_reported_as_damaged(tmp_path):
    """Being written and being damaged are different facts, and only one of
    them is worth worrying about."""
    data = _live(tmp_path)
    snap = str(_backup(data))
    other = sqlite3.connect(snap)
    try:
        # a rollback journal plus an exclusive lock is a writer holding the
        # copy, which is the state the reader has to tell apart from damage
        other.execute("PRAGMA journal_mode=DELETE")
        other.execute("BEGIN EXCLUSIVE")
        other.execute("CREATE TABLE IF NOT EXISTS mid_write (x)")
        r = B.verify(data)
    finally:
        other.rollback()
        other.close()
    assert r["ok"] is False
    assert "being written" in r["error"], r["error"]
    assert "malformed" not in r["error"].lower(), r["error"]
    assert "does not restore" in B.line(r)


def test_a_copy_the_app_may_not_read_is_not_called_damaged(tmp_path):
    """The false sentence he was actually sent (12-17).

    The deploy writes its pre-migration copy as root, 0600, and the app runs
    as stick. sqlite answers "unable to open database file", which is a fact
    about this process, not about the backup: the file is a good copy. The
    line must name the permission and the thing to fix, and must not tell him
    his copy will not open.
    """
    if os.geteuid() == 0:
        pytest.skip("root can read a 0600 file; the branch cannot be reached")
    data = _live(tmp_path)
    pre = _backup(data, name="pre-migration-v5-20261217-060655.db")
    os.chmod(pre, 0o000)
    try:
        r = B.verify(data)
        line = B.line(r)
    finally:
        os.chmod(pre, 0o600)
    assert r["ok"] is False
    assert "not readable by the account the app runs as" in r["error"], r
    assert "ownership" in r["error"], r
    assert "will not open" not in r["error"], r
    assert "unable to open database file" not in line, line
    assert "owned by uid" in line and "mode 0" in line, line


def test_a_pre_migration_copy_is_written_for_the_app_to_own(tmp_path,
                                                           monkeypatch):
    """The other half: a copy the app cannot read is not a way back, because
    store._restore_backup opens it in the app's own process. The writer hands
    it to whoever owns the data dir, so the check and the restore both work.

    THE UMASK IS STATED HERE, NOT INHERITED (12-18). The writer hands a copy
    over only when the copy needs it: a different owner, or a mode other than
    0600. So this test has to say which shape it is testing, and it used to
    inherit the process umask instead. The sweep found what that cost: run
    after any file that builds an app, this test failed - stick/agent.py's
    app turn calls privatefs.harden(), which sets the WHOLE PROCESS umask to
    077, so the copy came out 0600 already, the writer skipped the hand-off
    because there was nothing to hand over, and the assertion on the call
    failed while the backup itself was exactly right. Alone, umask 022 left
    the copy 0644 and the writer fixed it. Both shapes must end owned by the
    data dir's owner with mode 0600, which is what the restore depends on, so
    that is asserted directly as well as the hand-off itself.
    """
    from stick import migrations
    data = _live(tmp_path)
    db = os.path.join(str(data), "stick.db")
    seen = []
    real = os.chown
    monkeypatch.setattr(migrations.os, "chown",
                        lambda p, u, g: (seen.append((str(p), u, g)),
                                         real(p, u, g))[1])
    # a copy left behind by the old writer, owned by someone else
    stale = os.path.join(str(data), "backups", "stick-20261216-000000.db")
    open(stale, "wb").close()
    os.chmod(stale, 0o644)
    # a writer whose umask leaves the new copy group-readable: the shape that
    # makes the hand-off necessary, said here rather than inherited from
    # whatever ran before this file
    was = os.umask(0o022)
    try:
        dst = migrations.backup(db, str(data), "v5")
    finally:
        os.umask(was)
    assert dst, "no copy was made"
    owner = os.stat(str(data))
    handed = [p for p, _u, _g in seen]
    assert dst in handed, "the new copy was left owned by whoever wrote it"
    assert stale in handed, "the copy already there was left unreadable"
    for _p, u, g in seen:
        assert u == owner.st_uid and g == owner.st_gid, seen
    # and the outcome itself, which is what the restore reads
    st = os.stat(dst)
    assert (st.st_uid, st.st_gid) == (owner.st_uid, owner.st_gid), st
    assert (st.st_mode & 0o777) == 0o600, oct(st.st_mode & 0o777)
    assert oct(os.stat(dst).st_mode & 0o777) == "0o600"


def test_an_unreadable_store_is_not_renamed_as_corrupt(tmp_path):
    """The same shape as the backup sentence, one step worse.

    sqlite answers "unable to open database file" for a permission too, and
    Store's corrupt branch used to take any non-"ok" answer as a verdict on
    the file: a store this account could not read would be renamed aside and
    the app would come up on an empty one. A file that cannot be read is not
    a file that was judged.
    """
    if os.geteuid() == 0:
        pytest.skip("root can read a 0600 file; the branch cannot be reached")
    data = tmp_path / "data"
    os.makedirs(data)
    db = data / "stick.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE t (x)")
    con.commit()
    con.close()
    os.chmod(db, 0o000)
    try:
        with pytest.raises(Exception):
            Store(str(data))
        assert not list(data.glob("stick.db.corrupt-*")), \
            "a store that could not be read was renamed as corrupt"
    finally:
        os.chmod(db, 0o600)
