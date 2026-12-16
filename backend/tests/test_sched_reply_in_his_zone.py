"""Every reply that names a job's next fire names it in HIS zone.

_sched_name rendered next_due with time.localtime, which is the process
zone. The live box runs UTC and he lives at +05:30, so the list, a delete,
a pause and a resume all named the next fire five and a half hours off -
the same wrong clock that put "7:30" reminders out by 5:30 until 12-16.
"""
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    sid = app.store.schedule_add(None,
                                 datetime(2026, 12, 17, 17, 0,
                                          tzinfo=IST).timestamp(),
                                 "check the water filter", creator="owner")
    return app, srv, sid


def test_the_list_names_the_next_fire_in_his_zone(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    app, srv, sid = _app(tmp_path)
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        out = tools._list_schedules({}, ctx, None)
        assert "17:00" in out, out
        assert "11:30" not in out, f"rendered in UTC: {out}"
    finally:
        srv.stop()


def test_a_delete_names_the_next_fire_in_his_zone(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    app, srv, sid = _app(tmp_path)
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        out = tools._sched_name(app.store.schedule_get(sid),
                                getattr(app.cfg, "timezone", None))
        assert "17:00" in out, out
        assert "11:30" not in out, f"rendered in UTC: {out}"
    finally:
        srv.stop()
