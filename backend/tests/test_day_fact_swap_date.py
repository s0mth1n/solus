"""A corrected day carries the corrected day's date, in the day's own case.

Measured on 12-16: "the shoot is on friday" then "i meant sunday not friday
for the shoot" left the live row "the shoot is on sunday 18 Dec 2026" - the
day he said, the date of the day it replaced, and lower case because the swap
took the word from his message as typed. A corrected fact that keeps the old
date is a wrong fact he reads back.

The one-day branch already recomputed the date through _swap_date; the branch
that takes "new day, old day" did the word swap alone.
"""
import asyncio

from stick.agent import _next_weekday_on
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 12,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, texts):
    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.3)
    run(go())
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]


def test_a_two_day_correction_takes_the_new_days_date(tmp_path):
    app, srv = _app(tmp_path)
    live = _send(app, ["the shoot is on friday",
                       "i meant sunday not friday for the shoot"])
    want = _next_weekday_on("sunday", app._local_now().date())
    srv.stop()
    assert len(live) == 1, live
    assert live[0] == "the shoot is on Sunday " + want, live


def test_the_corrected_day_is_capitalised_like_the_row_it_replaces(tmp_path):
    app, srv = _app(tmp_path)
    live = _send(app, ["the shoot is on friday",
                       "i meant sunday not friday for the shoot"])
    srv.stop()
    assert "sunday" not in live[0], live
    assert "Sunday" in live[0], live


def test_the_old_date_does_not_survive_the_swap(tmp_path):
    app, srv = _app(tmp_path)
    live = _send(app, ["the shoot is on friday",
                       "i meant sunday not friday for the shoot"])
    friday = _next_weekday_on("friday", app._local_now().date())
    srv.stop()
    assert friday not in live[0], live


def _send_with_replies(app, texts):
    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.3)
    run(go())
    return [b for k, b in app.tg.sent if k == "text"]


def test_the_reply_names_the_corrected_day_and_its_date(tmp_path):
    """"ok" leaves him with his own words and no confirmation of what was
    recorded. When the day path has retired a row, the sentence saying what
    changed is said whatever the model wrote (main 12-16)."""
    app, srv = _app(tmp_path)
    said = _send_with_replies(app, ["the shoot is on friday",
                                    "i meant sunday not friday for the shoot"])
    want = _next_weekday_on("sunday", app._local_now().date())
    srv.stop()
    assert said[-1] != "ok", said
    assert "Sunday" in said[-1] and want in said[-1], said[-1]


def test_the_correction_sentence_does_not_leak_into_the_next_turn(tmp_path):
    """The sentence is one turn's. Both the line and the applied flag reset
    with the turn, so a later answer is never the previous correction."""
    app, srv = _app(tmp_path)
    said = _send_with_replies(app, ["the shoot is on friday",
                                    "i meant sunday not friday for the shoot",
                                    "what is the weather in pune"])
    srv.stop()
    assert "Changed it" in said[1], said
    assert "Changed it" not in said[2], said[2]
