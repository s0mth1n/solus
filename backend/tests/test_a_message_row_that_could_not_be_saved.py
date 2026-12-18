"""A message row the store could not save is traced, and the turn goes on.

211 call sites write rows: 203 in agent.py and 8 across goals, telegram and
threads. Converting them one by one is 211 chances to forget one, so the
wrapper is installed once on the store object at startup and covers all of
them. A lost row is traced as message_row_lost - the store's own hook already
says the cannot-save line, and this adds the fact, not a second voice.
"""
from solus.store import StoreOrphaned
from test_core import make_app


def test_the_wrapper_covers_every_caller(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert getattr(app.store.add_message, "_solus_wrapped", False), \
            "the store's add_message was not wrapped"
        assert app._add_message_real is not None
    finally:
        srv.stop()


def test_a_healthy_row_is_written_and_returned(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        mid = app.store.add_message("chat", "user", "hello")
        assert mid
        row = app.store.db.execute(
            "SELECT content FROM messages WHERE id=?", (mid,)).fetchone()
        assert row["content"] == "hello"
    finally:
        srv.stop()


def test_a_row_that_could_not_be_saved_is_traced_and_the_turn_goes_on(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))

        def refuse(*a, **kw):
            raise StoreOrphaned("the write did not land")

        app._add_message_real = refuse
        out = app.store.add_message("chat", "assistant", "the answer")
        assert out is None, "a lost row was returned as if it had an id"
        assert "message_row_lost" in traced, traced
    finally:
        srv.stop()


def test_the_dedupe_has_a_floor_that_does_not_need_the_row(tmp_path):
    """The store's dedupe reads the newest assistant row, so a row that was
    never written cannot be read - and the same line becomes two rows the
    moment one write is lost. The memory floor is what stops that: the second
    identical line is suppressed even though there is no row to compare with."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))

        def refuse(*a, **kw):
            raise StoreOrphaned("the write did not land")

        app._add_message_real = refuse
        app.store.add_message("chat", "assistant", "the same answer")
        app.store.add_message("chat", "assistant", "the same answer")
        assert traced.count("message_row_lost") == 1, traced
        assert "row_dedupe_from_memory" in traced, traced
    finally:
        srv.stop()


def test_the_floor_does_not_swallow_two_different_lines(tmp_path):
    """The floor is a duplicate check, not a mute button: a different line in
    the same session still goes."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.store.add_message("chat", "assistant", "first answer")
        app.store.add_message("chat", "assistant", "second answer")
        rows = [r["content"] for r in app.store.db.execute(
            "SELECT content FROM messages WHERE role='assistant'").fetchall()]
        assert rows == ["first answer", "second answer"], rows
    finally:
        srv.stop()
