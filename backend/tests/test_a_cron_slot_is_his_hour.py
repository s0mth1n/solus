"""A scheduled job fires at his hour, not the box's (main 12-16).

The box runs UTC; he reads Asia/Calcutta. _job_due computed the cron slot with
cron_next(expr, after=...) and no zone, so the slot was whatever the host's
clock said: a "0 7 * * *" job fired at 07:00 UTC, which is 12:30 for him. The
fix is the zone the config already carries.

The test pins the decision, not the code: the same job, the same now, and the
answer flips if the zone is dropped.
"""
import time

import pytest

from test_core import make_app


@pytest.fixture(autouse=True)
def _box_in_utc(monkeypatch):
    """The live box runs UTC and he reads Asia/Calcutta. Without this the
    sandbox's own zone decides, and a test that agrees with the code proves
    nothing about the disagreement it exists for."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    # PUT BACK WHAT WAS THERE, NOT WHAT IS LEFT (12-18). This used to delete
    # TZ outright, so a shell that had TZ=Asia/Calcutta lost it for the rest
    # of the process: the next test that reads the local hour ran in UTC and
    # went red for a reason nothing in it mentioned. monkeypatch restores the
    # original value on its own; the only thing it cannot do is tell the C
    # library, so tzset() is called here and nowhere else.
    monkeypatch.undo()
    time.tzset()


def _ist(y, mo, d, h, mi=0):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo("Asia/Calcutta")
                    ).timestamp()


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    return app, srv


def test_a_seven_am_job_is_due_at_seven_his_time(tmp_path):
    app, srv = _app(tmp_path)
    try:
        job = {"cron": "0 7 * * *", "last_run": _ist(2026, 3, 1, 7),
               "grace_s": 3600}
        now = _ist(2026, 3, 2, 7, 1)          # one minute after 07:00 his time
        assert app._job_due(job, now) is True
    finally:
        srv.stop()


def test_the_same_job_is_not_due_when_the_box_reaches_seven(tmp_path):
    """07:00 UTC is 12:30 for him: the box's hour is not his hour."""
    app, srv = _app(tmp_path)
    try:
        job = {"cron": "0 7 * * *", "last_run": _ist(2026, 3, 1, 7),
               "grace_s": 3600}
        box_seven = _ist(2026, 3, 2, 12, 30)   # 07:00 UTC
        assert app._job_due(job, box_seven) is False
    finally:
        srv.stop()
