"""His quiet hours are his, not the box's (main 12-16).

The box runs UTC and he reads Asia/Calcutta. Three paths read the hour with
time.localtime: goals._quiet, heartbeat.tick and watch.tick. On that box his
23:00-07:00 window was 05:30-13:30 his time - silent through his working day,
awake all night - and nothing in the product said so.

Each path is pinned against a box that disagrees with him, because a test that
runs in his own zone proves nothing: the first version of the cron test passed
with and without the fix for exactly that reason.
"""
import time

import pytest

from stick import goals as goalsmod  # noqa: E402
from stick import heartbeat as hbmod  # noqa: E402
from stick import quiet, watch as watchmod  # noqa: E402
from stick.store import Store  # noqa: E402


@pytest.fixture(autouse=True)
def _box_in_utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    # PUT BACK WHAT WAS THERE (12-18): deleting TZ removed the shell's own
    # TZ=Asia/Calcutta and left the process in UTC for every later test.
    # monkeypatch restores the value; tzset() tells the C library.
    monkeypatch.undo()
    time.tzset()


def _ist(y, mo, d, h, mi=0):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo("Asia/Calcutta")
                    ).timestamp()


def test_the_hour_is_his_hour():
    # 23:30 his time is 18:00 UTC: the box says 18, he says 23
    assert quiet.hour_in("Asia/Calcutta", _ist(2026, 3, 2, 23, 30)) == 23


def test_goals_quiet_is_his_night_not_the_boxes(tmp_path):
    st = Store(str(tmp_path))
    made = {}
    g = goalsmod.Goals(st, lambda *a, **k: None, lambda *a, **k: None,
                       lambda *a, **k: None, 23, 7, tz="Asia/Calcutta",
                       now=lambda: made["now"])
    made["now"] = _ist(2026, 3, 2, 23, 30)      # his night
    assert g._quiet() is True
    made["now"] = _ist(2026, 3, 3, 11, 0)       # his working day
    assert g._quiet() is False


def test_the_heartbeat_is_quiet_in_his_night_not_the_boxes(tmp_path):
    st = Store(str(tmp_path))
    made = {}

    async def send(text):
        return 1
    hb = hbmod.Heartbeat(st, str(tmp_path), 1, send, 23, 7, 30,
                         now=lambda: made["now"], tz="Asia/Calcutta")
    from test_core import run
    made["now"] = _ist(2026, 3, 2, 23, 30)      # his night: the tick holds
    assert run(hb.tick()) == "quiet", "the heartbeat woke him in his own night"
    made["now"] = _ist(2026, 3, 3, 11, 0)       # his day: it does not hold
    assert run(hb.tick()) != "quiet", "the heartbeat was silent in his day"


def test_the_watch_reads_his_hour(tmp_path):
    st = Store(str(tmp_path))

    class Cfg:
        timezone = "Asia/Calcutta"
        quiet_start = 23
        quiet_end = 7
    made = {}

    async def send(*a, **k):
        return 1
    w = watchmod.Watcher(st, Cfg(), send, now=lambda: made["now"])
    made["now"] = _ist(2026, 3, 2, 23, 30)      # his night
    assert w._quiet_now() is True
    made["now"] = _ist(2026, 3, 3, 11, 0)       # his day
    assert w._quiet_now() is False
