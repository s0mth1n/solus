"""When the store cannot save, he is told once - and the code stops claiming.

Live 12-18: a store whose -wal was unlinked kept accepting writes it could not
make durable. The store now raises StoreOrphaned for that, and every caller in
solus/ is wrapped in `except Exception` somewhere above it, so a refusal is
very easy to turn into "carry on". Two things have to hold:

  - the store's own hook reaches him on the StoreOrphaned path, once, and not
    once per failed write;
  - a delivered mark that could not be saved is not reported as saved, and the
    report is not said to him a second time by the sweep in the same process.
"""
import asyncio
import time

import pytest

from solus.store import StoreOrphaned
from test_core import make_app, run

REPORT = "The archive is offline.\nneed_access: the archive login\nSTATUS: BLOCKED"


def _blocked(app, origin_msg=None):
    tid = app.store.task_create("Archive outline", "Outline it",
                                origin_msg=origin_msg)
    app.store.task_finish(tid, "blocked", REPORT, [])
    return tid, {"task_id": tid, "ok": False, "text": REPORT, "files": []}


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_the_store_hook_says_it_once_on_the_orphaned_path(tmp_path):
    """The saying exists for this failure shape: three failures raise, and he
    gets one line, not three."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.store.kv_set("probe", "0")          # a healthy write first
        for suf in ("-wal", "-shm"):            # the event: the files go
            f = str(tmp_path / ("solus.db" + suf))
            if __import__("os").path.exists(f):
                __import__("os").unlink(f)
        app.store.reopen = lambda why: {"ok": False, "err": "the files are gone"}
        async def go():
            raised = 0
            for _ in range(3):
                try:
                    app.store.kv_set("probe", "1")
                except StoreOrphaned:
                    raised += 1
            await asyncio.sleep(0.05)   # the line is spawned, not awaited
            return raised

        raised = run(go())
        assert raised == 3, "the store reported success for a write it lost"
        said = [t for t in _texts(app) if "cannot save" in t]
        assert len(said) == 1, _texts(app)
    finally:
        srv.stop()


def test_a_delivered_mark_that_could_not_be_saved_is_not_reported_as_saved(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid, payload = _blocked(app, origin_msg=41)
        traced = []
        app.trace = lambda ev, **kw: traced.append(ev)

        def refuse(*a, **kw):
            raise StoreOrphaned("the write did not land")

        app.store.task_mark_delivered = refuse
        run(app._deliver(payload))          # the report goes out
        assert "archive is offline" in " ".join(_texts(app)).lower(), app.tg.sent
        assert "delivered_mark_lost" in traced, traced
    finally:
        srv.stop()


def test_the_sweep_does_not_say_it_again_when_only_the_mark_was_lost(
        tmp_path):
    """He was told in this process; only the record is missing. The sweep
    retries the mark and says nothing, so a lost write is not a duplicate."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid, payload = _blocked(app, origin_msg=42)
        real = app.store.task_mark_delivered
        lost = {"on": True}

        def maybe(*a, **kw):
            if lost["on"]:
                raise StoreOrphaned("the write did not land")
            return real(*a, **kw)

        app.store.task_mark_delivered = maybe
        run(app._deliver(payload))
        assert len([t for t in _texts(app) if "archive is offline" in t]) == 1
        lost["on"] = False                  # the store can save again
        app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                             (time.time() - 120, tid))
        app.store.db.commit()
        run(app._delivery_sweep())
        said = [t for t in _texts(app) if "archive is offline" in t]
        assert len(said) == 1, said          # not said twice
        assert app.store.task_get(tid)["delivered"], "the mark was not retried"
    finally:
        srv.stop()


def test_a_delivered_report_is_not_spoken_again_by_the_sweep(tmp_path):
    """The mark is what stops the sweep saying a delivered report twice."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid, payload = _blocked(app, origin_msg=43)
        run(app._deliver(payload))
        app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                             (time.time() - 120, tid))
        app.store.db.commit()
        run(app._delivery_sweep())
        # the control: a finished, never-delivered row in the same shape IS
        # spoken by this sweep, so the quiet one is quiet because of the mark
        other, _ = _blocked(app)
        app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                             (time.time() - 120, other))
        app.store.db.commit()
        run(app._delivery_sweep())
        said = [t for t in _texts(app) if "archive is offline" in t]
        assert len(said) == 2, said          # his report, and the control's
    finally:
        srv.stop()
