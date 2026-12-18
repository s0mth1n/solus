"""A message row the store could not save is named, and the turn goes on.

211 call sites write rows: 203 in agent.py and 8 across goals, telegram and
threads - and six modules build their own Store (__main__ at three places,
boxreport, budget, embed, index), so a guard assigned onto the app's store
object would leave every one of those unwrapped. The guard lives in Store
itself, and the test below builds a bare Store the way those modules do to
prove it.
"""
import os

from solus.store import Store, StoreOrphaned
from test_core import make_app


def _lost_rows(path):
    """What the store's own log says about lost rows."""
    p = os.path.join(str(path), "log.jsonl")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return list(f)


def test_a_bare_store_is_guarded_like_the_apps(tmp_path):
    """The six modules that build their own Store get the same guard: this is
    the coverage the old test could not see."""
    st = Store(str(tmp_path))
    assert getattr(st, "_said_mem", None) == {}
    assert st.user_rows_mem == set()

    def refuse(*a, **kw):
        raise StoreOrphaned("the write did not land")

    st._add_message_unguarded = refuse
    assert st.add_message("chat", "assistant", "an answer") is None
    assert _lost_rows(tmp_path), "a bare store lost a row in silence"
    assert st.row_losses and st.row_losses[-1]["role"] == "assistant"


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


def test_a_row_that_could_not_be_saved_is_named_and_the_turn_goes_on(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        def refuse(*a, **kw):
            raise StoreOrphaned("the write did not land")

        app.store._add_message_unguarded = refuse
        out = app.store.add_message("chat", "assistant", "the answer")
        assert out is None, "a lost row was returned as if it had an id"
        assert "message_row_lost_assistant" in "".join(_lost_rows(tmp_path))
        app.store.add_message("chat", "user", "his words")
        assert "message_row_lost_user" in "".join(_lost_rows(tmp_path))
    finally:
        srv.stop()


def test_the_dedupe_has_a_floor_that_does_not_need_the_row(tmp_path):
    """The store's dedupe reads the newest assistant row, so a row that was
    never written cannot be read - and the same line becomes two rows the
    moment one write is lost. The floor is what stops that."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        def refuse(*a, **kw):
            raise StoreOrphaned("the write did not land")

        app.store._add_message_unguarded = refuse
        app.store.add_message("chat", "assistant", "the same answer")
        app.store.add_message("chat", "assistant", "the same answer")
        log = "".join(_lost_rows(tmp_path))
        assert log.count("message_row_lost_assistant") == 1, log
        assert "row_dedupe_from_memory" in log, log
    finally:
        srv.stop()


def test_the_floor_does_not_swallow_two_different_lines(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.store.add_message("chat", "assistant", "first answer")
        app.store.add_message("chat", "assistant", "second answer")
        rows = [r["content"] for r in app.store.db.execute(
            "SELECT content FROM messages WHERE role='assistant'").fetchall()]
        assert rows == ["first answer", "second answer"], rows
    finally:
        srv.stop()


def test_a_report_still_counts_as_owed_when_his_row_was_lost(tmp_path):
    """A guard that reads a row to decide whether he asked for something must
    not turn a lost row into 'nobody asked': that is the difference between a
    report being set aside with one line and in silence."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        mid = app.store.add_message("chat", "user", "outline the archive",
                                    msg_id=4242)
        assert mid
        row = {"id": 9, "title": "t", "status": "blocked", "result": "x",
               "origin_msg": 4242}
        assert app._delivery_owed_to_him(row) is True
        app.store.db.execute("DELETE FROM messages WHERE id=?", (mid,))
        app.store.db.commit()
        assert app.store.db.execute(
            "SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone() is None
        assert app._delivery_owed_to_him(row) is True, \
            "a lost row made his own ask disappear"
    finally:
        srv.stop()


def test_the_floor_does_not_collapse_a_reply_that_came_after_a_new_turn(
        tmp_path):
    """The floor is for a second WRITE of one line, not for the same words
    said twice. Once his next message follows the line, an identical reply is
    a second thing he was shown: the row-reading dedupe already asks whether
    the line is still the newest row, and the floor now asks it too."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert app.store.add_message("chat", "assistant", "the same answer")
        assert app.store.add_message("chat", "user", "again")
        mid = app.store.add_message("chat", "assistant", "the same answer")
        assert mid, "a reply that followed his message was dropped"
        rows = [r["content"] for r in app.store.db.execute(
            "SELECT content FROM messages WHERE role='assistant'").fetchall()]
        assert rows == ["the same answer", "the same answer"], rows
    finally:
        srv.stop()
