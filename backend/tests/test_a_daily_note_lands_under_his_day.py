"""A note written by the agent lands under HIS day, not the process's.

The app's two daily-note writers used to call `store.daily_note_add(text)` and
let the store default the day from the process clock - the process's date -
while `daily_notes_recent` loads today and yesterday in HIS zone. On a box
whose process zone is not his, a note written at 00:15 IST was dated yesterday
and vanished from the window the next morning.

This drives the agent's own path (`_summarize_session`), not the store's, so it
fails if the call site goes back to the default. The process zone is forced to
UTC and his clock is frozen at an instant where the two disagree about the day.
"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('solus/agent.py')

# 2026-12-20T18:45:00Z: the process clock (UTC) says the 20th, his clock
# (Asia/Calcutta) says the 21st
INSTANT = 1797792300.0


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


def test_the_store_default_is_his_day_too(tmp_path, utc_process_zone):
    """The default, not just the callers: the next caller must not inherit it.

    Reproduced on f6333559 before this: process on UTC, his day the 21st, and
    `daily_note_add("bought the standing desk")` filed it under the 20th, where
    his reader then showed it as yesterday's note.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tz = ZoneInfo(app.cfg.timezone)
        his_day = datetime.fromtimestamp(INSTANT, tz).date().isoformat()
        process_day = time.strftime("%Y-%m-%d", time.localtime(INSTANT))
        assert (his_day, process_day) == ("2026-12-21", "2026-12-20"), (
            his_day, process_day)

        app._local_now = lambda ts=None: datetime.fromtimestamp(
            INSTANT if ts is None else ts, tz).astimezone(tz)
        # no patching of the store's clock: the app set the zone at boot, so
        # this asks the same question the product asks
        app.store.daily_note_add("bought the standing desk")

        days = [r[0] for r in app.store.db.execute(
            "SELECT day FROM daily_notes")]
        assert days == [his_day], days
    finally:
        srv.stop()
