"""A time he says in words, with no day and no clock (main 12-17).

"remind me to call the bank around dinner" is a time. Driven on main, the
words parse to nothing, so the no-time default set it sixty minutes out and
kept his phrase in the text: a reminder at the wrong hour, presented as if
it were the one he asked for. The same for "this evening", "tonight",
"bedtime", "after lunch" - every moment people name without a clock.

A part of day is a time he gave. The hour for it is ours, and the reply says
which one so he can move it (the owner ruling that already governs "friday
morning").
"""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from solus import agent as ag
from test_core import make_app, run


def _at(app, hour, minute=0):
    return datetime(2026, 12, 17, hour, minute,
                    tzinfo=ZoneInfo(app.cfg.timezone)).timestamp()


def _clock(app, ts):
    return datetime.fromtimestamp(ts, ZoneInfo(app.cfg.timezone))


def test_a_part_of_day_on_its_own_is_a_time(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        now = _at(app, 15)
        # 15:00 on Thursday: the moments still ahead land today, the ones
        # already behind land tomorrow
        for phrase, day, hour, minute in [
                ("around dinner", 17, 20, 0),
                ("at dinner", 17, 20, 0),
                ("this evening", 17, 18, 0),
                ("evening", 17, 18, 0),
                ("after lunch", 18, 13, 30),
                ("before dinner", 17, 19, 30),
                ("bedtime", 17, 22, 0)]:
            got = ag._parse_when(phrase, app.cfg.timezone, now=now)
            assert got, phrase
            when = _clock(app, got[1])
            assert (when.day, when.hour, when.minute) == (day, hour, minute), \
                (phrase, when)
    finally:
        srv.stop()


def test_a_part_of_day_already_past_today_moves_to_tomorrow(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        got = ag._parse_when("around dinner", app.cfg.timezone,
                             now=_at(app, 22))
        assert got
        when = _clock(app, got[1])
        assert (when.day, when.hour) == (18, 20), when
    finally:
        srv.stop()


def test_the_reminder_lands_at_that_hour_and_says_which(tmp_path):
    """The path he walks: no clock, no day, and the ack names the hour it
    chose rather than handing him an hour from now."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app._local_now = lambda *a, **k: datetime(
        2026, 12, 17, 15, 0, tzinfo=ZoneInfo(app.cfg.timezone))
    try:
        async def go():
            await app.handle({"text": "remind me to call the bank around "
                                      "dinner", "message_id": 1})
            await asyncio.sleep(1.0)
        run(go())
        said = [t for k, t in app.tg.sent if k == "text"]
        rows = [dict(r) for r in app.store.db.execute(
            "SELECT due, text FROM reminders WHERE fired=0").fetchall()]
        assert rows, said
        when = _clock(app, rows[0]["due"])
        assert (when.day, when.hour) == (17, 20), (rows, said)
        assert any("dinner" in t for t in said), said
        # the ack names the hour it chose, through the one clock format
        assert any(app._clock_hm(rows[0]["due"]) in t for t in said), said
    finally:
        srv.stop()
