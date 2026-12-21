"""A parked job that is resumed is resumed, and he is told so (#290, rules 24
and 08).

Measured on main 9255af73 through app.handle: park a running job ("park it for
now") and the park is honest - one row, cancelled, the brief kept, "Parked
Goa PDF. Say resume when you want it back." Then "resume": the parked entry is
consumed, the brief is delegated again, and a SECOND row appears while the
parked one stays cancelled. So the job he resumed is not the job that runs, and
two rows claim to be it. And the resume itself says nothing: the worker's own
ack, or its failure line minutes later, is the first thing he hears, so a
resume that started long work reads as the app ignoring him (rule 08).

So: the park records the row it parked, the resume reopens THAT row and starts
it again, and the resume answers at once with the line that says what it did.
"""
import asyncio
import json

from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _rows(app):
    return [(r["id"], r["title"], r["status"]) for r in app.store.tasks()]


def _park_a_running_job(app, title="Goa PDF", brief="make the Goa pdf"):
    tid = app.store.task_create(title, brief)
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    return tid


def test_resume_moves_the_parked_row_and_says_it_did(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok then"}]})
    try:
        tid = _park_a_running_job(app)

        async def go():
            await app.handle({"text": "park it for now", "message_id": 11})
            assert _rows(app) == [(tid, "Goa PDF", "cancelled")], _rows(app)
            parked = json.loads(app.store.kv_get("parked_tasks", "[]"))
            assert parked and parked[0]["id"] == tid, parked

            # the probe's own order: park, then status, then resume. Status
            # is right to say nothing is running, and it must not spend the
            # parked entry
            await app.handle({"text": "status", "message_id": 12})
            assert any("Nothing is running" in t for t in _texts(app)), \
                _texts(app)
            assert json.loads(app.store.kv_get("parked_tasks", "[]")), \
                "status spent the parked job"

            await app.handle({"text": "resume", "message_id": 13})
            # the row he parked is the row that runs: one row, same id, and
            # it is not still sitting there cancelled
            rows = _rows(app)
            assert len(rows) == 1, rows
            assert rows[0][0] == tid, rows
            assert rows[0][2] != "cancelled", rows
            # the parked entry is spent, so a second "resume" cannot run it
            # twice
            assert json.loads(app.store.kv_get("parked_tasks", "[]")) == []
            # and the resume answered, at once, in its own words
            said = _texts(app)[2:]
            assert any("back up" in t and "Goa PDF" in t for t in said), said
        run(asyncio.wait_for(go(), 30))
    finally:
        srv.stop()


def test_a_resume_of_an_entry_with_no_row_still_answers(tmp_path):
    """An entry parked before the row was recorded: the old shape, but said.

    There is no row to move, so the brief is delegated as before - the one
    thing that must not happen is the silence: he asked for work back and the
    answer is a line, not the app's attention.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok then"}]})
    try:
        app.store.kv_set("parked_tasks", json.dumps([
            {"title": "Goa PDF", "brief": "make the Goa pdf", "origin": None,
             "ts": 1.0}]))

        async def go():
            await app.handle({"text": "resume", "message_id": 21})
            said = _texts(app)
            assert any("back up" in t and "Goa PDF" in t for t in said), said
            assert json.loads(app.store.kv_get("parked_tasks", "[]")) == []
        run(asyncio.wait_for(go(), 30))
    finally:
        srv.stop()
