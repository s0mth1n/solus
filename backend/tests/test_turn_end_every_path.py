"""A task stopping is what ends the turn it was started from.

Live on the box (main 12-16, a4dbdd70): a real message took the delegate path
and no turn_end was ever written - turn_start, turn_path delegate, a model
front turn, task_finish blocked, the delivery, and nothing that says the turn
was over. Acceptance's turn check reads turn_end plus an assistant row after
the inbound, so it reported NOT_RUN rather than calling three reply rows a
pass.

The mechanism: _end_turn defers turn_end while any task for the origin is open,
storing t0 in _open_turns and returning; _close_turn_if_done is what re-checks,
and it was called from one place only, the fold-later-result delivery path. A
task that finishes blocked never passes through there, so the turn stayed open
for ever - and _open_turns kept the entry the liveness filter reads, which is a
corpse being read as alive.

What is pinned: a task that finishes blocked ends the turn (an app turn_end
goes out, and the origin is no longer held), and a turn whose task is still
running does NOT end early - the direction that matters, because a turn that
announced its end while a worker was still writing is the same falsehood as a
recovery line for a model that was not back.
"""

import time

from test_core import make_app, run


def _events(app):
    seen = []
    app._emit_app = lambda name, **kw: seen.append(name)
    return seen


def test_a_task_that_finishes_blocked_ends_the_turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = _events(app)
    try:
        tid = app.store.task_create("book the flight", "brief", origin_msg=77)
        app._open_turns = {77: time.time() - 5}
        app.store.task_finish(tid, "blocked", "needs a card", [])
    finally:
        srv.stop()
    assert "turn_end" in seen, seen
    assert 77 not in app._open_turns, "the turn is still held open"


def test_a_turn_whose_task_is_still_running_stays_open(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = _events(app)
    try:
        one = app.store.task_create("first", "brief", origin_msg=88)
        two = app.store.task_create("second", "brief", origin_msg=88)
        app._open_turns = {88: time.time() - 5}
        app.store.task_finish(one, "blocked", "needs a card", [])
        assert "turn_end" not in seen, "the turn ended while a task was running"
        assert 88 in app._open_turns
        app.store.task_finish(two, "done", "done", [])
    finally:
        srv.stop()
    assert "turn_end" in seen, seen
    assert 88 not in app._open_turns


def test_a_real_delegate_turn_ends_when_its_task_ends_blocked(tmp_path):
    """The live shape, as far as a test can cheaply take it.

    The front model really calls the delegate tool, so _end_turn really runs
    with that task open and really defers: the assertion that the origin is held
    in _open_turns after the turn is the evidence that the deferral happened,
    and without it the rest of this test would pass for the wrong reason.

    What is scripted rather than driven: the task is finished blocked by calling
    task_finish directly, because making a worker model declare itself blocked
    is a different fixture about the worker's own judgement. The blocked status
    is not the variable under test - a finish that does not pass through the
    fold path is, whatever the status says.
    """
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "Obsidian vs Notion",
                                           "brief": "compare them"})]},
        {"content": "On it."}]}
    app, srv = make_app(tmp_path, script)
    seen = _events(app)
    try:
        run(app.handle({"text": "compare obsidian and notion, pdf please",
                            "message_id": 11}))
        tasks = app.store.tasks()
        assert tasks, "the delegate tool made no task"
        tid = tasks[0]["id"]
        assert 11 in app._open_turns, (
            "the turn did not defer, so this test would prove nothing")
        assert "turn_end" not in seen, "the turn ended while its task was open"
        app.store.task_finish(tid, "blocked", "needs a card", [])
    finally:
        srv.stop()
    assert "turn_end" in seen, seen
    assert 11 not in app._open_turns, "the turn is still held open"
