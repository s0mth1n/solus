"""A write that cannot complete because the disk is full: nothing half
written, the fact held rather than lost, and one line said once.

The failure is injected at the sqlite write with the exact exception a full
filesystem raises, and the file path is exercised for real under a file-size
cap, which the kernel enforces.
"""
import errno
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import diskfull as D
from solus.store import Store


class FakeStore:
    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=""):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


def _full():
    return sqlite3.OperationalError("database or disk is full")


def test_it_recognises_the_failures_a_full_disk_produces():
    assert D.is_full(_full())
    assert D.is_full(OSError(errno.ENOSPC, "No space left on device"))
    assert D.is_full(OSError(errno.EFBIG, "File too large"))
    assert not D.is_full(sqlite3.OperationalError("no such table: nope"))
    assert not D.is_full(ValueError("bad value"))


def test_a_message_that_cannot_be_written_is_held_not_lost(tmp_path):
    data = tmp_path / "data"
    s = Store(str(data))
    try:
        s.add_message("main", "user", "first")
        before = s.db.execute("SELECT count(*) FROM messages").fetchone()[0]

        real = s.db.execute

        def failing(sql, *a, **kw):
            if sql.strip().upper().startswith("INSERT INTO MESSAGES"):
                raise _full()
            return real(sql, *a, **kw)
        s.db.execute = failing
        s.add_message("main", "user", "second")      # must not raise
        # nothing half-written: the row count did not move
        after = real("SELECT count(*) FROM messages").fetchone()[0]
        assert after == before
        # and the message is held
        items = D.held(s)
        assert len(items) == 1
        assert items[0]["kind"] == "message"
        assert items[0]["payload"]["content"] == "second"
    finally:
        s.close()


def test_the_held_writes_go_back_when_there_is_room(tmp_path):
    data = tmp_path / "data"
    s = Store(str(data))
    try:
        real = s.db.execute

        def failing(sql, *a, **kw):
            if sql.strip().upper().startswith("INSERT INTO MESSAGES"):
                raise _full()
            return real(sql, *a, **kw)
        s.db.execute = failing
        s.add_message("main", "user", "held one")
        s.add_message("main", "user", "held two")
        s.db.execute = real
        out = D.drain(s, lambda kind, payload: s.add_message(
            payload["session"], payload["role"], payload["content"]))
        assert out["written"] == 2 and out["left"] == 0
        rows = [r[0] for r in real(
            "SELECT content FROM messages ORDER BY id").fetchall()]
        assert rows == ["held one", "held two"]
        assert D.active(s) is False
    finally:
        s.close()


def test_it_says_one_line_once_per_episode():
    st = FakeStore()
    assert D.line(st) == ""
    assert D.say_once(st) == ""
    D.spill(st, "message", {"content": "x"})
    first = D.say_once(st)
    assert first.startswith("disk: writes are failing for space")
    assert "1 message is held" in first
    assert D.say_once(st) == ""            # same episode, not again
    D.spill(st, "fact", {"text": "y"})
    assert D.say_once(st) == ""            # still the same episode
    assert "1 fact, 1 message" in D.line(st)   # sorted, so stable


def test_the_spill_is_bounded():
    st = FakeStore()
    for i in range(D.MAX_SPILL + 25):
        D.spill(st, "message", {"content": str(i)})
    items = D.held(st)
    assert len(items) == D.MAX_SPILL
    assert items[-1]["payload"]["content"] == str(D.MAX_SPILL + 24)


def test_a_file_write_is_all_or_nothing(tmp_path):
    p = str(tmp_path / "out.txt")
    assert D.write_file(p, b"first") is True
    # a real failure: the file-size cap makes the write itself fail
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (8, hard))
        ok = D.write_file(p, b"x" * 4096)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    assert ok is False
    # the old file is intact, not half of a new one
    assert open(p, "rb").read() == b"first"
    assert not os.path.exists(p + ".part")


def test_the_watch_reports_failing_writes(tmp_path):
    from solus import watch as W

    data = tmp_path / "data"
    s = Store(str(data))
    try:
        D.spill(s, "message", {"content": "x"})

        class C:
            data_dir = str(data)
            app_api = True
            app_port = 9
            telegram_enabled = False
            quiet_start = 23
            quiet_end = 7
            disk_warn_percent = 99
            mem_pause_percent = 99
            mem_resume_percent = 70

        w = W.Watcher(s, C(), None, probe_app=lambda: True)
        w.llm = None
        sig = w.signals()["disk"]
        assert sig["ok"] is False
        assert "writes are failing" in sig["detail"]
    finally:
        s.close()
