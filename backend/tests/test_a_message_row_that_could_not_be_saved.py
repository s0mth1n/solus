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
