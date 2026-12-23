"""A todo is a line he checks off, and promotion is the only way it becomes work (12-16).

The decision this encodes: a todo is not a task. A task row is a worker run -
a brief, a result, files, a delivery row - and a todo that were a task would
take a worker slot and a delivery row and fill the board with rows that never
run. Promotion is one-way and explicit, and a promoted todo keeps its task_id
so it cannot show in the todo list and the board at once.

The migration is the part that could damage data, so it is additive and
nullable: the table is new and every existing row stays valid.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.store import Store


def test_a_todo_is_a_line_and_not_a_task(tmp_path):
    st = Store(str(tmp_path))
    tid = st.todo_add("  book   the   train  ")
    row = st.todo_get(tid)
    assert row["text"] == "book the train"      # whitespace collapsed
    assert row["done"] == 0 and row["task_id"] is None
    # nothing about it is work
    assert st.tasks(10) == []
    assert st.tasks_undelivered(time.time()) == []


def test_an_empty_todo_is_refused(tmp_path):
    st = Store(str(tmp_path))
    for bad in ("", "   ", None):
        try:
            st.todo_add(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} was accepted")


def test_checking_one_off_removes_it_from_the_open_list(tmp_path):
    st = Store(str(tmp_path))
    keep = st.todo_add("keep this")
    drop = st.todo_add("drop this")
    assert st.todo_done(drop) is True
    assert [r["id"] for r in st.todo_list()] == [keep]
    assert {r["id"] for r in st.todo_list(include_done=True)} == {keep, drop}
    assert st.todo_done(drop) is False          # already done, nothing changed


def test_promotion_makes_one_task_and_retires_the_todo(tmp_path):
    st = Store(str(tmp_path))
    tid = st.todo_add("compare the plans and send me a PDF")
    # the caller starts the work; the store only links it
    task_id = st.task_create("compare the plans and send me a PDF",
                             "compare the plans and send me a PDF")
    assert st.todo_promote(tid, task_id) == task_id
    row = st.todo_get(tid)
    assert row["task_id"] == task_id and row["done"] == 1
    # it is a task now, and it is not still a todo
    assert [r["id"] for r in st.todo_list()] == []
    task = st.db.execute("SELECT title, brief FROM tasks WHERE id=?",
                         (task_id,)).fetchone()
    assert task["title"] == "compare the plans and send me a PDF"
    assert task["brief"] == "compare the plans and send me a PDF"


def test_promoting_twice_does_not_put_two_workers_on_one_line(tmp_path):
    st = Store(str(tmp_path))
    tid = st.todo_add("one line")
    task = st.task_create("one line", "one line")
    assert st.todo_promote(tid, task) == task
    # a second promotion of the same todo links nothing, even with a task
    assert st.todo_promote(tid, task) is None
    assert st.db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 1


def test_a_done_todo_cannot_be_promoted(tmp_path):
    st = Store(str(tmp_path))
    tid = st.todo_add("already finished")
    st.todo_done(tid)
    task = st.task_create("x", "x")
    assert st.todo_promote(tid, task) is None
    # the todo keeps its own state; the task it was offered is not linked
    assert st.todo_get(tid)["task_id"] is None


def test_promoting_a_missing_todo_is_none_not_an_error(tmp_path):
    st = Store(str(tmp_path))
    assert st.todo_promote(999, st.task_create("x", "x")) is None


def test_promotion_never_creates_a_task_on_its_own(tmp_path):
    """A fallback nothing calls is a trap for the next caller: the store
    refuses rather than inventing a task row with no worker behind it."""
    st = Store(str(tmp_path))
    tid = st.todo_add("one line")
    for bad in (None, 0):
        try:
            st.todo_promote(tid, bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} was accepted")
    assert st.db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 0
    assert [r["id"] for r in st.todo_list()] == [tid]


def test_an_existing_database_gains_the_table_on_open(tmp_path):
    """The additive migration: a store written before this table existed
    opens, keeps its rows, and has the table."""
    path = str(tmp_path / "old")
    first = Store(path)
    task = first.task_create("a task from before", "b")
    first.db.execute("DROP TABLE todos")        # as an old file would be
    first.db.commit()
    first.db.close()
    second = Store(path)
    assert second.todo_add("a line added after") == 1
    assert [r["id"] for r in second.tasks(5)] == [task]


# ---------- the chat path ----------

def _app(tmp_path):
    from test_core import make_app
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_todo_lists_adds_and_checks_off_from_chat(tmp_path):
    from test_core import run
    app, srv = _app(tmp_path)
    try:
        run(app._command("/todo book the train", {"message_id": 1}))
        assert _said(app) == "Todo 1 added."
        run(app._command("/todo", {"message_id": 2}))
        assert "1. book the train" in _said(app), _said(app)
        run(app._command("/todo done 1", {"message_id": 3}))
        assert _said(app) == "Todo 1 checked off."
        run(app._command("/todo", {"message_id": 4}))
        assert _said(app) == "No todos."
        run(app._command("/todo done 1", {"message_id": 5}))
        assert _said(app) == "No open todo 1."
    finally:
        srv.stop()


def test_doing_a_todo_starts_a_real_task_and_retires_it(tmp_path):
    from test_core import run
    app, srv = _app(tmp_path)
    started = []

    async def fake_delegate(title, brief, **kw):
        started.append((title, brief))
        return app.store.task_create(title, brief)
    app.delegate = fake_delegate
    try:
        run(app._command("/todo compare the plans", {"message_id": 1}))
        run(app._command("/todo do 1", {"message_id": 2}))
        said = _said(app)
        assert said.startswith("Started task 1 from todo 1."), said
        assert started == [("compare the plans", "compare the plans")]
        # it is work now, so it is not on the todo list any more
        run(app._command("/todo", {"message_id": 3}))
        assert _said(app) == "No todos."
    finally:
        srv.stop()


def test_doing_a_todo_twice_does_not_start_a_second_task(tmp_path):
    from test_core import run
    app, srv = _app(tmp_path)
    calls = []

    async def fake_delegate(title, brief, **kw):
        calls.append(title)
        return app.store.task_create(title, brief)
    app.delegate = fake_delegate
    try:
        run(app._command("/todo one line", {"message_id": 1}))
        run(app._command("/todo do 1", {"message_id": 2}))
        run(app._command("/todo do 1", {"message_id": 3}))
        assert len(calls) == 1
        assert _said(app) == "No open todo 1."
        assert app.store.db.execute(
            "SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 1
    finally:
        srv.stop()


# ---------- the board reads them too ----------

def test_the_board_shows_open_todos_and_not_promoted_ones(tmp_path):
    from stick import kanban
    st = Store(str(tmp_path))
    st.todo_add("book the train")
    promoted = st.todo_add("compare the plans")
    st.todo_promote(promoted, st.task_create("compare", "compare"))
    view = kanban.board(st)
    texts = [t["text"] for t in view["todos"]]
    assert texts == ["book the train"], texts
    text = kanban.render(view)
    assert "To do (1)" in text and "book the train" in text, text
    # the promoted one is on the board as a task, never as a todo as well
    assert "compare the plans" not in text.split("To do (")[1], text


def test_a_board_with_no_todos_still_says_none(tmp_path):
    from stick import kanban
    st = Store(str(tmp_path))
    text = kanban.render(kanban.board(st))
    assert "To do (0)" in text and "none" in text, text


def test_the_board_does_not_write_a_todo_either(tmp_path):
    from stick import kanban
    st = Store(str(tmp_path))
    st.todo_add("leave me alone")
    before = [dict(r) for r in st.db.execute("SELECT * FROM todos").fetchall()]
    kanban.board(st)
    after = [dict(r) for r in st.db.execute("SELECT * FROM todos").fetchall()]
    assert before == after
