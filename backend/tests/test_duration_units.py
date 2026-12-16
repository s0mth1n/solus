"""A duration is never printed as a zero of a bigger unit.

"0h ago" for half an hour, "every 0min" for a 30-second watch, "1 hours
ago": integer division with no remainder, printed as if the zero were the
answer. The unit has to fit what is left, so a sub-hour age reads in
minutes and a sub-minute one in seconds (main 12-16).

The pins here assert the wording, not the mechanism, because the wording
is what he reads. If a future change reintroduces the division, these go
red rather than quietly reading "0h ago" again.
"""

import time

from solus import bgjob, dates


def test_dur_never_prints_a_zero_count():
    assert dates.dur(45.3) == "45s"
    assert dates.dur(1) == "1s"
    assert dates.dur(0.2) == "1s"        # under a second is still a second
    assert dates.dur(90) == "1min"
    assert dates.dur(1800) == "30min"
    assert dates.dur(5400) == "1h"
    assert dates.dur(3 * 86400) == "3d"
    for s in (0, 0.5, 59, 60, 3599, 3600, 86399, 86400):
        assert not dates.dur(s).startswith("0"), (s, dates.dur(s))


def test_a_background_job_half_an_hour_old_reads_in_minutes():
    # the exact shape: 1800 seconds is 0 hours, and "0h ago" is a lie
    assert bgjob._ago(time.time() - 1800) == "30min ago"
    assert bgjob._ago(time.time() - 5400) == "1h ago"


def test_a_sub_minute_age_reads_in_seconds_not_a_float():
    got = bgjob._ago(time.time() - 45.3)
    assert got.endswith("s ago"), got
    assert "." not in got, got
    assert got != "0s ago", got


def test_the_apps_own_ago_uses_the_unit_that_fits():
    from solus.agent import Solus
    now = time.time()
    assert Solus._ago(now - 45) == "45 seconds ago"
    assert Solus._ago(now - 1800) == "30 minutes ago"
    assert Solus._ago(now - 5400) == "1 hour ago"      # not "1 hours ago"
    assert Solus._ago(now - 7200) == "2 hours ago"


def test_the_watch_and_schedule_lines_use_the_same_units():
    # "every 0min" for a 30-second watch was the same division one line
    # over: the watch, schedule and /schedules lines all read through _dur
    from solus.agent import _dur
    assert _dur(30) == "30s"
    assert _dur(1800) == "30min"
    assert _dur(7200) == "2h"
