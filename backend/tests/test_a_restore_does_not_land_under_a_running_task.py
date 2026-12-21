"""A restore stops the work that would write underneath it.

Measured on main 4eb2567b: with a writer going every 5ms, /restore answered
"Restored ...: 2 facts" while 26 rows the writer had made after the copy was
taken were sitting inside the restored database. So the sentence "restoring
puts a copy back over everything written since it was taken" was false, and
the count he was told was stale as he read it - the worst kind of quiet,
because he asked for the restore and would have no reason to look again.

Two writers to one database is indefensible at the one moment the database
is being replaced, so the running work is stopped first and the reply says
so rather than leaving a silent casualty behind.
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402
from solus import migrations  # noqa: E402


def said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def take_copy(app):
    data = str(app.cfg.data_dir)
    path = migrations.backup(os.path.join(data, "solus.db"), data,
                             "tasks.ack_sent")
    return os.path.basename(path)


def test_a_restore_stops_the_work_that_would_write_under_it(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        name = take_copy(app)
        tid = app.store.task_create("a job that keeps writing", "b")
        app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                             (tid,))
        app.store.db.commit()

        async def flow():
            async def worker():
                i = 0
                while True:
                    app.store.remember("fact", f"worker wrote this {i}")
                    i += 1
                    await asyncio.sleep(0.005)
            t = asyncio.create_task(worker())
            app.workers[tid] = t
            await asyncio.sleep(0.05)
            # THE KEPT HANDLER, NOT THE PLAIN DOOR (F, 12-21): the plain
            # door for a restore is a card, and the name carries a 14-digit
            # stamp that the memory floor can refuse as a card number (#478).
            await app._command(f"/restore {name}", {"message_id": 1})
            at_restore = app.store.db.execute(
                "SELECT count(*) FROM memory WHERE text LIKE "
                "'worker wrote this%'").fetchone()[0]
            await asyncio.sleep(0.05)
            later = app.store.db.execute(
                "SELECT count(*) FROM memory WHERE text LIKE "
                "'worker wrote this%'").fetchone()[0]
            return at_restore, later, t
        at_restore, later, t = run(flow())
        line = said(app)[-1]
        row = app.store.task_get(tid)
    finally:
        srv.stop()
        # a stop marks the task's scope so an in-flight tool call cannot
        # start a command afterwards; a real task start clears it, and this
        # test fabricates the id instead of starting one, so clear it here
        from solus import shellrun
        shellrun.revive_scope(f"task:{tid}")
    # nothing the worker wrote survives the restore, and it does not write
    # again after it
    assert at_restore == 0, line
    assert later == 0, line
    assert t.done(), "the task that was writing is still going"
    # the row itself comes from the copy, which predates the task, so it is
    # gone - what matters is that it is not left saying "running"
    assert row is None or row["status"] != "running", row
    # and he is told, by name, instead of finding out later
    assert "a job that keeps writing" in line, line
    assert "I stopped" in line, line
    assert "not in the copy" in line, line
