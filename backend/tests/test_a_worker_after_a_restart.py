"""Row 118, as the product actually behaves.

The row claims a worker running when the process dies "resumes with its queue
after restart". It does not. store.tasks_interrupted() flips every 'running'
row to 'interrupted' and the boot says so once; nothing is re-run and nothing
is put back in the queue. That is a deliberate shape - a worker mid-send must
not be replayed after a crash - so the row is wrong about the product, and
this pins what is true instead of agreeing with the row.

If the product ever grows a resume, the second assertion here is the one that
will say so.
"""
import asyncio

from test_core import make_app


def _running_task(app, title="Goa PDF"):
    tid = app.store.task_create(title, "b")
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    return tid


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


def test_a_task_left_running_is_parked_and_named_once(tmp_path):
    app, srv = make_app(tmp_path, {})
    try:
        tid = _running_task(app)
        asyncio.run(app._boot_recovery())
        row = app.store.task_get(tid)
        assert row["status"] == "interrupted", row["status"]
        said = _texts(app)
        assert any("Goa PDF" in t for t in said), said
        # nothing was revived: no model call, no tool call, no new task
        assert srv.requests == [], srv.requests
        assert len(app.store.tasks()) == 1
        # announced once, ever - a second boot says nothing new about it
        before = len(_texts(app))
        asyncio.run(app._boot_recovery())
        assert len(_texts(app)) == before, _texts(app)[before:]
    finally:
        srv.stop()
