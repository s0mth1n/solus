"""Two state writes that failed into pass, and the rows that stopped lying.

#176, the agent half. The store half (a memory stored without its embedding,
a summary log the scrub could not read) landed in #193 with its own trace
names; these two are the rows that mislead: a task left "running" for a task
that never started, and a file list that still named a withheld copy. The
rule is that the failure is named, and the row is made to match what
actually happened.
"""
import asyncio
import json
import pathlib
import sqlite3
import time

import pytest

from test_core import make_app


def _log(app) -> str:
    return pathlib.Path(app.store.data_dir, "log.jsonl").read_text()


class _FlakyDb:
    """The store's connection with its first files-update refused, the way a
    locked row refuses it. Everything else passes straight through."""

    def __init__(self, db, sql_part):
        self._db = db
        self._sql = sql_part
        self.failed = 0

    def execute(self, sql, *a, **kw):
        if self._sql in sql and not self.failed:
            self.failed += 1
            raise sqlite3.OperationalError("database is locked")
        return self._db.execute(sql, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_a_task_that_could_not_start_does_not_stay_running(tmp_path):
    """The staging failure is raised to the caller, and the row used to stay
    "running" for ever: a task he can see that will never move."""
    app, srv = make_app(tmp_path, [])
    try:
        real_finish = app.store.task_finish
        calls = {"n": 0}

        def flaky(task_id, status, result, files, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("database is locked")
            return real_finish(task_id, status, result, files, **kw)

        app.store.task_finish = flaky

        def no_stage(task_id, src, dest, ask=""):
            raise OSError("no such file")
        app._stage_copy = no_stage

        async def go():
            with pytest.raises(Exception):
                await app.delegate(
                    "read the lease", "read it",
                    seed=(str(tmp_path / "missing.txt"), "lease.txt"))
        asyncio.run(go())
        row = app.store.db.execute(
            "SELECT id, status FROM tasks ORDER BY id DESC LIMIT 1").fetchone()
        assert row is not None
        assert row["status"] == "cancelled", row["status"]
        log = _log(app)
        assert "task_stage_finish_failed" in log, log[-600:]
        assert "database is locked" in log, log[-600:]
    finally:
        srv.stop()


def test_a_file_list_that_could_not_be_updated_does_not_keep_the_file(
        tmp_path):
    """The copy is withheld, so a files list that still names it is the app
    showing him a file the task does not have."""
    app, srv = make_app(tmp_path, [])
    try:
        rec = {"src": str(tmp_path / "final.txt"),
               "dst": str(tmp_path / "final-revised.txt")}
        app._edit_rec = lambda tid: rec
        app._withhold_copy = lambda rec_, tid: None

        async def fake_end(res, rec_, text, status):
            return None
        app._say_edit_end = fake_end
        app._audit_edit_result = lambda res: app._EDIT_NOOP[0]
        app.store.db.execute(
            "INSERT INTO tasks(title, brief, status, files, created)"
            " VALUES (?,?,?,?,?)",
            ("t", "b", "running",
             json.dumps([str(rec["dst"])]), time.time()))
        app.store.db.commit()
        tid = app.store.db.execute(
            "SELECT id FROM tasks ORDER BY id DESC LIMIT 1").fetchone()["id"]
        proxy = _FlakyDb(app.store.db, "UPDATE tasks SET files=?")
        app.store.db = proxy
        res = {"task_id": tid, "ok": True, "text": "done",
               "files": [str(rec["dst"])]}
        asyncio.run(app._edit_delivery(res))
        assert proxy.failed == 1
        row = app.store.db.execute(
            "SELECT files FROM tasks WHERE id=?", (tid,)).fetchone()
        assert json.loads(row["files"]) == [], row["files"]
        log = _log(app)
        assert "edit_delivery_files_failed" in log, log[-600:]
        assert "database is locked" in log, log[-600:]
    finally:
        srv.stop()
