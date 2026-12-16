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

from solus.store import Store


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
    task_id = st.todo_promote(tid)
    assert task_id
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
    first = st.todo_promote(tid)
    assert first
    assert st.todo_promote(tid) is None
    assert st.db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 1


def test_a_done_todo_cannot_be_promoted(tmp_path):
    st = Store(str(tmp_path))
    tid = st.todo_add("already finished")
    st.todo_done(tid)
    assert st.todo_promote(tid) is None
    assert st.db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 0


def test_promoting_a_missing_todo_is_none_not_an_error(tmp_path):
    st = Store(str(tmp_path))
    assert st.todo_promote(999) is None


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
