"""A value the turn kept is not reported as one it dropped (#27).

Measured 12-19: "research the best standing desks under 300 dollars and write
it up" started the task with the figure in it - the task row read "Best
standing desks under 300 dollar" and the worker saw it - and the chat then
said it had not kept the value. The check read memory rows alone, so a
constraint that belonged to the job read as a memory fact that was lost.

Two faults, both pinned here: the haystack is every row the turn can still
read the value from, and a clipped quote says it was clipped instead of
reading as the whole of what he wrote.
"""
import stick.agent as A
from stick import store as S
from test_core import make_app


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    return app, srv


def test_a_value_held_by_the_task_it_started_is_not_missing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.task_create("Best standing desks under 300 dollar",
                              "research the best standing desks under 300 "
                              "dollars and write it up")
        gap = app.store.stated_not_stored(
            "research the best standing desks under 300 dollars and write "
            "it up")
        assert gap["missing"] == [], gap
    finally:
        srv.stop()


def test_a_value_held_by_a_reminder_is_not_missing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.add_reminder("call the dealer about the 45000 quote",
                               due=None) if hasattr(app.store, "add_reminder") \
            else app.store.db.execute(
                "INSERT INTO reminders(due, msg_id, text) VALUES(?,?,?)",
                (0.0, 0, "call the dealer about the 45000 quote"))
        app.store.db.commit()
        gap = app.store.stated_not_stored("the dealer quoted 45000")
        assert gap["missing"] == [], gap
    finally:
        srv.stop()


def test_a_value_in_no_row_is_still_missing(tmp_path):
    """The fix must not make the check unable to speak: a value that landed
    nowhere is still a drop, and it is still named."""
    app, srv = _app(tmp_path)
    try:
        gap = app.store.stated_not_stored("the boiler service is on 3 march")
        assert gap["missing"], gap
    finally:
        srv.stop()


def test_a_clipped_quote_says_it_is_clipped():
    text = ("research the best standing desks under 300 dollars and write it "
            "up before friday with a comparison table in the message")
    phrase = A._stated_phrase(text, "300 dollars")
    assert phrase.startswith("...") or phrase.endswith("..."), phrase
    assert "300 dollars" in phrase


def test_a_whole_clause_is_quoted_without_marks():
    phrase = A._stated_phrase("the flight is 6pm", "6pm")
    assert phrase == "the flight is 6pm", phrase


def test_the_first_message_of_a_fresh_chat_is_not_called_lost(tmp_path):
    """The case the owner hit live: one message, a task started from it, and
    the line arrives at +0.19s - before anything has had a chance to fail.
    Driven through a real turn, because that is where it was said."""
    from test_core import run

    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("delegate_task", {
            "title": "Best standing desks under 300 dollar",
            "brief": "research the best standing desks under 300 dollars and "
                     "write it up"})]},
        {"content": "Researching that now."},
    ], "worker": [{"content": "done"}]})
    try:
        run(app.handle({"text": "research the best standing desks under 300 "
                                "dollars and write it up",
                        "message_id": 1}))
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "did not keep" not in said, said
        # and the turn really did start the work, so the absence means
        # something rather than a turn that never ran
        assert app.store.db.execute(
            "SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    finally:
        srv.stop()
