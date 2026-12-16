"""A time anchored to an event he named, with no clock (main 12-17).

"remind me to print my boarding pass before my flight" is a time. Nothing on
main looks the flight up, and nothing asks: the sixty-minute default set the
reminder an hour from now and said it was set, so the reminder arrived hours
before or after the flight and he had no way to tell from the reply.

An event he names is a time he meant. Where the event cannot be read from
what Solus holds, the honest answer is one line asking for the clock - never
an hour he did not ask for, presented as his.
"""
import asyncio

from test_core import make_app, run


def _drive(tmp_path, text):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        async def go():
            await app.handle({"text": text, "message_id": 1})
            await asyncio.sleep(1.0)
        run(go())
        said = [t for k, t in app.tg.sent if k == "text"]
        rows = [dict(r) for r in app.store.db.execute(
            "SELECT due, text FROM reminders WHERE fired=0").fetchall()]
        return said, rows
    finally:
        srv.stop()


def test_before_a_flight_asks_for_the_time_instead_of_guessing(tmp_path):
    said, rows = _drive(
        tmp_path, "remind me to print my boarding pass before my flight")
    assert rows == [], said
    assert any("does your flight leave" in t for t in said), said
    assert any("?" in t for t in said), said
    # and it never claims to be set
    assert not any("Set for" in t for t in said), said


def test_after_work_is_the_same_question(tmp_path):
    said, rows = _drive(tmp_path, "remind me to call the gym after work")
    assert rows == [], said
    # a verb a person would use, not a template: "What time is your work?"
    # is a form, not a question (gate 12-17)
    assert any("finish work" in t for t in said), said
    assert not any("What time is your work" in t for t in said), said


def test_a_thing_outside_the_known_list_is_still_an_anchor(tmp_path):
    """"after my haircut" is the same harm as "around dinner": a moment he
    named, not an hour from now (gate 12-17)."""
    said, rows = _drive(tmp_path, "remind me to text Ravi after my haircut")
    assert rows == [], said
    assert any("haircut" in t.lower() for t in said), said
    assert any("?" in t for t in said), said
