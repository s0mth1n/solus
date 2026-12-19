"""A fresh install's first nightly pass is tonight, not tomorrow night (#34).

`_job_due` asked cron for the slot after `now` when a job had never run, so the
slot it got back was always in the future, and `last_run is None` refused it
outright. A box installed at 19:03 with `memory.nightly_hour: 19` waited until
19:00 the next day: the day fold, the week fold, the dream pass, the prune and
the photo sweep all lost a day, and the 20-hour catch-up grace never applied
because there was no slot behind it to catch up on.

A first run is the one case where catching up matters most - a fresh install is
a box that was down for its whole history - so the slot is asked for from the
start of the lookback rather than from `now`, and then held to the same grace
test a late run gets.

The tests pin the decision, not the code: the same job and the same clock, and
the first one flips if the lookback is dropped.
"""
import time

import pytest

from test_core import make_app


@pytest.fixture(autouse=True)
def _box_in_utc(monkeypatch):
    """His hour, not the box's. Without this the sandbox's own zone decides
    what the cron slot means, and the test would agree with whatever the code
    happened to do."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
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


def _nightly(grace=20 * 3600):
    """The job `_jobs_spec` writes for a box with memory.nightly_hour 19 and
    catch-up on, on a store that has never run it."""
    return {"name": "nightly_prune", "cron": "0 19 * * *",
            "interval_s": None, "grace_s": float(grace), "last_run": None}


def test_a_fresh_install_whose_slot_just_passed_is_due(tmp_path):
    """Installed at 19:03 with the nightly hour 19: the first pass runs now,
    inside the grace, instead of waiting a day."""
    app, srv = _app(tmp_path)
    try:
        assert app._job_due(_nightly(), _ist(2026, 12, 19, 19, 3)) is True
    finally:
        srv.stop()


def test_a_fresh_install_older_than_the_grace_is_not_due(tmp_path):
    """A slot 23 hours past is outside the 20-hour window, so a box that
    comes up that late skips to the next one rather than firing at once."""
    app, srv = _app(tmp_path)
    try:
        assert app._job_due(_nightly(), _ist(2026, 12, 20, 18, 0)) is False
    finally:
        srv.stop()


def test_a_fresh_install_before_the_slot_waits_for_it(tmp_path):
    """Installed at 18:00: an hour to go, so nothing runs yet."""
    app, srv = _app(tmp_path)
    try:
        assert app._job_due(_nightly(), _ist(2026, 12, 19, 18, 0)) is False
    finally:
        srv.stop()


def test_with_catch_up_off_a_fresh_install_does_not_run_late(tmp_path):
    """The lookback must not become a catch-up nobody asked for: with
    memory.nightly_catch_up off the grace is zero, and a slot three minutes
    past is still not due."""
    app, srv = _app(tmp_path)
    try:
        assert app._job_due(_nightly(grace=0), _ist(2026, 12, 19, 19, 3)) \
            is False
    finally:
        srv.stop()


def test_a_fresh_install_does_not_pull_a_weekly_job_in_midweek(tmp_path):
    """The same lookback must not reach back to Sunday for a job that runs
    weekly: on a Monday a box with no backup yet still waits for its slot."""
    app, srv = _app(tmp_path)
    try:
        job = {"name": "weekly_backup", "cron": "30 3 * * 0",
               "interval_s": None, "grace_s": 86400.0, "last_run": None}
        assert app._job_due(job, _ist(2026, 3, 2, 10, 0)) is False
    finally:
        srv.stop()


def test_a_job_that_has_run_is_decided_exactly_as_before(tmp_path):
    """The control: the change is about `last_run is None` only. Yesterday's
    slot inside the grace is still due, and the same slot outside it is not."""
    app, srv = _app(tmp_path)
    try:
        job = _nightly()
        job["last_run"] = _ist(2026, 12, 18, 19, 0)
        assert app._job_due(job, _ist(2026, 12, 19, 19, 3)) is True
        assert app._job_due(job, _ist(2026, 12, 20, 18, 0)) is False
    finally:
        srv.stop()
