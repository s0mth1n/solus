"""A board over the task rows (12-16, COMPARISON row 77).

The rows existed and there was no board: /tasks answers "what is running" and
/history lists recent work, so a task that stopped at 17:02 and one that
finished at 18:20 read the same in a flat list.

These tests hold the three things a board can get wrong quietly: putting a row
in the wrong column, letting "done" grow into every task ever finished, and
rendering an empty column as if the column did not exist.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import kanban
from stick.store import Store
from test_core import make_app, run


def _store(tmp_path):
    return Store(str(tmp_path))


def _finish(st, tid, status, when):
    st.db.execute("UPDATE tasks SET status=?, finished=? WHERE id=?",
                  (status, when, tid))
    st.db.commit()


def test_every_status_lands_in_one_column(tmp_path):
    st = _store(tmp_path)
    now = time.time()
    run_id = st.task_create("goa pdf", "b")
    queued = st.task_create("compare plans", "b")
    done = st.task_create("invoices", "b")
    failed = st.task_create("old build", "b")
    cancelled = st.task_create("dropped idea", "b")
    st.db.execute("UPDATE tasks SET status='queued' WHERE id=?", (queued,))
    st.db.commit()
    _finish(st, done, "done", now - 60)
    _finish(st, failed, "failed", now - 120)
    _finish(st, cancelled, "cancelled", now - 180)

    view = kanban.board(st, now=now)
    ids = {k: [r["id"] for r in v] for k, v in view["columns"].items()}
    assert ids["running"] == [run_id]
    assert ids["queued"] == [queued]
    assert ids["done"] == [done]
    assert sorted(ids["stopped"]) == sorted([failed, cancelled])
    assert view["counts"] == {"running": 1, "queued": 1, "done": 1,
                              "stopped": 2}


def test_done_does_not_grow_into_every_task_ever_finished(tmp_path):
    st = _store(tmp_path)
    now = time.time()
    old = st.task_create("last week", "b")
    fresh = st.task_create("this morning", "b")
    _finish(st, old, "done", now - 7 * 86400)
    _finish(st, fresh, "done", now - 3600)
    view = kanban.board(st, now=now, hours=24)
    assert [r["id"] for r in view["columns"]["done"]] == [fresh]
    # the window is stated in the render, not left to the reader
    assert "last 24h" in kanban.render(view)


def test_a_running_task_is_shown_however_old_it_is(tmp_path):
    """A task running for two days is the reason to look at a board."""
    st = _store(tmp_path)
    now = time.time()
    tid = st.task_create("stuck", "b")
    st.db.execute("UPDATE tasks SET created=? WHERE id=?",
                  (now - 2 * 86400, tid))
    st.db.commit()
    view = kanban.board(st, now=now, hours=1)
    assert [r["id"] for r in view["columns"]["running"]] == [tid]


def test_an_empty_column_says_none_rather_than_disappearing(tmp_path):
    st = _store(tmp_path)
    view = kanban.board(st)
    text = kanban.render(view)
    for _key, name in kanban.COLUMNS:
        assert f"{name} (0)" in text, text
        assert "none" in text
    assert text.startswith("Board: nothing in it"), text


def test_the_board_is_the_command_a_person_reads(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        done = app.store.task_create("compare the plans", "b")
        app.store.db.execute(
            "UPDATE tasks SET status='done', finished=? WHERE id=?",
            (time.time() - 60, done))
        app.store.db.commit()
        run(app._command("/board", {"message_id": 1}))
        said = [b for k, b in app.tg.sent if k == "text"][-1]
        assert "Board:" in said and "compare the plans" in said, said
        assert "Done (1)" in said, said
    finally:
        srv.stop()


def test_the_board_never_writes_a_task_row(tmp_path):
    """A view that changed what it shows would be a second scheduler."""
    st = _store(tmp_path)
    tid = st.task_create("goa pdf", "b")
    before = [dict(r) for r in st.db.execute(
        "SELECT * FROM tasks ORDER BY id").fetchall()]
    kanban.board(st)
    after = [dict(r) for r in st.db.execute(
        "SELECT * FROM tasks ORDER BY id").fetchall()]
    assert before == after
    assert after[0]["id"] == tid
