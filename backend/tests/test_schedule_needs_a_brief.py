"""A job with nothing to do is not a job.

Both doors - the chat tool and the app's /v1/cron - accepted an empty
brief: {"when": "in 30 minutes", "text": ""} created a live job that would
fire, spend a model call on nothing and answer nothing. The app is a plain
JSON endpoint, so this is one request away; the model can produce it too.
The refusal is shared, in _schedule_check, so both doors say the same
thing.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    return app, srv


def test_the_app_refuses_a_job_with_no_brief(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app._cron_control(
            'cron_create:{"when": "in 30 minutes", "text": ""}')
        assert out.get("ok") is False, out
        assert "text" in str(out.get("error", "")).lower(), out
        assert app.store.schedules_all() == [], app.store.schedules_all()
    finally:
        srv.stop()


def test_the_app_refuses_whitespace_as_a_brief(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app._cron_control(
            'cron_create:{"when": "in 30 minutes", "text": "   "}')
        assert out.get("ok") is False, out
        assert app.store.schedules_all() == []
    finally:
        srv.stop()


def test_the_chat_path_refuses_it_too(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("in 30 minutes", "  ")
        assert out.startswith("error"), out
        assert app.store.schedules_all() == []
    finally:
        srv.stop()
