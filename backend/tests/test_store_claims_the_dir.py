"""One writer per data directory, and the reader that must still get in.

The service has taken data_dir/solus.lock with flock since early on and it did
not stop a root-side loop from opening the same database read-write every five
to ten seconds, replacing the WAL under the running service and leaving three
orphan WALs with nothing said. A lock only binds the code that takes it, and
the only code taking it was `solus` itself. The claim lives on the Store now,
so every writer passes it (main 12-19).
"""
import errno
import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import dirlock
from stick.store import Store

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _child(code, timeout=30):
    return subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, %r)\n" % _HERE + code],
        capture_output=True, text=True, timeout=timeout)


def test_two_stores_in_one_process_both_work(tmp_path):
    """flock is per open file description, so two Stores in one process would
    conflict on separate fds. The registry is what makes the suite - and the
    app, which opens a second Store after a close - work at all."""
    a = Store(str(tmp_path))
    try:
        b = Store(str(tmp_path))
        try:
            a.remember("fact", "the first store wrote this")
            b.remember("fact", "the second store wrote this")
            assert a.recall("first store"), "the first store cannot read"
            assert b.recall("second store"), "the second store cannot read"
        finally:
            b.close()
        # closing the second must not drop the first's claim
        assert dirlock.state(str(tmp_path)) == "held"
        a.remember("fact", "the first store still works")
        assert a.recall("still works")
    finally:
        a.close()
    assert dirlock.state(str(tmp_path)) == "free"


def test_a_second_process_is_refused_and_the_refusal_names_the_holder(tmp_path):
    holder = Store(str(tmp_path))
    try:
        out = _child(
            "from stick.store import Store\n"
            "Store(%r)\n"
            "print('OPENED')\n" % str(tmp_path))
        assert out.returncode != 0, out.stdout
        text = out.stdout + out.stderr
        assert "another solus process already holds" in text, text
        assert str(os.getpid()) in text, (
            "the refusal does not name the holder's pid: " + text)
        # the refusal must not cost the holder its store: it is still the
        # writer, and it still writes
        holder.remember("fact", "written after the second writer was refused")
        assert holder.recall("after the second writer")
    finally:
        holder.close()


def test_a_reader_in_that_second_process_still_succeeds(tmp_path):
    """The read-only path: health, the doctor, a backup. A shared claim does
    not fight the service's exclusive one, and the read succeeds."""
    holder = Store(str(tmp_path))
    try:
        holder.remember("fact", "the backup should be able to read this")
        db = os.path.join(str(tmp_path), "solus.db")
        out = _child(
            "import sqlite3\n"
            "from solus import dirlock\n"
            "tok = dirlock.claim(%r, exclusive=False)\n"
            "con = sqlite3.connect('file:%s?mode=ro', uri=True)\n"
            "print('ROWS', con.execute('SELECT count(*) FROM memory')"
            ".fetchone()[0])\n"
            "con.close()\n"
            "dirlock.release(tok)\n" % (str(tmp_path), db))
        assert out.returncode == 0, out.stdout + out.stderr
        assert "ROWS 1" in out.stdout, out.stdout + out.stderr
    finally:
        holder.close()


def test_a_killed_holder_does_not_leave_a_store_nobody_can_open(tmp_path):
    """The failure that is worse than any orphan: a crash leaves a lock nobody
    holds and nothing will open. flock is released by the kernel on death, so
    the next open succeeds."""
    proc = subprocess.Popen(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, %r)\n" % _HERE
         + "import time\n"
           "from stick.store import Store\n"
           "st = Store(%r)\n" % str(tmp_path)
         + "print('READY', flush=True)\n"
           "time.sleep(60)\n"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline()
        assert "READY" in line, line + (proc.stderr.read() or "")
        with pytest.raises(dirlock.StoreBusy):
            Store(str(tmp_path))
        proc.kill()                     # SIGKILL: no cleanup of any kind
        proc.wait(timeout=10)
        deadline = time.time() + 10
        opened = None
        while time.time() < deadline:
            try:
                opened = Store(str(tmp_path))
                break
            except dirlock.StoreBusy:
                time.sleep(0.1)
        assert opened is not None, (
            "the store cannot be opened after its holder was killed")
        opened.remember("fact", "written after the holder was killed")
        assert opened.recall("after the holder")
        opened.close()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_a_filesystem_that_cannot_lock_still_opens_and_says_so(tmp_path,
                                                               monkeypatch):
    """ENOTSUP is the filesystem, not a second process. Refusing to open would
    turn a filesystem limitation into the failure this exists to prevent."""
    def _no_support(fd, op):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(dirlock.fcntl, "flock", _no_support)
    st = Store(str(tmp_path))
    try:
        st.remember("fact", "written on a filesystem that cannot lock")
        assert st.recall("cannot lock")
    finally:
        st.close()
    assert dirlock.state(str(tmp_path)).startswith("unlocked"), \
        dirlock.state(str(tmp_path))


def test_the_state_reads_from_the_file_not_from_this_process(tmp_path):
    """health runs in another process and has to answer for the box, so the
    state is in the lock file, not in this module's registry."""
    assert dirlock.state(str(tmp_path)) == "missing"
    st = Store(str(tmp_path))
    try:
        assert dirlock.state(str(tmp_path)) == "held"
        with open(os.path.join(str(tmp_path), "solus.lock"),
                  encoding="utf-8") as fh:
            assert str(os.getpid()) in fh.read()
    finally:
        st.close()
    assert dirlock.state(str(tmp_path)) == "free"


def test_a_lock_file_that_cannot_be_opened_still_starts(tmp_path):
    """A lock file owned by someone else, or a data dir the service may not
    write: the store must run unlocked and say which, never crash on the lock
    path itself (main 12-19)."""
    if os.geteuid() == 0:
        pytest.skip("root can open anything, so this cannot be shown here")
    lock = tmp_path / "solus.lock"
    lock.write_text("pid 1\n")
    os.chmod(lock, 0o000)
    st = Store(str(tmp_path))
    try:
        st.remember("fact", "written with a lock file it could not open")
        assert st.recall("could not open")
    finally:
        st.close()
        os.chmod(lock, 0o600)
    # the reason cannot be written into a lock file this process may not open,
    # so it is on the store and in the kv - which is where health reads it
    assert st.dir_unlocked, "the store did not record why it is unlocked"
    assert "EACCES" in st.dir_unlocked or "Permission" in st.dir_unlocked, \
        st.dir_unlocked


def test_a_read_only_data_dir_does_not_crash_the_lock_path(tmp_path):
    """The claim itself must survive a data dir it cannot write to: it returns
    an unlocked token naming the errno instead of raising, so whatever fails
    next is the store saying it cannot write, not the lock exploding."""
    d = tmp_path / "ro"
    d.mkdir()
    os.chmod(d, 0o500)                 # read-only, and no lock file in it yet
    try:
        token = dirlock.claim(str(d), exclusive=True)
        assert token["fd"] is None, token
        assert token["unlocked"], token
        dirlock.release(token)
        # and a directory that cannot even be created: the lock path must not
        # be the thing that raises
        token2 = dirlock.claim(str(d / "sub"), exclusive=True)
        assert token2["fd"] is None and token2["unlocked"], token2
        dirlock.release(token2)
    finally:
        os.chmod(d, 0o700)
