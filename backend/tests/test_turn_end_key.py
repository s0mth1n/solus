"""A turn ends whichever type its origin id arrived as (main 12-16).

Live msg 144 on his box: turn_start, a delegate, the front turn reaching its
own end, a task finished blocked, three replies - and no turn_end anywhere, no
error either. The deferral was written under the id the inbound item carried
and looked up under the id the task row carries. An item with a string id and a
tasks table with INTEGER affinity for origin_msg are the same message under two
types, so the entry was written and could never be found.

What is pinned: the same message ends its turn whether its id is an int or a
string, in either order, and a task that is still running still holds the turn
open - the direction that matters, because a turn that announced its end while
a worker was writing is the same falsehood as the corpse this fixes.
"""
import time

from test_core import make_app, run


def _events(app):
    seen = []
    app._emit_app = lambda name, **kw: seen.append(name)
    return seen


def _delegate_turn(tmp_path, mid):
    """The live shape: the front model really calls the delegate tool."""
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "Obsidian vs Notion",
                                           "brief": "compare them"})]},
        {"content": "On it."}]}
    app, srv = make_app(tmp_path, script)
    seen = _events(app)
    run(app.handle({"text": "compare obsidian and notion, pdf please",
                    "message_id": mid}))
    return app, srv, seen


def test_a_string_origin_ends_the_turn(tmp_path):
    app, srv, seen = _delegate_turn(tmp_path, "11")
    try:
        tid = app.store.tasks()[0]["id"]
        assert list(app._open_turns), (
            "the turn did not defer, so this test would prove nothing")
        assert "turn_end" not in seen, "the turn ended while its task was open"
        app.store.task_finish(tid, "blocked", "needs a card", [])
        assert "turn_end" in seen, (
            "a task that finished left the turn open: the deferral key and "
            "the closer's key are not the same")
        assert not app._open_turns, "the turn is still held open"
    finally:
        srv.stop()


def test_an_int_origin_still_ends_the_turn(tmp_path):
    app, srv, seen = _delegate_turn(tmp_path, 11)
    try:
        tid = app.store.tasks()[0]["id"]
        assert "turn_end" not in seen
        app.store.task_finish(tid, "blocked", "needs a card", [])
        assert "turn_end" in seen, seen
        assert not app._open_turns
    finally:
        srv.stop()


def test_the_key_does_not_depend_on_which_side_normalises(tmp_path):
    """Written as a string and closed as an int, and the other way round."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        for written, closed in (("77", 77), (88, "88")):
            seen = _events(app)
            tid = app.store.task_create("a job", "brief", origin_msg=closed)
            app._open_turns = {}
            app._end_turn(written, time.time() - 5)
            assert app._open_turns, f"{written!r} did not defer"
            app.store.task_finish(tid, "done", "done", [])
            assert "turn_end" in seen, (written, closed, seen)
            assert not app._open_turns, (written, closed)
        # the closer is handed the other type directly: the write side cannot
        # be the only one that normalises, or the bug is half fixed
        seen = _events(app)
        tid = app.store.task_create("another job", "brief", origin_msg=99)
        app._open_turns = {}
        app._end_turn(99, time.time() - 5)
        assert app._open_turns
        app.store.task_finish(tid, "done", "done", [])
        app._close_turn_if_done("99")
        assert "turn_end" in seen, seen
        assert not app._open_turns
    finally:
        srv.stop()


def test_a_running_task_still_holds_the_turn_open_with_a_string_origin(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = _events(app)
    try:
        one = app.store.task_create("first", "brief", origin_msg=88)
        two = app.store.task_create("second", "brief", origin_msg=88)
        app._open_turns = {}
        app._end_turn("88", time.time() - 5)
        app.store.task_finish(one, "blocked", "needs a card", [])
        assert "turn_end" not in seen, "the turn ended while a task was running"
        assert app._open_turns
        app.store.task_finish(two, "done", "done", [])
    finally:
        srv.stop()
    assert "turn_end" in seen, seen
    assert not app._open_turns


# ---------- the sweep: whoever finished the task ----------

def test_the_sweep_closes_a_turn_whose_task_finished_elsewhere(tmp_path):
    """The child-process shape: the task row is finished and the parent's hook
    never ran, so the only thing left that knows the turn is over is the row."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = _events(app)
    try:
        tid = app.store.task_create("a job", "brief", origin_msg=144)
        app._open_turns = {}
        app._end_turn(144, time.time() - 5)
        assert app._open_turns, "the turn did not defer"
        # finished by the child: the row says so, this process was never told
        app.store.db.execute(
            "UPDATE tasks SET status='blocked', finished=? WHERE id=?",
            (time.time(), tid))
        app.store.db.commit()
        assert "turn_end" not in seen
        app._sweep_open_turns()
        assert "turn_end" in seen, "the sweep left a finished turn open"
        assert not app._open_turns
    finally:
        srv.stop()


def test_the_sweep_leaves_a_turn_whose_task_is_still_running(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = _events(app)
    try:
        app.store.task_create("a job", "brief", origin_msg=145)
        app._open_turns = {}
        app._end_turn(145, time.time() - 5)
        app._sweep_open_turns()
        assert "turn_end" not in seen, "the sweep ended a turn with work running"
        assert app._open_turns
    finally:
        srv.stop()
