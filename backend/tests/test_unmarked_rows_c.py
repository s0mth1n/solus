"""Area C of docs/UNMARKED-ROWS.md: agents, tasks and reports.

Two rows carried no claim marker, so nothing executed them. Each test here
asserts the row's own sentence and reds when the code it names is reverted.
"""
import json

from test_core import make_app, run


def test_a_retry_carries_the_earlier_result_under_a_new_id(tmp_path):
    """Row 35: "note_task retry where the new id carries the old result".

    The check the row asks for: retrying a finished task returns the previous
    result under a new id rather than re-running it. So a new task exists, its
    brief carries what the first attempt reported and the owner's change, and
    the finished row is left as it was - not reopened, not overwritten.
    """
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("read the folder", "read the folder for him")
    app.store.task_finish(tid, "done", "the earlier answer: 14 files", [])
    app._current_msg_id = 21
    out = run(app._front_tool({"function": {
        "name": "note_task",
        "arguments": json.dumps({"task_id": tid,
                                 "note": "now the other folder",
                                 "retry": True})}}))
    assert "retrying" in out, out
    rows = [r for r in app.store.tasks() if r["id"] != tid]
    assert len(rows) == 1, rows
    new = app.store.task_get(rows[0]["id"])
    brief = new["brief"]
    assert "the earlier answer: 14 files" in brief, brief
    assert "now the other folder" in brief, brief
    assert rows[0]["title"].endswith("(retry)"), rows[0]["title"]
    assert app.store.task_get(tid)["status"] == "done", (
        "the finished row was reopened instead of a new one being made")
    srv.stop()
