"""Row 37, death notice: a parent is told when a child ends, and how.

"Your child finished" is the sentence this row exists to stop. A failed or
killed child is not a finished one, and a parent that reads it as finished
carries on with work nobody did - the same defect as a failed vision step
reported as a clean one, one level up the tree.

Shape from Temporal: a child's failure reaches the parent carrying the
child's identity (temporalio/exceptions.py ChildWorkflowError at 6f7d092a),
and the notification is the platform's job, not each worker's.
"""
import json

def test_a_failed_child_is_not_reported_as_finished():
    from stick.store import child_end_note
    note = child_end_note(7, "flights to delhi", "failed", "no fares found")
    assert "#7" in note and "flights to delhi" in note
    assert "FAILED" in note and "NOT done" in note
    assert "finished." not in note


def test_a_killed_child_is_not_reported_as_finished():
    from stick.store import child_end_note
    for status in ("cancelled", "interrupted"):
        note = child_end_note(8, "the pdf", status)
        assert "KILLED" in note and "NOT done" in note
        assert "finished." not in note


def test_a_done_child_says_finished():
    from stick.store import child_end_note
    assert child_end_note(9, "the pdf", "done").endswith("finished.")


def test_the_parent_gets_the_notice_when_the_child_ends(tmp_path):
    """Read straight from the table, so this measures the notice and not an
    accessor that arrived in the same commit."""
    from stick.store import Store
    st = Store(str(tmp_path))
    parent = st.task_create("parent job", "b", depth=1)
    child = st.task_create("child job", "b", depth=2, parent_id=parent)
    st.task_finish(child, "failed", "the page never loaded", [])
    rows = st.db.execute(
        "SELECT text, kind FROM task_notes WHERE task_id=? ORDER BY id",
        (parent,)).fetchall()
    assert len(rows) == 1, "the parent was not told"
    assert f"#{child}" in rows[0]["text"] and "child job" in rows[0]["text"]
    assert "FAILED" in rows[0]["text"] and "NOT done" in rows[0]["text"]
    assert rows[0]["kind"] == "child", "it reads as owner steering"


def test_a_task_with_no_parent_writes_no_notice(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    tid = st.task_create("owner job", "b", depth=1)
    st.task_finish(tid, "failed", "boom", [])
    rows = st.db.execute(
        "SELECT text FROM task_notes WHERE task_id=?", (tid,)).fetchall()
    assert rows == []


def test_the_parent_reads_it_on_its_next_step(tmp_path):
    """End to end: the note reaches the parent's own model call, worded as a
    child ending rather than as the owner speaking."""
    from tests.test_core import make_app, run
    script = {"worker": [{"content": "parent report"}], "front": []}
    app, srv = make_app(tmp_path, script)
    parent = app.store.task_create("parent job", "b", depth=1)
    child = app.store.task_create("child job", "b", depth=2,
                                  parent_id=parent)
    app.store.task_finish(child, "cancelled", "stopped by owner", [])
    run(app._worker_run(parent, "parent job", "b"))
    srv.stop()
    sent = json.dumps(srv.requests[0]["messages"])
    assert "A task you started has ended" in sent
    assert f"#{child}" in sent and "KILLED" in sent
    assert "This is not an update from the owner" in sent, \
        "the notice was not framed as its own event"
