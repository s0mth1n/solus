"""Recurrence in his words: "every second Tuesday", "the first of each
month", "every other week".

Cron cannot say "every second Tuesday", so a biweekly job is stored as a
14-day interval that starts on the weekday he named - which keeps it on
that weekday - and a day-of-month job is stored as the cron expression it
literally is. Both survive a restart because the store holds the cadence.
"""
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
WED_6PM = datetime(2026, 12, 16, 18, 0, tzinfo=IST)   # a Wednesday


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: WED_6PM
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    return app, srv


def _row(app):
    return app.store.db.execute(
        "SELECT * FROM schedules ORDER BY id DESC LIMIT 1").fetchone()


def _fire(app, row):
    return datetime.fromtimestamp(row["next_due"], IST)


def test_every_second_tuesday_is_a_fortnight_on_tuesdays(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every second tuesday at 9am",
                                     "check the boiler")
        assert out.startswith("scheduled"), out
        row = _row(app)
        assert row["every_seconds"] == 14 * 86400
        assert _fire(app, row) == datetime(2026, 12, 22, 9, 0, tzinfo=IST)
        assert _fire(app, row).strftime("%A") == "Tuesday"
    finally:
        srv.stop()


def test_the_cadence_is_a_fortnight_from_the_fire(tmp_path):
    """What the store guarantees, stated so nobody reads it as more.

    A biweekly job is a 14-day interval, and an interval job advances from
    the moment it fires (schedule_fired slides from now, not from the slot).
    So the first fire is the Tuesday he named, and each later fire is a
    fortnight after the previous one actually ran - a fire that runs late
    slides the cadence with it, the same way every-N jobs already do. Cron
    cannot express week parity, so this is the honest approximation."""
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every second tuesday at 9am",
                               "check the boiler")
        row = _row(app)
        assert datetime.fromtimestamp(row["next_due"], IST) \
            .strftime("%A") == "Tuesday"
        assert app.store.schedule_fired(row["id"], row["every_seconds"],
                                        tz="Asia/Kolkata")
        after = app.store.schedule_get(row["id"])
        assert abs((after["next_due"] - time.time()) - 14 * 86400) < 120
    finally:
        srv.stop()


def test_every_other_monday(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every other monday at 7am", "check the boiler")
        row = _row(app)
        assert row["every_seconds"] == 14 * 86400
        assert _fire(app, row) == datetime(2026, 12, 21, 7, 0, tzinfo=IST)
    finally:
        srv.stop()


def test_every_other_week_keeps_the_clock_time(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("every other week at 7am", "check the boiler")
        row = _row(app)
        assert row["every_seconds"] == 14 * 86400
        assert _fire(app, row) == datetime(2026, 12, 17, 7, 0, tzinfo=IST)
    finally:
        srv.stop()


def test_the_first_of_each_month_is_a_cron_day(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("the first of each month at 9am",
                                     "send the rent receipt")
        assert out.startswith("scheduled") and "cron 0 9 1 * *" in out, out
        row = _row(app)
        assert row["cron"] == "0 9 1 * *"
        assert _fire(app, row) == datetime(2027, 1, 1, 9, 0, tzinfo=IST)
    finally:
        srv.stop()


def test_a_numeric_day_of_month(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("the 15th of every month at 8:30am",
                               "pay the broadband")
        row = _row(app)
        assert row["cron"] == "30 8 15 * *"
        assert _fire(app, row) == datetime(2027, 1, 15, 8, 30, tzinfo=IST)
    finally:
        srv.stop()


def test_a_bare_every_other_day_asks_for_the_time(tmp_path):
    app, srv = _app(tmp_path)
    try:
        for phrase in ("every other tuesday", "every second week"):
            out = app.schedule_from_text(phrase, "check the boiler")
            assert out == ("error: no time given - ask him what time, "
                           "don't guess one."), (phrase, out)
    finally:
        srv.stop()
