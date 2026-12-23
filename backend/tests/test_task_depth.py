"""Row 37, first row: a depth limit on the task tree, and a refusal that
says why.

Nothing bounded a tree before this. delegate() had no depth, max_workers
<= 0 (the default) means no cap at all, and a worker that tried to start a
task got "error: unknown tool delegate_task" back: the surface refused by
omission, the permission check said yes anyway, and the run then did the
work itself while the parent was told done.
"""
import json


def _worker_asking_to_delegate(tmp_path, depth=None):
    """A worker that calls delegate_task. depth is written onto the row
    directly, because delegate() is what sets it in production; None leaves
    the row as task_create made it, which is all an older tree can hold."""
    from tests.test_core import make_app, run
    script = {"worker": [{"tool_calls": [("delegate_task",
                                          {"title": "sub", "brief": "piece"})]},
                         {"content": "did it myself"}],
              "front": []}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("parent", "big job")
    if depth is not None:
        app.store.db.execute("UPDATE tasks SET depth=? WHERE id=?",
                             (depth, tid))
        app.store.db.commit()
    run(app._worker_run(tid, "parent", "big job"))
    srv.stop()
    return app, srv, tid


def test_a_worker_that_tries_to_delegate_is_told_why(tmp_path):
    """The behaviour, not the new names: what the model is told when it asks
    for a second task at the ceiling. It used to be told "unknown tool",
    which names the wrong cause - the tool exists and the refusal is a
    decision, not a typo. Below the ceiling a worker now starts a child
    instead (row 37, nested delegation), so the refusal is measured where it
    still applies."""
    app, srv, _tid = _worker_asking_to_delegate(tmp_path, depth=2)
    assert len(srv.requests) > 1, "the worker never made a second call"
    told = json.dumps(srv.requests[1]["messages"])
    assert "unknown tool" not in told, "the refusal still names the wrong cause"
    assert "no child was started" in told
    assert "Do the piece with your own tools" in told


def test_at_the_ceiling_the_refusal_names_the_limit(tmp_path):
    app, srv, _tid = _worker_asking_to_delegate(tmp_path, depth=2)
    told = json.dumps(srv.requests[1]["messages"])
    assert "depth 2 of 2" in told, "the refusal did not name the depth"
    assert "which is the ceiling" in told


def test_no_child_row_is_created(tmp_path):
    app, _srv, tid = _worker_asking_to_delegate(tmp_path, depth=2)
    assert [r["id"] for r in app.store.tasks(10)] == [tid]


def test_a_task_row_carries_its_depth(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    assert st.task_get(st.task_create("t", "b", depth=2))["depth"] == 2
    assert st.task_get(st.task_create("u", "b"))["depth"] == 0


def test_delegate_refuses_past_the_ceiling(tmp_path):
    from stick.agent import MAX_TASK_DEPTH
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        assert run(app.delegate("too deep", "b",
                                depth=MAX_TASK_DEPTH + 1)) == -1
        assert app.store.tasks(10) == []
    finally:
        srv.stop()


def test_delegate_stores_the_depth_it_was_given(tmp_path):
    from stick.agent import MAX_TASK_DEPTH
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        tid = run(app.delegate("child", "b", depth=MAX_TASK_DEPTH))
        assert app.store.task_get(tid)["depth"] == MAX_TASK_DEPTH
    finally:
        srv.stop()


def test_the_sentence_below_the_ceiling_names_the_real_reason():
    from stick.agent import MAX_TASK_DEPTH, _depth_refusal
    assert "ceiling" in _depth_refusal(MAX_TASK_DEPTH)
    assert "front's move" in _depth_refusal(1)
