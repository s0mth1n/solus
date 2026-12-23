"""Moving a job "an hour later" moves IT, not the clock.

A person's way to move a job is relative to the job: "an hour later",
"30 minutes later", "half an hour earlier", "a day later". The move path
handed the phrase to _parse_when, which reads "in 30 minutes" against now
and does not read "later" at all, so the natural phrasing was refused with
"could not read the time" - and the one relative phrasing that did work
("in 30 minutes") moved it to half an hour from now, which is a different
fire from half an hour after its own.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)
FIRE = datetime(2026, 12, 18, 7, 30, tzinfo=IST)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    sid = app.store.schedule_add(None, FIRE.timestamp(), "check the tank",
                                 cron="30 7 * * *", creator="owner")
    return app, srv, sid


def _move(app, when):
    ctx = tools.ToolContext(app.cfg, app.store)
    return tools._schedule_move({"when": when}, ctx, "check the tank",
                                app.store.schedule_get(
                                    app.store.schedules()[0]["id"]), app=app)


def _next(app):
    return datetime.fromtimestamp(
        app.store.schedule_get(app.store.schedules()[0]["id"])["next_due"],
        IST)


def test_an_hour_later_is_an_hour_after_its_own_fire(tmp_path):
    app, srv, sid = _app(tmp_path)
    try:
        out = _move(app, "an hour later")
        assert out.startswith("moved"), out
        assert _next(app) == datetime(2026, 12, 18, 8, 30, tzinfo=IST), _next(app)
    finally:
        srv.stop()


def test_half_an_hour_earlier(tmp_path):
    app, srv, sid = _app(tmp_path)
    try:
        out = _move(app, "half an hour earlier")
        assert out.startswith("moved"), out
        assert _next(app) == datetime(2026, 12, 18, 7, 0, tzinfo=IST), _next(app)
    finally:
        srv.stop()


def test_thirty_minutes_later_and_a_day_later(tmp_path):
    app, srv, sid = _app(tmp_path)
    try:
        assert _move(app, "30 minutes later").startswith("moved")
        assert _next(app) == datetime(2026, 12, 18, 8, 0, tzinfo=IST), _next(app)
        assert _move(app, "a day later").startswith("moved")
        assert _next(app) == datetime(2026, 12, 19, 8, 0, tzinfo=IST), _next(app)
    finally:
        srv.stop()


def test_a_relative_move_into_the_past_is_refused(tmp_path):
    app, srv, sid = _app(tmp_path)
    try:
        out = _move(app, "3 days earlier")
        assert out.startswith("error"), out
        assert "past" in out.lower(), out
        assert _next(app) == FIRE
    finally:
        srv.stop()


def test_a_plain_clock_still_moves_to_that_clock(tmp_path):
    app, srv, sid = _app(tmp_path)
    try:
        assert _move(app, "tomorrow 9am").startswith("moved")
        assert _next(app) == datetime(2026, 12, 18, 9, 0, tzinfo=IST), _next(app)
    finally:
        srv.stop()


def test_a_bare_later_asks_instead_of_guessing_an_hour(tmp_path):
    app, srv, sid = _app(tmp_path)
    try:
        out = _move(app, "later")
        assert out.startswith("error"), out
        assert "later or earlier than what" in out.lower(), out
        assert _next(app) == FIRE, "nothing should have moved"
    finally:
        srv.stop()
