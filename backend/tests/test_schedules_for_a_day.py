"""'What have I got on tomorrow' is a question about one day.

list_schedules took no arguments at all, so the answer to any day question
was the whole list - up to twenty jobs with their next fire rendered in his
zone - and the model was left to filter the dates itself. That is the
shape of a confident wrong answer: "nothing on tomorrow" when a job is on
tomorrow, or a job named as tomorrow when it is today. The day is resolved
here now, in his zone, and a recurring job counts for a day it fires in
even when its next fire is earlier.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)          # a Thursday


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    return app, srv


def _add(app, when, text, **kw):
    return app.store.schedule_add(
        kw.pop("every", None), when.timestamp(), text,
        creator="owner", **kw)


def _ctx(app):
    return tools.ToolContext(app.cfg, app.store)


def test_tomorrow_lists_only_tomorrow(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _add(app, datetime(2026, 12, 18, 8, 0, tzinfo=IST), "check the pump",
             cron="0 8 * * *")
        _add(app, datetime(2026, 12, 20, 9, 0, tzinfo=IST), "check the roof",
             cron="0 9 * * *")
        out = tools._list_schedules({"day": "tomorrow"}, _ctx(app), app)
        assert "check the pump" in out, out
        assert "check the roof" not in out, out
        assert "Fri 18 Dec" in out, out
    finally:
        srv.stop()


def test_today_lists_only_today(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _add(app, datetime(2026, 12, 17, 17, 0, tzinfo=IST), "check the tank",
             cron="0 17 * * *")
        _add(app, datetime(2026, 12, 18, 8, 0, tzinfo=IST), "check the pump",
             cron="0 8 * * *")
        out = tools._list_schedules({"day": "today"}, _ctx(app), app)
        assert "check the tank" in out and "check the pump" not in out, out
    finally:
        srv.stop()


def test_a_six_hourly_job_counts_for_tomorrow(tmp_path):
    """Its next fire is today at 15:05, and it fires tomorrow as well."""
    app, srv = _app(tmp_path)
    try:
        _add(app, datetime(2026, 12, 17, 15, 5, tzinfo=IST), "check the inbox",
             every=6 * 3600)
        out = tools._list_schedules({"day": "tomorrow"}, _ctx(app), app)
        assert "check the inbox" in out, out
    finally:
        srv.stop()


def test_a_paused_job_is_not_counted_but_is_named_as_paused(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = _add(app, datetime(2026, 12, 18, 8, 0, tzinfo=IST),
                   "check the pump", cron="0 8 * * *")
        app.store.schedule_set_active(sid, False)
        out = tools._list_schedules({"day": "tomorrow"}, _ctx(app), app)
        assert "nothing scheduled on Fri 18 Dec" in out, out
        assert "1 paused job" in out, out
    finally:
        srv.stop()


def test_no_day_is_still_the_whole_record(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _add(app, datetime(2026, 12, 18, 8, 0, tzinfo=IST), "check the pump",
             cron="0 8 * * *")
        _add(app, datetime(2026, 12, 20, 9, 0, tzinfo=IST), "check the roof",
             cron="0 9 * * *")
        out = tools._list_schedules({}, _ctx(app), app)
        assert "check the pump" in out and "check the roof" in out, out
        assert not out.startswith("on "), out
    finally:
        srv.stop()


def test_an_unreadable_day_says_what_it_can_read(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _add(app, datetime(2026, 12, 18, 8, 0, tzinfo=IST), "check the pump",
             cron="0 8 * * *")
        out = tools._list_schedules({"day": "someday-ish"}, _ctx(app), app)
        assert out.startswith("error:"), out
        assert "tomorrow" in out, out
    finally:
        srv.stop()


def test_the_day_is_the_apps_today_not_the_wall_clocks(tmp_path):
    """A box whose clock is out must not answer "tomorrow" with the wall
    clock's tomorrow. The app's clock is the one the rest of scheduling
    uses, so it is the one the day is resolved against."""
    app, srv = _app(tmp_path)
    try:
        later = datetime(2026, 12, 18, 9, 5, tzinfo=IST)   # app clock: Friday
        app._local_now = lambda ts=None: later
        _add(app, datetime(2026, 12, 19, 8, 0, tzinfo=IST), "check the pump",
             cron="0 8 * * *")
        out = tools._list_schedules({"day": "tomorrow"}, _ctx(app), app)
        assert "Sat 19 Dec" in out, out
        assert "check the pump" in out, out
    finally:
        srv.stop()
