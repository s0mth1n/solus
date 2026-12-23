"""A piece of work carries the request it came from (12-19, #313 option A).

THE GAP. The task row carries `origin_msg`, an id, and the brief the model
wrote. Neither is his words: the id needs a join to a message that the fold can
move, and the brief is the model's paraphrase. So nothing stored said what the
work was for in the form he asked it.

THE RULING, and what this pins. Option A: a new `outcomes` row beside the task,
additive, written once when the task is created, read by nothing yet, and no
change to any rule that already closes a task. The request is copied at
creation rather than joined at read time, so it survives the chat being folded.

WHAT THIS DOES NOT DO: it does not close an outcome, and it does not stop a
part from closing. That is the second half of #313 and its own PR.
"""
from stick.store import Store

from test_core import make_app, run


def test_the_store_keeps_the_request_with_the_work(tmp_path):
    store = Store(str(tmp_path))
    oid = store.outcome_add("book the goa flight for the 24th",
                            origin_msg=41, task_id=7)
    row = store.outcome_get(oid)
    assert row["request"] == "book the goa flight for the 24th"
    assert row["origin_msg"] == 41 and row["task_id"] == 7
    assert row["status"] == "open"
    assert [r["id"] for r in store.outcomes_open()] == [oid]


def test_a_task_created_from_his_message_records_the_outcome(tmp_path):
    """The delegate path, not the store: the request written is his words."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app._live_turn_text = "book the goa flight for the 24th"
    tid = run(app.delegate("Goa flight", "brief for the worker", origin=1))
    srv.stop()
    assert tid > 0
    rows = app.store.outcomes_open()
    assert len(rows) == 1, rows
    assert rows[0]["request"] == "book the goa flight for the 24th"
    assert rows[0]["task_id"] == tid


def test_a_task_with_no_owner_message_falls_back_to_the_brief(tmp_path):
    """A scheduled or watch task has no turn text; the brief is what it has."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = run(app.delegate("Nightly check", "check the page", origin=None))
    srv.stop()
    rows = app.store.outcomes_open()
    assert [r["task_id"] for r in rows] == [tid]
    assert rows[0]["request"] == "check the page"


def test_writing_the_outcome_never_blocks_the_work(tmp_path):
    """A store that refuses the row must not cost him the task."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    def boom(*a, **k):
        raise RuntimeError("disk")

    app.store.outcome_add = boom
    tid = run(app.delegate("Goa flight", "brief", origin=1))
    srv.stop()
    assert tid > 0
    assert app.store.task_get(tid) is not None
