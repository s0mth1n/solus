from datetime import date

import pytest

from solus import dates
from tests.test_fixes import make_app

WED = date(2026, 12, 9)


@pytest.mark.parametrize("text,phrase,want", [
    ("remind me next monday", "next monday", "Monday 2026-12-14"),
    ("friday 8am", "friday", "Friday 2026-12-11"),
    ("this wednesday", "this wednesday", "Wednesday 2026-12-09"),
    ("next wednesday", "next wednesday", "Wednesday 2026-12-16"),
    ("last friday", "last friday", "Friday 2026-12-04"),
    ("in 3 weeks", "in 3 weeks", "Wednesday 2026-12-30"),
    ("2 days ago", "2 days ago", "Monday 2026-12-07"),
    ("due 22 dec", "22 dec", "Tuesday 2026-12-22"),
    ("dec 22nd", "dec 22nd", "Tuesday 2026-12-22"),
    ("day after tomorrow", "day after tomorrow", "Friday 2026-12-11"),
    ("in 2 months", "in 2 months", "Tuesday 2027-02-09"),
])
def test_resolve(text, phrase, want):
    got = {p: dates.fmt(d) for p, d in dates.resolve(text, WED)}
    assert got[phrase] == want


def test_past_day_rolls_to_next_year():
    d = dates.resolve("on 3 jan", WED)[0][1]
    assert d == date(2027, 1, 3)


def test_front_prompt_carries_resolved_date(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    sys_ = app._front_messages("remind me next monday at 9")[0]["content"]
    srv.stop()
    assert "do not recount" in sys_ and '"next monday" = ' in sys_
    # and the date it names really is a Monday
    import re
    m = re.search(r'"next monday" = Monday (\d{4})-(\d\d)-(\d\d)', sys_)
    assert m and date(*map(int, m.groups())).weekday() == 0


def test_a_promised_check_back_is_built_from_the_clock_it_is_given():
    """_check_back_due read the wall clock, so a promise made under any other
    clock - a test's frozen one, or a caller that already holds its own now -
    resolved against the real date instead. Same defect _parse_when had
    (main 12-15). "tomorrow evening" promised at 21:00 on Tue 15 Dec is
    Wed 16 Dec 18:00, whatever the wall clock says when this runs."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _check_back_due
    tz = "Asia/Calcutta"
    now = datetime(2026, 12, 15, 21, 0, tzinfo=ZoneInfo(tz)).timestamp()
    due = _check_back_due("tomorrow evening", tz, now=now)
    got = datetime.fromtimestamp(due, ZoneInfo(tz))
    assert (got.year, got.month, got.day, got.hour) == (2026, 12, 16, 18), (
        got, "built from the wall clock, not the one it was given")
