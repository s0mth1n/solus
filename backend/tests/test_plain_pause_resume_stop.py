"""Stop, pause and resume in plain words, read before any model call (12-19).

Stick has no commands (docs/VISION.md). The controls that must never be missed
are read deterministically: no model call is made, and each one works while a
task is running.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402


def run(c):
    return asyncio.run(c)


TITLE = "PDF comparing Restic and Borg"


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _status(app, tid):
    return app.store.task_get(tid)["status"]


def _say(app, text, mid):
    run(app.handle({"text": text, "message_id": mid}))


def test_pause_everything_pauses_automatic_work_and_leaves_the_task(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create(TITLE, "brief")
    try:
        _say(app, "pause everything", 1)
        assert app.paused
        assert _status(app, tid) == "running"
        assert any(t.startswith("Paused.") for t in _texts(app)), app.tg.sent
        assert srv.requests == [], "a pause must not wait on a model"
    finally:
        srv.stop()


def test_stopping_the_scheduled_jobs_is_a_pause_not_a_stop(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create(TITLE, "brief")
    try:
        _say(app, "stop the scheduled jobs", 2)
        assert app.paused
        assert _status(app, tid) == "running"
    finally:
        srv.stop()


def test_carry_on_lifts_the_pause_in_plain_words(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        _say(app, "pause the schedules", 3)
        assert app.paused
        _say(app, "carry on with the schedules", 4)
        assert not app.paused
        assert any(t.startswith("Back on") for t in _texts(app)), app.tg.sent
        assert srv.requests == []
    finally:
        srv.stop()


def test_resume_with_nothing_paused_says_so(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        _say(app, "resume everything", 5)
        assert "Nothing was paused." in _texts(app), app.tg.sent
    finally:
        srv.stop()


def test_a_plain_stop_ends_the_running_task_before_any_model(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create(TITLE, "brief")
    try:
        _say(app, "stop", 6)
        assert _status(app, tid) != "running"
        assert _texts(app), app.tg.sent
        assert srv.requests == []
    finally:
        srv.stop()


def test_a_bare_resume_lifts_a_pause(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        _say(app, "pause everything", 8)
        _say(app, "resume", 9)
        assert not app.paused
    finally:
        srv.stop()


def test_pause_in_other_words_stays_ordinary_text(tmp_path):
    """'pause the video' names nothing of Stick's: it is a request for the
    model, not a pause."""
    app, srv = make_app(tmp_path, [{"content": "Which video do you mean?"}])
    try:
        _say(app, "pause the video", 7)
        assert not app.paused
    finally:
        srv.stop()
