"""The prune's date is written, and read, in the zone the owner reads.

THIS FILE IS THE ONLY GUARD ON THAT BUG, AND IT IS NOT REDUNDANT.

With `test_prune_freshness.py` corrected, that file no longer reds for the
reader's bug under a UTC process: it stores a date by hand, and with both ends
of main's old `time.mktime` arithmetic landing in the process zone they agree,
so the old reader passes it. The red that pins the zone bug lives here - three
of these four cases fail against main's `agent.py` - and deleting this file as
duplication deletes the guard with it.

/status answers "did last night's prune happen" by comparing the recorded date
with now. Two clocks were involved and only one of them was his:

- the night job recorded the date with `time.strftime("%Y-%m-%d")`, which is
  the PROCESS's date;
- the status line counted the age with `time.mktime` on both ends, where
  `_local_now()` produces a wall clock in the CONFIGURED zone (`cfg.timezone`)
  but `time.mktime` reads a struct_time in the PROCESS's zone.

Where the two zones agree - his phone, which runs IST and is configured IST -
nothing showed. Where they disagree - every CI runner, which runs UTC against a
config that says Asia/Calcutta - a prune that ran at 18:45Z on the 20th was
recorded as the 20th while his clock already said the 21st, and the age came
out a day too large once the configured date had rolled over.

Measured on 2026-12-20 at aea5041c: `tests/test_prune_freshness.py` passed in a
default process zone, passed under TZ=Asia/Kolkata, and failed under TZ=UTC and
TZ=America/Los_Angeles, reading "5 days ago" for a date four days old.

These tests pin the disagreement, not a date, so they cannot go stale the way
the thing they are testing did.
"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app


pytestmark = pytest.mark.greencheck_targets('solus/agent.py')

# an instant where the two clocks disagree about the day: 18:45Z is already
# 00:15 on the 21st in Asia/Calcutta
INSTANT_UTC = 1797792300.0        # 2026-12-20T18:45:00Z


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


def _frozen(app, instant: float = INSTANT_UTC):
    """Pin his clock to an instant, leaving the process clock alone."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(app.cfg.timezone)
    return lambda ts=None: datetime.fromtimestamp(
        instant if ts is None else ts, tz).astimezone(tz)


def test_the_two_clocks_really_do_disagree_at_this_instant(utc_process_zone):
    """The premise of the three tests below, asserted rather than assumed."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    process_day = time.strftime("%Y-%m-%d", time.localtime(INSTANT_UTC))
    his_day = datetime.fromtimestamp(
        INSTANT_UTC, ZoneInfo("Asia/Calcutta")).strftime("%Y-%m-%d")
    assert process_day == "2026-12-20"
    assert his_day == "2026-12-21"


def test_the_recorded_date_is_his_date_not_the_processes(tmp_path, utc_process_zone):
    """Write a date on a UTC process with an IST config: the day he would say."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app._local_now = _frozen(app)
        recorded = app._record_prune_date()
        assert recorded == "2026-12-21", recorded
        assert app.store.kv_get("last_prune") == "2026-12-21"
    finally:
        srv.stop()


def test_a_date_written_then_read_back_is_the_day_it_was_written(tmp_path, utc_process_zone):
    """The writer and the reader agree: four days ago reads as four days."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app._local_now = _frozen(app)
        app._record_prune_date("2026-12-17")
        said = app.prune_line()
        assert "prune: last ran 2026-12-17 (4 days ago" in said, said
    finally:
        srv.stop()


def test_a_stored_timestamp_is_read_as_its_date(tmp_path, utc_process_zone):
    """A value with a time on it must not be a different answer from a date."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app._local_now = _frozen(app)
        app.store.kv_set("last_prune", "2026-12-17T18:42:00Z")
        said = app.prune_line()
        assert "unreadable" not in said, said
        assert "(4 days ago" in said, said
    finally:
        srv.stop()
