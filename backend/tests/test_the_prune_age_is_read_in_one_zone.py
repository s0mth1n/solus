"""The prune's age is counted in the zone the owner reads, not the process's.

/status answers "did last night's prune happen" by comparing the recorded date
with now, and it did that with `time.mktime` on both sides. `_local_now()`
produces a wall clock in the CONFIGURED zone (`cfg.timezone`), while
`time.mktime` reads a struct_time in the PROCESS's zone. Where the two agree -
his phone, which runs IST and is configured IST - the count is right. Where
they disagree - every CI runner, which runs UTC against a config that says
Asia/Calcutta - the subtraction is off by the offset, and once the configured
date has rolled over past midnight the count is a day too large.

Measured on 2026-12-20 at aea5041c: `tests/test_prune_freshness.py` passed in
a default process zone, passed under TZ=Asia/Kolkata, and failed under TZ=UTC
and TZ=America/Los_Angeles, reading "5 days ago" for a date four days old.

These tests pin the disagreement rather than a date, so they cannot go stale
the way the thing they are testing did.
"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('solus/agent.py')


@pytest.fixture
def utc_process_zone():
    """The process zone every CI runner uses, whatever the config says."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def _four_days_ago_in_the_configured_zone(app) -> str:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo(app.cfg.timezone))
    return (now - timedelta(days=4)).date().isoformat()


def test_four_days_old_reads_as_four_days_in_a_utc_process(tmp_path, utc_process_zone):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        # the disagreement is the point: UTC process, IST config
        assert app.cfg.timezone == "Asia/Calcutta"
        four = _four_days_ago_in_the_configured_zone(app)
        app.store.kv_set("last_prune", four)
        run(app._command("/status", {"message_id": 1}))
        said = _said(app)
        assert f"prune: last ran {four} (4 days ago" in said, said
        assert "has not run since" in said, said
    finally:
        srv.stop()


def test_a_stored_timestamp_is_read_as_its_date(tmp_path, utc_process_zone):
    """A value with a time on it must not be a different answer from a date."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        four = _four_days_ago_in_the_configured_zone(app)
        app.store.kv_set("last_prune", f"{four}T18:42:00Z")
        run(app._command("/status", {"message_id": 1}))
        said = _said(app)
        assert "unreadable" not in said, said
        assert "(4 days ago" in said, said
    finally:
        srv.stop()
