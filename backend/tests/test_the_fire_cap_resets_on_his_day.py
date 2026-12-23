"""The daily fire cap counts his days, not the box's (main 12-16).

schedule_fired built its day key with time.strftime(..., time.localtime(now)),
so on a UTC box the cap reset at 05:30 his time: a job could fire twice inside
one of his days, or be paused early in the next. The key now comes from the zone
the caller already passes for the cron slot.

The box is pinned to UTC for the test, because this sandbox runs Asia/Calcutta
and would otherwise agree with him and prove nothing.
"""
import time

import pytest

from stick import dates
from stick.store import Store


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


def test_the_day_key_is_his_day():
    # 00:30 his time on the 3rd is still the 2nd in UTC
    assert dates.day_in("Asia/Calcutta", _ist(2026, 3, 3, 0, 30)) == "2026-03-03"


def test_the_cap_counts_his_days(tmp_path, monkeypatch):
    st = Store(str(tmp_path))
    try:
        sid = st.schedule_add("job", 3600, every_seconds=3600)
    except TypeError:
        sid = None
    if sid is None:
        st.db.execute(
            "INSERT INTO schedules(text, every_seconds, next_due, active,"
            " fires_today, fires_day) VALUES ('job', 3600, ?, 1, 0, '')",
            (_ist(2026, 3, 3, 0, 30),))
        st.db.commit()
        sid = int(st.db.execute(
            "SELECT id FROM schedules ORDER BY id DESC LIMIT 1").fetchone()[0])
    monkeypatch.setattr(time, "time", lambda: _ist(2026, 3, 3, 0, 30))
    assert st.schedule_fired(sid, 3600, tz="Asia/Calcutta") is True
    row = st.db.execute(
        "SELECT fires_today, fires_day FROM schedules WHERE id=?",
        (sid,)).fetchone()
    assert row["fires_day"] == "2026-03-03", (
        "the cap keyed the box's day (2026-03-02) instead of his")
