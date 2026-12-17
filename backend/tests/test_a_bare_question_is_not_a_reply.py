"""The strip may not leave a question where the sentence it removed was the
only thing that said the reminder had been booked - and it must still strip a
remainder that states a setting of its own.

Two directions, because only one of them was held: gate 3 showed that a guard
firing on ANY question stayed green, and that forcing _states to False stayed
green, so "asks and states something" was pinned by nothing. That is the half
where a real reply could lose its substance.
"""
import asyncio

from test_core import make_app
from solus.agent import _strip_reminder_ack

ANSWER = ("Reminder set for 12:30 PM today. "
          "Want me to move it to a specific time?")


def test_the_strip_never_leaves_a_bare_question(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": ANSWER}]})
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": "remind me to check the box at 12:30",
             "message_id": 1}), 30))
        texts = [t for k, t in app.tg.sent if k == "text"]
        rows = app.store.db.execute("SELECT text FROM reminders").fetchall()
        assert rows, "the reminder was not written at all"
        assert not any(str(t).strip().lower().startswith("want me to")
                       for t in texts), (
            "a bare question went out where the strip removed the only "
            "sentence that said it was booked: " + repr(texts))
    finally:
        srv.stop()


def test_a_remainder_that_states_a_setting_is_still_stripped():
    """THE OTHER DIRECTION (12-17). A remainder that asks AND states a setting
    of its own is a real reply, so the repeated ack goes and the substance
    stays. Without this, a guard that fired on any question would pass every
    test in the file while quietly keeping the ack every time he asked
    something - and _states forced to False would do the same."""
    assert _strip_reminder_ack(
        "Reminder set for 12:30. I've set one for 7 as well. Anything else?"
    ) == "I've set one for 7 as well. Anything else?"
