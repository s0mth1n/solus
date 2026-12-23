"""A time he is shown is in his zone, never the box's.

The box runs in whatever zone the host gives it, which is UTC on a VPS, and
he reads Asia/Calcutta. Eight places put a clock time into a message with
time.localtime(), so on a UTC box a schedule that ran at 08:00 for him was
reported as 02:30 - and "today" for a day boundary moved at 05:30 his time.
"""
import datetime as _dt
import os
import time

import pytest

from types import SimpleNamespace

from stick import agent as A


@pytest.fixture
def box_in_utc():
    """Make the process think it is on a UTC host, the way a VPS is."""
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


def test_his_clock_is_his_zone_and_not_the_box(box_in_utc):
    cfg = SimpleNamespace(timezone="Asia/Calcutta")
    # 02:30 UTC is 08:00 for him
    ts = _dt.datetime(2026, 12, 16, 2, 30,
                      tzinfo=_dt.timezone.utc).timestamp()
    assert A._owner_str(cfg, ts, "%H:%M") == "08:00"
    # and the box would have said something else: that is the bug this pins
    assert time.strftime("%H:%M", time.localtime(ts)) == "02:30"


def test_a_day_labelled_in_his_zone(box_in_utc):
    cfg = SimpleNamespace(timezone="Asia/Calcutta")
    # 19:00 UTC on the 16th is 00:30 on the 17th for him
    ts = _dt.datetime(2026, 12, 16, 19, 0,
                      tzinfo=_dt.timezone.utc).timestamp()
    assert A._owner_str(cfg, ts, "%Y-%m-%d") == "2026-12-17"


def test_a_config_with_no_zone_falls_back_to_the_box(box_in_utc):
    cfg = SimpleNamespace(timezone="")
    ts = _dt.datetime(2026, 12, 16, 2, 30,
                      tzinfo=_dt.timezone.utc).timestamp()
    assert A._owner_str(cfg, ts, "%H:%M") == "02:30"
