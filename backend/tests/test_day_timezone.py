"""His date, not the box's date.

Measured on main 88ffcfab before this row: with his clock at Saturday 19 Dec
2026 00:30 IST (the box on UTC, still Friday 18 Dec), the day fact stored "the
visa appointment is on Saturday 26 Dec 2026" and `_asked_values`, the helper
that checks whether a correction took effect, expected **19 Dec** - the
Saturday after the box's Friday. Two parts of the same lane disagreed about
which Saturday "saturday" meant, and the one that was wrong was the one that
judges whether his correction landed.

The date a correction is checked against is the date the day fact composed
from: `_local_now()`, the configured zone, never `date.today()`.
"""
import datetime as _dt

from test_core import make_app
from solus.agent import Solus  # noqa: F401  (keeps the import path honest)

IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))


def _app(tmp_path, zone="Asia/Calcutta"):
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 4,
                                   "worker": [{"content": "done"}] * 4})
    app.cfg.timezone = zone
    return app, srv


def _pin_his_clock(app, when):
    """His clock at `when`, leaving the process clock where it is: the point
    of the row is that the two can be on different dates."""
    app._local_now = lambda ts=None: when


def _a_saturday_far_from_today():
    """A Saturday at least three weeks from the process date, so the box's
    date and his date are never the same week whatever day the suite runs."""
    today = _dt.date.today()
    return today + _dt.timedelta(days=(5 - today.weekday()) % 7 + 21)


def test_a_correction_is_checked_against_his_date_not_the_boxs(tmp_path):
    app, srv = _app(tmp_path)
    sat = _a_saturday_far_from_today()
    his = _dt.datetime(sat.year, sat.month, sat.day, 0, 30, tzinfo=IST)
    _pin_his_clock(app, his)

    line = app._day_fact("the visa appointment is on saturday")
    srv.stop()
    # today is Saturday for him, so the fact is the Saturday a week out
    assert f"Saturday {(sat + _dt.timedelta(days=7)).day} " in line, line

    vals = app._asked_values("move it to saturday", "")
    got = [v for v in vals if v[0].startswith("saturday")]
    assert got, vals
    assert (sat + _dt.timedelta(days=7)).isoformat() in str(got[0]), (got, sat)


def test_the_prompt_states_the_utc_instant_beside_his_time(tmp_path):
    """nod's shape: his local time AND the UTC instant, both given, so a
    conversion for another city is arithmetic on a value, never recall."""
    from test_core import run
    app, srv = _app(tmp_path)
    his = _dt.datetime(2026, 12, 19, 0, 30, tzinfo=IST)   # 19:00 UTC on the 18th
    _pin_his_clock(app, his)
    run(app.handle({"text": "what's on today", "message_id": 940}))
    srv.stop()
    system = str((srv.requests[0].get("messages") or [{}])[0].get("content", ""))
    assert "the time in his zone is 00:30, which is 2026-12-18 19:00 UTC" \
        in system, system[:400]
    assert "Asia/Calcutta" in system, system[:400]
