"""#282: the agent died with SIGBUS inside the SQLite commit that records the
poll offset. The cause: this process lost its own lock on stick.db-shm.

POSIX locks belong to the process and the file, and closing ANY descriptor of
a file drops every lock the process holds on it. The secret-exposure scan read
every file in the data folder with open() and close(), the live store's -shm
among them, and the WAL checkpoint read the database header the same way. The
-shm lock (SQLite's "DMS" byte) is what tells another process the store is in
use; once it is gone, the next process to open the store takes itself for the
first, truncates the -shm, and this process's next commit writes into a
mapping that no longer has a file behind it: SIGBUS. Measured 12-23 on the
installed app: the lock was held at 6 seconds after boot and gone at 12.

These hold the lock from another process's side, which is the only place it
can be seen."""
import os
import struct
import subprocess
import sys
import textwrap

from stick import doctor
from test_core import make_app

#: SQLite's unix VFS: the dead-man-switch byte sits after the 8 lock bytes
#: that start at offset 120 of the -shm file
DMS = 128

PROBE = textwrap.dedent("""
    import fcntl, os, struct, sys
    fd = os.open(sys.argv[1], os.O_RDWR)
    fl = struct.pack("hhqqi", fcntl.F_WRLCK, 0, int(sys.argv[2]), 1, 0)
    r = fcntl.fcntl(fd, fcntl.F_GETLK, fl)
    t, _w, _s, _l, pid = struct.unpack("hhqqi", r[:struct.calcsize("hhqqi")])
    print(pid if t != fcntl.F_UNLCK else 0)
""")


def _holder(path, offset=DMS):
    out = subprocess.run([sys.executable, "-c", PROBE, path, str(offset)],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return int(out.stdout.strip() or 0)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": []})
    app.store.kv_set("warm", "1")           # a write: the -shm exists
    shm = os.path.join(app.cfg.data_dir, "stick.db-shm")
    assert os.path.exists(shm)
    assert _holder(shm) == os.getpid(), "the lock was not held to begin with"
    return app, srv, shm


def test_the_secret_scan_leaves_the_store_lock_in_place(tmp_path):
    app, srv, shm = _app(tmp_path)
    try:
        doctor.secret_exposure(app.cfg)
        assert _holder(shm) == os.getpid(), (
            "the secret scan dropped this process's lock on stick.db-shm: "
            "another process opening the store would truncate it under us")
    finally:
        srv.stop()


#: the first shared-lock byte of the database file itself (SQLite's
#: SHARED_FIRST, 0x40000000 + 2), held by every open connection
SHARED_FIRST = 0x40000002


def test_the_checkpoint_header_read_leaves_the_lock_in_place(tmp_path):
    app, srv, shm = _app(tmp_path)
    db = os.path.join(app.cfg.data_dir, "stick.db")
    try:
        assert _holder(db, SHARED_FIRST) == os.getpid()
        for _ in range(3):
            app.store.wal_on_disk()
            app.store.wal_checkpoint("PASSIVE")
        assert _holder(db, SHARED_FIRST) == os.getpid(), (
            "reading the header dropped this process's lock on stick.db")
        assert _holder(shm) == os.getpid()
    finally:
        srv.stop()


def test_the_scan_still_finds_a_secret_in_the_store(tmp_path, monkeypatch):
    app, srv, _shm = _app(tmp_path)
    try:
        value = "sk-" + "Zq9" * 8
        monkeypatch.setattr(doctor, "_current_secrets",
                            lambda cfg=None: [("K", value)], raising=False)
        app.store.kv_set("leaked", value)
        hits = doctor._store_hits([("K", value)],
                                  os.path.join(app.cfg.data_dir, "stick.db"))
        assert "kv" in hits, hits
    finally:
        srv.stop()
