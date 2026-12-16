"""Row 37, parent link: a task row records the task that started it.

Shape from Temporal, where a child workflow names its parent and a child's
failure reaches the parent carrying the child's identity
(temporalio/workflow/_workflow_ops.py ParentWorkflowID, and
temporalio/exceptions.py ChildWorkflowError, at 6f7d092a). Without the link
there is nowhere to send a death notice.
"""
from solus.agent import MAX_TASK_DEPTH


def test_a_child_row_records_its_parent(tmp_path):
    from solus.store import Store
    st = Store(str(tmp_path))
    parent = st.task_create("parent", "b", depth=1)
    child = st.task_create("child", "b", depth=2, parent_id=parent)
    assert st.task_get(child)["parent_id"] == parent
    assert st.task_parent(child) == parent
    assert st.task_parent(parent) is None
    assert [r["id"] for r in st.task_children(parent)] == [child]
    assert st.task_children(child) == []


def test_delegate_links_the_child_and_inherits_the_depth(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        parent = run(app.delegate("parent job", "b", depth=1))
        # a caller that forgets the depth still gets the tree right
        child = run(app.delegate("child job", "b", parent_task_id=parent))
        row = app.store.task_get(child)
        assert row["parent_id"] == parent
        assert row["depth"] == app.store.task_get(parent)["depth"] + 1
        assert row["depth"] <= MAX_TASK_DEPTH
    finally:
        srv.stop()


def test_a_grandchild_is_refused_by_the_depth_limit(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        parent = run(app.delegate("parent job", "b", depth=1))
        child = run(app.delegate("child job", "b", parent_task_id=parent))
        assert run(app.delegate("grandchild", "b",
                                parent_task_id=child)) == -1
        assert [r["id"] for r in app.store.task_children(child)] == []
    finally:
        srv.stop()
