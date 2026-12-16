"""Paused jobs are listed, and /resume <id> puts one back on the clock.

/schedules asked the store for active jobs only, so a job that stopped
itself at the daily fire cap vanished from the one place chat could see it:
he could not name it, could not see why it stopped, and could not resume it.
/resume ignored any id it was given and answered the global pause instead,
so "resume 3" reported "It was not paused." about a job that was.

The listing now carries the row's real state, and the resume rules are the
/v1 cron API's rather than a second set.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_a_paused_schedule_is_listed(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        app.store.schedule_set_active(sid, False)
        run(app._command("/schedules", {"message_id": 1}))
        said = _said(app)
        assert f"#{sid}" in said, said
        assert "paused" in said, said
        assert "check the train" in said, said
    finally:
        srv.stop()


def test_a_job_stopped_at_the_fire_cap_is_listed_with_its_reason(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 60, "check the train")
        cap = type(app.store).DAILY_FIRE_CAP
        type(app.store).DAILY_FIRE_CAP = 1
        try:
            assert app.store.schedule_fired(sid, 1800) is True    # first fire
            assert app.store.schedule_fired(sid, 1800) is False   # capped
        finally:
            type(app.store).DAILY_FIRE_CAP = cap
        run(app._command("/schedules", {"message_id": 1}))
        said = _said(app)
        assert f"#{sid}" in said, said
        assert "paused" in said and "daily fire cap" in said, said
    finally:
        srv.stop()


def test_an_active_schedule_still_shows_its_next_fire(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        run(app._command("/schedules", {"message_id": 1}))
        said = _said(app)
        assert f"#{sid}" in said and "next " in said, said
        assert "paused" not in said, said
    finally:
        srv.stop()


def test_resume_puts_a_paused_job_back_on_the_clock(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        app.store.schedule_set_active(sid, False)
        assert run(app._command(f"/resume {sid}", {"message_id": 1})) is True
        said = _said(app)
        assert "resumed" in said and "check the train" in said, said
        assert app.store.schedule_get(sid)["active"] == 1
        run(app._command("/schedules", {"message_id": 2}))
        assert "paused" not in _said(app), _said(app)
    finally:
        srv.stop()


def test_resume_says_when_the_job_was_not_paused(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        run(app._command(f"/resume {sid}", {"message_id": 1}))
        assert _said(app) == f"Schedule {sid} is not paused."
    finally:
        srv.stop()


def test_resume_refuses_a_one_time_job_whose_time_has_passed(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(None, time.time() - 600, "one off")
        app.store.schedule_set_active(sid, False)
        run(app._command(f"/resume {sid}", {"message_id": 1}))
        said = _said(app)
        assert "one-time" in said and "resumed" not in said, said
        assert app.store.schedule_get(sid)["active"] == 0
    finally:
        srv.stop()


def test_resume_with_no_id_is_still_the_global_pause(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/resume", {"message_id": 1}))
        assert _said(app) == "It was not paused."
    finally:
        srv.stop()
