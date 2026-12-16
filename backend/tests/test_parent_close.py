"""Row 37, parent close: what happens to a child when its parent is stopped.

A parent that can have children and can be stopped is a parent that
orphans them. Temporal names the choice ParentClosePolicy - TERMINATE,
ABANDON, REQUEST_CANCEL - and defaults to TERMINATE
(temporalio/workflow/_workflow_ops.py:146, sdk-python at 6f7d092a).

We choose ABANDON on purpose: a child is often the piece that already did
the work the owner asked for, so stopping the parent must not throw it
away. What must never happen is silence, and that is what this file tests.
"""
import asyncio


def _pair(app):
    parent = app.store.task_create("parent job", "b", depth=1)
    child = app.store.task_create("child job", "b", depth=2, parent_id=parent)
    return parent, child


def _hold(app, *tids):
    async def slow():
        await asyncio.sleep(30)
    for tid in tids:
        app.workers[tid] = asyncio.create_task(slow())


def test_the_policy_is_chosen_on_purpose():
    from solus.agent import PARENT_CLOSE_POLICY, PARENT_CLOSE_POLICIES
    assert PARENT_CLOSE_POLICY == "abandon"
    assert set(PARENT_CLOSE_POLICIES) == {"abandon", "terminate",
                                          "request_cancel"}


def test_stopping_a_parent_keeps_its_child_and_says_so(tmp_path):
    """The behaviour: the child keeps running, and the owner is told. Silence
    is the defect, not the survival."""
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)

        async def go():
            _hold(app, parent, child)
            out = app.subagent_cancel(parent)
            await asyncio.sleep(0.05)
            return out
        out = run(go())
        assert app.store.task_get(child)["status"] == "running", \
            "a child was killed with its parent"
        told = str(out)
        assert f"#{child}" in told, "the owner was not told about the child"
        assert "still running" in told
        assert "child job" in told
    finally:
        srv.stop()


def test_terminate_stops_the_children_too(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)

        async def go():
            _hold(app, parent, child)
            lines = app._close_children(parent, "terminate")
            await asyncio.sleep(0.05)
            return lines
        lines = run(go())
        assert app.store.task_get(child)["status"] == "cancelled"
        assert any("stopped with it" in l for l in lines)
    finally:
        srv.stop()


def test_request_cancel_asks_the_child_instead_of_killing_it(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)

        async def go():
            _hold(app, parent, child)
            return app._close_children(parent, "request_cancel")
        lines = run(go())
        assert app.store.task_get(child)["status"] == "running"
        notes = app.store.db.execute(
            "SELECT kind, text FROM task_notes WHERE task_id=?",
            (child,)).fetchall()
        assert [n["kind"] for n in notes] == ["stop"]
        assert "Finish the step you are on" in notes[0]["text"]
        assert any("asked to stop" in l for l in lines)
    finally:
        srv.stop()


def test_the_child_hears_the_stop_request_on_its_next_step(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "reporting"}],
                                   "front": []})
    try:
        parent, child = _pair(app)
        app._close_children(parent, "request_cancel")
        run(app._worker_run(child, "child job", "b"))
        sent = str(srv.requests[0]["messages"])
        assert "You have been asked to stop" in sent
        assert "Do not start anything new" in sent
    finally:
        srv.stop()
