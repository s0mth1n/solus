"""What he hears when he asks what the box is working on.

He has never heard the words this box uses for itself - parent, child,
depth, task id - and the answer used to be a flat list of titles: "Running:
book mom's flight; check prices". A piece of work started by another piece
of work read as a second, unrelated thing.
"""


def _app(tmp_path, script=None):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, script or {"worker": [{"content": "x"}] * 4,
                                            "front": []})
    return app, srv


def _ask(app, text="what are you working on?"):
    from tests.test_core import run
    run(app._handle_inner({"text": text, "message_id": 77, "chat_id": 1,
                           "from_id": 1}))
    return [t for k, t in app.tg.sent if k == "text"][-1]


def test_a_child_is_shown_under_the_task_that_started_it(tmp_path):
    app, srv = _app(tmp_path)
    try:
        parent = app.store.task_create("book mom's flight", "b", depth=1)
        app.store.task_create("check two sites", "b", depth=2,
                              parent_id=parent)
        said = _ask(app)
        lines = said.splitlines()
        top = [i for i, l in enumerate(lines) if "book mom's flight" in l]
        kid = [i for i, l in enumerate(lines) if "check two sites" in l]
        assert top and kid, said
        assert kid[0] == top[0] + 1, said
        assert lines[kid[0]].startswith("  - "), said
        assert "running" in lines[kid[0]]
    finally:
        srv.stop()


def test_no_ids_and_no_internal_words(tmp_path):
    app, srv = _app(tmp_path)
    try:
        parent = app.store.task_create("book mom's flight", "b", depth=1)
        child = app.store.task_create("check two sites", "b", depth=2,
                                      parent_id=parent)
        said = _ask(app)
        for word in ("parent", "child", "depth", "task #", "subagent"):
            assert word not in said.lower(), (word, said)
        assert f"#{parent}" not in said and f"#{child}" not in said
    finally:
        srv.stop()


def test_a_task_waiting_for_a_slot_says_so(tmp_path):
    app, srv = _app(tmp_path)
    try:
        tid = app.store.task_create("hold the 6pm seat", "b", depth=1)
        app.store.db.execute("UPDATE tasks SET status='queued' WHERE id=?",
                             (tid,))
        app.store.db.commit()
        said = _ask(app)
        assert "waiting for a slot" in said, said
    finally:
        srv.stop()


def test_nothing_running_still_says_nothing_running(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert "Nothing is running" in _ask(app)
    finally:
        srv.stop()


def test_a_live_watch_is_still_named(tmp_path):
    """The old reason this branch exists: a watch IS something it is doing."""
    app, srv = _app(tmp_path)
    try:
        import time as _t
        app.store.watch_add("https://example.com/price", "price", None,
                            600, _t.time() + 600)
        said = _ask(app)
        assert "Watching:" in said, said
    finally:
        srv.stop()
