"""A note written by the agent lands under HIS day, not the process's.

The app's two daily-note writers used to call `store.daily_note_add(text)` and
let the store default the day from the process clock - the process's date -
while `daily_notes_recent` loads today and yesterday in HIS zone. On a box
whose process zone is not his, a note written at 00:15 IST was dated yesterday
and vanished from the window the next morning.

This drives the agent's own path (`_summarize_session`), not the store's, so it
fails if the call site goes back to the default. The process zone is forced to
UTC and his clock is frozen at an instant where the two disagree about the day.

THE CLOCK IS PINNED (#543). `test_the_store_default_is_his_day_too` used to
patch only `app._local_now` and leave `time.time` live, so the store's default
still read the real day: it was green until his midnight and red every night
after it - a test of when the job ran, not of the code. The expectation comes
from the pinned moment below, never from a second call into `owner_day()`:
that would move both sides and compare the product with itself.
"""
import os
import sys
import time
from datetime import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from clockpin import IST, pin_clock
from test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('stick/agent.py')

# 2026-12-21 00:15 HIS TIME = 2026-12-20 18:45Z. The box's clock (UTC, which is
# what the live box runs) says the 20th; his says the 21st. This is the window
# the old default got wrong, and it is the window the earlier version of this
# file could not see because it never pinned the clock the store reads.
WHEN = datetime(2026, 12, 21, 0, 15, tzinfo=IST)
INSTANT = WHEN.timestamp()
HIS_DAY = WHEN.strftime("%Y-%m-%d")

# 09:00 his time the next morning: the far side of the window
# `daily_notes_recent` loads, which is today and yesterday.
NEXT_MORNING = datetime(2026, 12, 22, 9, 0, tzinfo=IST)


@pytest.fixture
def utc_process_zone():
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


_REAL_STRFTIME = time.strftime


def _pin_process_clock(monkeypatch, when):
    """clockpin.pin_clock, plus the one read it cannot reach.

    pin_clock patches `time.time`, and that covers every caller that asks for
    a timestamp. It does not cover a bare `time.strftime` call with a date
    format and no argument: that asks the C library for the process's own
    local time, which is
    the real clock however `time.time` is patched. The line this file exists
    to keep out of the store (#344) is exactly that call, so a test that pins
    only `time.time` cannot red on it - it reds only when the run's own day
    happens to be the wrong one, which is the defect this issue is about.

    So the pinned instant is also what a bare strftime sees, in the box's
    zone (UTC under the fixture), and a call that passes its own tuple is
    left alone.
    """
    ts = pin_clock(monkeypatch, when)
    box_now = time.gmtime(ts)

    def strftime(fmt, t=None):
        return _REAL_STRFTIME(fmt, box_now if t is None else t)

    monkeypatch.setattr(time, "strftime", strftime)
    return ts


def _his_day_and_the_boxs_differ():
    """The guard: the fixture only proves anything while the clocks disagree.

    If his zone were ever set to the box's, every assertion below would hold
    for the wrong reason, so the two days are stated here as literals.
    """
    process_day = time.strftime("%Y-%m-%d", time.localtime(INSTANT))
    assert (HIS_DAY, process_day) == ("2026-12-21", "2026-12-20"), (
        HIS_DAY, process_day)


def test_a_session_summary_lands_under_his_day(tmp_path, utc_process_zone):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    app, srv = make_app(tmp_path, [{"content": "Talked about phone prices."}])
    try:
        tz = ZoneInfo(app.cfg.timezone)
        his_day = datetime.fromtimestamp(INSTANT, tz).date().isoformat()
        process_day = time.strftime("%Y-%m-%d", time.localtime(INSTANT))
        assert (his_day, process_day) == ("2026-12-21", "2026-12-20"), (
            his_day, process_day)

        app._local_now = lambda ts=None: datetime.fromtimestamp(
            INSTANT if ts is None else ts, tz).astimezone(tz)
        rows = [{"role": "user", "content": "phones?"},
                {"role": "assistant", "content": "ok"}]
        run(app._summarize_session(rows))

        days = [r[0] for r in app.store.db.execute(
            "SELECT day FROM daily_notes")]
        assert days == [his_day], days
    finally:
        srv.stop()


def test_the_store_default_is_his_day_too(tmp_path, monkeypatch,
                                          utc_process_zone):
    """The default, not just the callers: the next caller must not inherit it.

    Reproduced on f6333559 before this: process on UTC, his day the 21st, and
    `daily_note_add("bought the standing desk")` filed it under the 20th, where
    his reader then showed it as yesterday's note.

    The process clock is pinned here (#543), so the store's default asks the
    question the product asks - his day, from the zone the app set at boot -
    and the answer is the same at 09:00 as at 00:15.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        _his_day_and_the_boxs_differ()
        _pin_process_clock(monkeypatch, WHEN)
        app.store.daily_note_add("bought the standing desk")

        days = [r[0] for r in app.store.db.execute(
            "SELECT day FROM daily_notes")]
        assert days == [HIS_DAY], days
    finally:
        srv.stop()


def test_a_note_written_after_his_midnight_is_there_the_next_morning(
        tmp_path, monkeypatch, utc_process_zone):
    """The failure he actually saw, not just the wrong key in the row.

    A note written at 00:15 his time was filed under the box's day, and his
    reader loads today and yesterday in HIS zone - so by 09:00 the next morning
    the note was not in the window at all. Written here with no day, the way
    the writers used to, then read back through the reader the product uses.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        _his_day_and_the_boxs_differ()

        _pin_process_clock(monkeypatch, WHEN)  # 00:15 his time, the 21st
        app.store.daily_note_add("bought the standing desk")
        wrote = app.store.db.execute(
            "SELECT count(*) FROM daily_notes").fetchone()[0]
        assert wrote == 1, wrote

        _pin_process_clock(monkeypatch, NEXT_MORNING)  # 09:00 on the 22nd
        recent = app.store.daily_notes_recent()
        assert any("bought the standing desk" in n for n in recent), recent
    finally:
        srv.stop()
