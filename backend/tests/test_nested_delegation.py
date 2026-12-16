"""Row 37: a worker can start a child of its own and use what it returns.

The tree was accounted for before this: a depth limit, a parent link, a
death notice and a close policy, with no caller. This is the caller - a
worker below the ceiling starts a piece, the child records the parent, and
its result comes back as a note the parent reads on its next step.
"""
import json


def _app(tmp_path):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 6,
                                   "front": []})
    return app, srv


def _ctx(app, depth):
    from solus import tools
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.depth = depth
    ctx.is_worker = True
    ctx.can_delegate = depth < 2
    return ctx


def _call(title="check two sites", brief="find the two cheapest fares"):
    return {"function": {"name": "delegate_task",
                         "arguments": json.dumps({"title": title,
                                                  "brief": brief})}}


def test_a_worker_below_the_ceiling_starts_a_child(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        parent = app.store.task_create("book mom's flight", "b", depth=1)
        ctx = _ctx(app, 1)
        out = run(app._worker_tool_inner(_call(), ctx, parent))
        assert "started child task" in out, out
        kids = app.store.task_children(parent)
        assert len(kids) == 1, kids
        row = app.store.task_get(kids[0]["id"])
        assert row["depth"] == 2
        assert row["parent_id"] == parent
    finally:
        srv.stop()


def test_a_worker_at_the_ceiling_is_refused_and_starts_nothing(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path)
    try:
        parent = app.store.task_create("book mom's flight", "b", depth=2)
        ctx = _ctx(app, 2)
        out = run(app._worker_tool_inner(_call(), ctx, parent))
        assert "cannot start another task" in out, out
        assert app.store.task_children(parent) == []
    finally:
        srv.stop()


def test_the_parent_is_offered_the_tool_and_the_ceiling_is_not(tmp_path):
    from solus import tools
    app, srv = _app(tmp_path)
    try:
        low = _ctx(app, 1)
        high = _ctx(app, 2)
        names_low = {t["function"]["name"] for t in
                     tools.worker_catalog(low, [])}
        names_high = {t["function"]["name"] for t in
                      tools.worker_catalog(high, [])}
        assert "delegate_task" in names_low
        assert "delegate_task" not in names_high
    finally:
        srv.stop()


def test_the_child_result_reaches_the_parent_as_a_note(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    parent = st.task_create("book mom's flight", "b", depth=1)
    child = st.task_create("check two sites", "b", depth=2,
                           parent_id=parent)
    st.task_finish(child, "done", "cheapest is 3980 on site B", [])
    notes = st.db.execute(
        "SELECT text FROM task_notes WHERE task_id=? AND kind='child'",
        (parent,)).fetchall()
    assert notes, "the parent was not told"
    assert "finished." in notes[0]["text"]
    assert "cheapest is 3980 on site B" in notes[0]["text"], \
        "the parent cannot use a result it has to go and look up"
