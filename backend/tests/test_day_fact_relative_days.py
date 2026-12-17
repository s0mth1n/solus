"""A relative day is anchored on when the message arrived (12-17).

Main's C9 row taught the composer to read "next monday", "tomorrow" and the
rest by handing the phrase to solus/dates.py. That resolver is right; the
question this row answers is *which day it is asked about*. The composer
asked it for `self._local_now()`, the clock at the moment the row is built,
so a message sent at 23:59 and processed at 00:01 wrote the wrong day - the
kind of off-by-one that only ever happens at midnight, and never on a warm
box at midday.

The turn now records `_arrived_at` at the top of `handle()` (the transport's
own timestamp when it hands one over, otherwise the instant it landed) and
the composer and the correction path ask the resolver about that date.

Pinned here: the arrival seam itself, and the phrasings that must stay
unread - "today" (main's decision: this path writes a date that comes back
later as a fact, so a word about now does not belong in it), "yesterday",
and a state said with a day ("I'm tired today").
"""
import asyncio
import datetime

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 20,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, text, mid=1, ts=None):
    """ts is the transport's arrival stamp, the seam the anchor reads."""
    item = {"text": text, "message_id": mid, "chat_id": 555}
    if ts is not None:
        item["ts"] = ts

    async def go():
        await app.handle(item)
        await asyncio.sleep(0.2)

    run(go())


def _rows(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory ORDER BY id")]


def _day(app, days_ahead=0):
    d = app._local_now().date() + datetime.timedelta(days=days_ahead)
    return f"{d.strftime('%A')} {d.strftime('%-d %b %Y')}"


def test_a_plan_said_as_tomorrow_is_stored(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "dinner is tomorrow")
    assert _rows(app) == [f"the dinner is on {_day(app, 1)}"], _rows(app)
    srv.stop()


def test_tomorrow_is_anchored_on_arrival_not_on_the_clock(tmp_path):
    """Sent at 23:59, processed after midnight: the row must be the day he
    meant, not the next one."""
    app, srv = _app(tmp_path)
    yesterday = app._local_now().date() - datetime.timedelta(days=1)
    arrived = datetime.datetime.combine(yesterday, datetime.time(23, 59))
    _send(app, "dinner is tomorrow",
          ts=arrived.replace(tzinfo=app._local_now().tzinfo).timestamp())
    assert _rows(app) == [f"the dinner is on {_day(app)}"], _rows(app)
    assert _rows(app) != [f"the dinner is on {_day(app, 1)}"], _rows(app)
    srv.stop()


def test_a_weekday_is_anchored_on_arrival_too(tmp_path):
    app, srv = _app(tmp_path)
    yesterday = app._local_now().date() - datetime.timedelta(days=1)
    arrived = datetime.datetime.combine(yesterday, datetime.time(23, 59))
    _send(app, "the shoot is next monday",
          ts=arrived.replace(tzinfo=app._local_now().tzinfo).timestamp())
    from_arrival = yesterday + datetime.timedelta(
        days=(0 - yesterday.weekday()) % 7 or 7)
    want = f"{from_arrival.strftime('%A')} {from_arrival.strftime('%-d %b %Y')}"
    assert _rows(app) == [f"the shoot is on {want}"], _rows(app)
    srv.stop()


def test_today_is_not_read_as_a_future_plan(tmp_path):
    """Main's decision, pinned: this path writes a date that comes back later
    as a fact, so a word that means now does not go in it."""
    app, srv = _app(tmp_path)
    _send(app, "the shoot is today")
    assert _rows(app) == [], _rows(app)
    srv.stop()


def test_yesterday_is_not_read_as_a_plan(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "the shoot was yesterday")
    assert _rows(app) == [], _rows(app)
    srv.stop()


def test_a_state_said_with_today_is_not_a_plan(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "I'm tired today")
    assert _rows(app) == [], _rows(app)
    srv.stop()
