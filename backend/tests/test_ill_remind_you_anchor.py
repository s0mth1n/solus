"""A reply that promises a reminder has to have one behind it.

"remind me before my flight to check in" names an event, not a clock. The
product knows how to ask for that clock (the anchor question), but the
guard that strips an unbacked claim matched on the NOUN "reminder" only, so
the model's natural promise - "Done, I'll remind you before your flight" -
went out untouched with no reminder, no schedule and no question. He is
told it is set and nothing will fire.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)


def _turn(tmp_path, msg, steps):
    app, srv = make_app(tmp_path, {"front": list(steps), "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    # ts=None means "now"; a ts must be formatted as that instant, because
    # app._clock_hm goes through this clock. Returning NOW for every ts made
    # the ack name the fake now (09:05) for a reminder due at 06:00.
    app._local_now = lambda ts=None: NOW if ts is None else \
        datetime.fromtimestamp(ts, IST)
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)
        return True
    app._say = say

    async def go():
        await app.handle({"text": msg, "message_id": 1})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, said


def test_a_promise_with_nothing_behind_it_is_not_sent(tmp_path):
    app, said = _turn(
        tmp_path, "remind me before my flight to check in",
        [{"content": "Done - I'll remind you before your flight."}])
    body = " ".join(said)
    assert "i'll remind you" not in body.lower(), body
    assert app.store.reminders_upcoming(5) == []
    assert app.store.schedules_all() == []


def test_the_anchor_gets_the_question_a_person_would_ask(tmp_path):
    app, said = _turn(
        tmp_path, "remind me before my flight to check in",
        [{"content": "Done - I'll remind you before your flight."}])
    body = " ".join(said)
    assert "flight" in body.lower(), body
    assert "?" in body, body
    assert "did not go through" not in body.lower(), body


def test_a_backed_promise_is_left_alone(tmp_path):
    steps = [{"tool_calls": [("set_reminder",
                              {"when": "tomorrow 6am", "text": "check in"})]},
             {"content": "I'll remind you at 6am tomorrow."}]
    app, said = _turn(tmp_path, "remind me tomorrow at 6am to check in", steps)
    body = " ".join(said)
    assert "6:00 am" in body.lower() or "06:00" in body, body
    assert "did not go through" not in body.lower(), body
    assert len(app.store.schedules_all()) == 1 or \
        app.store.reminders_upcoming(5), "nothing was set"
