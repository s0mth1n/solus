"""Row 37: every path that ends a task applies the parent-close policy.

The gate found the defect still open where it matters: the owner's plain
stop command ended the parent and left the child running with only
"Stopped: parent job." to read. _park, _stop_after_denials and a goal's
cancel_run ended tasks with no close step either, a queued child was
invisible to every policy, and the crash path set 'interrupted' without
telling the parent.
"""
import asyncio


def _pair(app, title="parent job"):
    parent = app.store.task_create(title, "b", depth=1)
    child = app.store.task_create("child job", "b", depth=2, parent_id=parent)
    return parent, child


def _hold(app, *tids):
    async def slow():
        await asyncio.sleep(30)
    for tid in tids:
        app.workers[tid] = asyncio.create_task(slow())


def test_the_plain_stop_command_says_what_happens_to_the_child(tmp_path):
    """The owner's own words: "stop parent job"."""
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)

        async def go():
            _hold(app, parent, child)
            handled = await app._handle_inner(
                {"text": "stop parent job", "message_id": 5, "chat_id": 1,
                 "from_id": 1})
            await asyncio.sleep(0.05)
            return handled
        run(go())
        assert app.store.task_get(parent)["status"] == "cancelled"
        assert app.store.task_get(child)["status"] == "running", \
            "the child was killed with the parent"
        said = " ".join(str(s) for s in app.tg.sent)
        # the outgoing guard strips task ids, so the child is named by title
        assert "child job" in said, "the stop line did not name the child"
        assert "still running" in said
    finally:
        srv.stop()


def test_a_queued_child_is_not_invisible(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)
        app.store.db.execute("UPDATE tasks SET status='queued' WHERE id=?",
                             (child,))
        app.store.db.commit()

        async def go():
            _hold(app, parent)
            return app._close_children(parent)
        lines = run(go())
        assert any(f"#{child}" in l and "queued" in l for l in lines), lines
        assert app.store.task_get(child)["status"] == "queued"
    finally:
        srv.stop()


def test_terminate_stops_a_queued_child_too(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)
        app.store.db.execute("UPDATE tasks SET status='queued' WHERE id=?",
                             (child,))
        app.store.db.commit()
        lines = app._close_children(parent, "terminate")
        assert app.store.task_get(child)["status"] == "cancelled"
        assert any("stopped with it" in l for l in lines)
    finally:
        srv.stop()


def test_the_crash_path_tells_the_parent(tmp_path):
    """A restart marks running rows interrupted. That path does not go
    through task_finish, so the notice has to be written here too."""
    from solus.store import Store
    st = Store(str(tmp_path))
    parent = st.task_create("parent job", "b", depth=1)
    child = st.task_create("child job", "b", depth=2, parent_id=parent)
    st.tasks_interrupted()
    assert st.task_get(child)["status"] == "interrupted"
    notes = st.db.execute(
        "SELECT text FROM task_notes WHERE task_id=? AND kind='child'",
        (parent,)).fetchall()
    assert len(notes) == 1
    assert "KILLED" in notes[0]["text"] and "interrupted" in notes[0]["text"]


def test_park_stops_the_child_too(tmp_path):
    """One path per test, because a combined assert proves only that one of
    them works: with park and the denial stop in one test, deleting either
    fix alone left it green (gate, row 37)."""
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)
        row = dict(app.store.task_get(parent))
        row["brief"] = "b"

        async def go():
            await app._park(row, "park it", 5)
        run(go())
        said = " ".join(str(s) for s in app.tg.sent)
        assert "child job" in said, "a parked parent orphaned its child"
    finally:
        srv.stop()


def test_denials_stop_the_child_too(tmp_path):
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    try:
        parent, child = _pair(app)

        async def go():
            try:
                await app._stop_after_denials(parent)
            except asyncio.CancelledError:
                pass        # the third denial cancels the worker by design
        run(go())
        said = " ".join(str(s) for s in app.tg.sent)
        assert "child job" in said, \
            "a parent stopped after denials orphaned its child"
    finally:
        srv.stop()


def test_a_stopped_goal_speaks_for_its_child(tmp_path):
    """The gate measured this one silent: cancel_run returned True, the
    parent was cancelled, the child was still running, and nothing was sent.
    No caller of cancel_run has a line to append to, so it speaks itself."""
    from solus import goals as goals_mod
    from solus import quiet as quiet_mod
    from tests.test_core import make_app, run
    app, srv = make_app(tmp_path, {"worker": [{"content": "x"}] * 4,
                                   "front": []})
    # HIS OWN COMMAND SPEAKS NOW (main 12-17 ruling): the child line is the
    # visible effect of the stop he just gave, so it does not go through the
    # hold. Driven at 03:00 - his night - because that is the case the ruling
    # is about: a stop that hears nothing until morning is the failure.
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    real_hour = quiet_mod.local_hour
    quiet_mod.local_hour = lambda _a: 3
    try:
        goals_mod.register(app)
        parent, child = _pair(app)

        async def go():
            _hold(app, parent, child)
            ok = app.goals.cancel_run(parent)
            await asyncio.sleep(0.05)
            return ok
        ok = run(go())
        assert ok is True
        assert app.store.task_get(parent)["status"] == "cancelled"
        assert app.store.task_get(child)["status"] == "running", \
            "the goal's stop killed the child"
        said = " ".join(str(s) for s in app.tg.sent)
        assert "child job" in said, "a stopped goal left its child unmentioned"
        assert "still running" in said
        # AND IT LEAVES A ROW (12-17). The line goes through the funnel's door
        # for a line nobody asked for, which records the send; without this
        # assertion that sentence was true of the product and held by nothing -
        # replace the door with app.tg.send and every other test in this file
        # stayed green while the line reached him with no record at all.
        rows = [r["content"] for r in app.store.db.execute(
            "SELECT content FROM messages WHERE role='assistant'").fetchall()]
        assert any("child job" in (c or "") for c in rows), rows
    finally:
        quiet_mod.local_hour = real_hour
        srv.stop()
