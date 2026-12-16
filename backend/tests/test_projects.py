"""Projects: a name, and the todos filed under it (main 12-16).

The todo half was built and `todos.project_id` was reserved and unused, so a
line he checks off had no way to say what it was part of and the board had no
way to show it. This is the other half: one table, the accessors, one chat
command, and project_id written on both paths that create a todo.

A project is a name and what is under it. It has no worker, no schedule and no
status of its own, so it cannot disagree with the work: what it shows is read
from the todos, and a todo that became a task is counted as a task and not
listed twice.
"""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from solus import kanban  # noqa: E402
from solus.store import Store  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _st():
    return Store(tempfile.mkdtemp())


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


# ---------- the store ----------

def test_a_project_is_a_name_and_the_same_name_is_one_project():
    st = _st()
    pid = st.project_add("kitchen")
    assert pid == st.project_add("  Kitchen  ")
    assert [p["name"] for p in st.project_list()] == ["kitchen"]
    with pytest.raises(ValueError):
        st.project_add("   ")


def test_a_todo_keeps_the_project_it_was_filed_under():
    st = _st()
    pid = st.project_add("kitchen")
    tid = st.todo_add("buy paint", project_id=pid)
    assert st.todo_get(tid)["project_id"] == pid
    assert [r["text"] for r in st.todo_list(project_id=pid)] == ["buy paint"]
    assert [r["text"] for r in st.todo_list()] == ["buy paint"]


def test_a_promoted_todo_is_counted_as_a_task_and_not_listed_twice():
    st = _st()
    pid = st.project_add("kitchen")
    tid = st.todo_add("fix the tap", project_id=pid)
    task = st.task_create("fix the tap", "fix the tap")
    assert st.todo_promote(tid, task) == task
    row = st.project_list()[0]
    assert row["open"] == 0 and row["tasks"] == 1
    assert st.project_todos(pid) == []


def test_a_project_is_found_by_name_and_by_the_start_of_it():
    st = _st()
    pid = st.project_add("kitchen")
    assert st.project_get("kitchen")["id"] == pid
    assert st.project_get("KIT")["id"] == pid
    st.project_add("kiosk")
    assert st.project_get("ki") is None       # two of them: a guess, not a name
    assert st.project_get("nothing") is None


# ---------- the chat command ----------

def test_a_project_is_created_listed_and_filled_from_chat(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/project new kitchen", {"message_id": 1}))
        assert _said(app) == "Project 1: kitchen."
        run(app._command("/project kitchen add buy paint", {"message_id": 2}))
        assert _said(app) == "Todo 1 added to kitchen."
        run(app._command("/project", {"message_id": 3}))
        assert _said(app) == "1. kitchen - 1 to do"
        run(app._command("/project kitchen", {"message_id": 4}))
        assert _said(app) == "kitchen (1 to do):\n1. buy paint"
    finally:
        srv.stop()


def test_no_projects_says_how_to_make_one(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/project", {"message_id": 1}))
        assert _said(app) == "No projects. /project new <name>"
        run(app._command("/project new", {"message_id": 2}))
        assert _said(app) == "Usage: /project new <name>"
        run(app._command("/project cellar", {"message_id": 3}))
        assert _said(app) == "No project cellar. /project new cellar"
        run(app._command("/project cellar add jars", {"message_id": 4}))
        assert _said(app) == "No project cellar. /project new cellar"
        assert app.store.todo_list() == []
    finally:
        srv.stop()


def test_a_todo_with_a_hash_lands_in_the_project(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/project new kitchen", {"message_id": 1}))
        run(app._command("/todo buy paint #kitchen", {"message_id": 2}))
        assert _said(app) == "Todo 1 added. In kitchen."
        row = app.store.todo_get(1)
        assert row["text"] == "buy paint"
        assert row["project_id"] == 1
    finally:
        srv.stop()


def test_a_hash_that_names_no_project_keeps_the_line_and_says_so(tmp_path):
    """A typo must not gather lines under a name he cannot find again."""
    app, srv = _app(tmp_path)
    try:
        run(app._command("/todo buy paint #cellar", {"message_id": 1}))
        assert _said(app) == ("Todo 1 added. There is no project cellar; "
                              "/project new cellar to make one.")
        row = app.store.todo_get(1)
        assert row["text"] == "buy paint" and row["project_id"] is None
    finally:
        srv.stop()


def test_a_number_after_a_hash_is_part_of_the_line(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/todo fix issue #42", {"message_id": 1}))
        assert _said(app) == "Todo 1 added."
        assert app.store.todo_get(1)["text"] == "fix issue #42"
    finally:
        srv.stop()


def test_doing_a_todo_in_a_project_leaves_the_list_and_shows_as_a_task(
        tmp_path):
    app, srv = _app(tmp_path)
    started = []

    async def fake_delegate(title, brief, **kw):
        started.append(title)
        return app.store.task_create(title, brief)
    app.delegate = fake_delegate
    try:
        run(app._command("/project new kitchen", {"message_id": 1}))
        run(app._command("/todo fix the tap #kitchen", {"message_id": 2}))
        run(app._command("/todo do 1", {"message_id": 3}))
        assert _said(app).startswith("Started task 1 from todo 1.")
        run(app._command("/project kitchen", {"message_id": 4}))
        assert _said(app) == ("kitchen: nothing open. "
                              "/project kitchen add <text>")
        assert app.store.project_list()[0]["tasks"] == 1
    finally:
        srv.stop()


# ---------- the board ----------

def test_the_board_shows_the_project_and_what_is_on_it(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/project new kitchen", {"message_id": 1}))
        run(app._command("/project kitchen add buy paint", {"message_id": 2}))
        run(app._command("/board", {"message_id": 3}))
        said = _said(app)
        assert "Projects (1)" in said, said
        assert "kitchen - 1 to do" in said, said
        assert "buy paint" in said, said
    finally:
        srv.stop()


def test_the_app_board_carries_the_projects_too():
    """The app's own board is a second renderer over the same rows."""
    st = _st()
    pid = st.project_add("kitchen")
    st.todo_add("buy paint", project_id=pid)
    view = st.board()
    assert [p["name"] for p in view["projects"]] == ["kitchen"]
    assert view["projects"][0]["open"] == 1


def test_a_board_with_no_projects_says_nothing_about_them():
    st = _st()
    assert kanban.board(st)["projects"] == []
    assert "Projects" not in kanban.render(kanban.board(st))
