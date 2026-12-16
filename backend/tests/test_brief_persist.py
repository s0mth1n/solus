"""A setting a command writes survives a restart (12-16).

/brief 7:30 reported 07:30 and saved it. A fresh app on the same data
directory reported 08:00, because the handler wrote brief_at to the store and
both readers - the scheduler and the status line - read the config default.
The setting saved and then forgot, and he would only find out by noticing the
wrong time.

One method now decides the brief time: the store is his override, the config
is what a deploy ships. The scheduler and the status line both ask it.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_a_brief_time_survives_a_restart(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/brief 7:30", {"message_id": 1}))
        assert _said(app) == "Daily brief at 07:30."
    finally:
        srv.stop()
    # the same data directory, a brand new app: the deploy default is 08:00
    app2, srv2 = _app(tmp_path)
    try:
        run(app2._command("/brief", {"message_id": 1}))
        assert "07:30" in _said(app2), _said(app2)
        assert app2.brief_time() == (7, 30)
    finally:
        srv2.stop()


def test_the_store_wins_and_the_config_is_only_the_default(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.cfg.brief_hour, app.cfg.brief_minute = 8, 0
        app.store.kv_set("brief_at", "07:30")
        assert app.brief_time() == (7, 30)
        # a value that is not a time falls back to the default rather than
        # becoming an hour nobody can act on
        app.store.kv_set("brief_at", "junk")
        assert app.brief_time() == (8, 0)
        app.store.kv_set("brief_at", "")
        assert app.brief_time() == (8, 0)
    finally:
        srv.stop()


def test_the_scheduler_fires_on_the_stored_time(tmp_path):
    app, srv = _app(tmp_path)
    try:
        noon = app._local_now().replace(hour=12, minute=0, second=0,
                                        microsecond=0)
        ts = noon.timestamp()
        app.store.kv_set("brief_last", "")
        app.store.kv_set("brief_at", "11:00")
        assert app._brief_due(ts) is True
        app.store.kv_set("brief_at", "13:00")
        assert app._brief_due(ts) is False
    finally:
        srv.stop()
