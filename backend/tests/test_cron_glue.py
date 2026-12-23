"""Cron is croniter's job, with the small matcher as the fallback.

A cron parser is solved, so the box wraps one instead of keeping its own as
the only answer. These tests pin three things: the two agree on the
expressions that were already supported, the extended forms now work, and the
fallback still answers when croniter is not installed (the box that cannot
have it: Termux, an offline install).
"""

import datetime
import sys
from zoneinfo import ZoneInfo

import pytest

from stick import cron as cronmod

Z = "Asia/Kolkata"
BASE = datetime.datetime(2026, 12, 16, 14, 3, tzinfo=ZoneInfo(Z)).timestamp()

# every shape the small matcher ever promised, plus the boundary ones
SAME = ["* * * * *", "0 9 * * *", "*/15 * * * *", "30 7 * * 1-5",
        "0 0 1 * *", "0 0 * * 0", "0 12 * * MON", "0 3 * * 7",
        "15 4 1 1 *", "0 9-17 * * *", "0 0 */2 * *", "5 0 * 8 *",
        "0 0 29 2 *", "0 0 31 * *", "0 22 * * 5,6", "0 6 1-7 * 1",
        "*/7 */3 * * *", "0 0 13 * FRI", "59 23 31 12 *"]


def fmt(ts):
    return datetime.datetime.fromtimestamp(ts, tz=ZoneInfo(Z)).strftime(
        "%Y-%m-%d %H:%M")


@pytest.mark.skipif(cronmod._croniter() is None, reason="needs croniter")
@pytest.mark.parametrize("expr", SAME)
def test_croniter_and_the_fallback_agree(expr):
    from croniter import croniter
    theirs = croniter(
        expr, datetime.datetime.fromtimestamp(BASE, tz=ZoneInfo(Z))
    ).get_next(float)
    ours = cronmod.cron_next(expr, BASE, Z)
    assert fmt(ours) == fmt(theirs), (expr, fmt(ours), fmt(theirs))


@pytest.mark.skipif(cronmod._croniter() is None, reason="needs croniter")
@pytest.mark.parametrize("expr,when", [
    ("@daily", "2026-12-17 00:00"),
    ("@hourly", "2026-12-16 15:00"),
    ("0 0 L * *", "2026-12-31 00:00"),          # last day of the month
    ("0 9 * * MON#2", "2027-01-11 09:00"),      # the second Monday
    ("0 0 13 * FRI", "2026-12-18 00:00"),       # nearest weekday to the 13th
])
def test_the_forms_the_small_matcher_refused_now_work(expr, when):
    assert cronmod.parse_cron_checked(expr) is True
    assert fmt(cronmod.cron_next(expr, BASE, Z)) == when


def test_the_timezone_is_his_not_utc(monkeypatch):
    """A naive start made croniter answer in UTC, which put a 7:30 reminder
    five and a half hours out. The zone passed in is the one that counts."""
    pytest.importorskip("croniter")
    got = fmt(cronmod.cron_next("30 7 * * *", BASE, Z))
    assert got == "2026-12-17 07:30", got


def test_the_fallback_still_answers_without_croniter(monkeypatch):
    monkeypatch.setattr(cronmod, "_croniter", lambda: None)
    assert fmt(cronmod.cron_next("30 7 * * *", BASE, Z)) == "2026-12-17 07:30"
    assert cronmod.parse_cron_checked("*/15 * * * *") is True
    # and what it never supported stays refused rather than half-read
    assert cronmod.parse_cron_checked("@daily") is False


def test_a_schedule_typed_in_chat_accepts_an_alias():
    """The chat's own parse: an alias is a schedule now, not a sentence it
    cannot read."""
    pytest.importorskip("croniter")
    from stick.agent import _parse_when
    when, expr = _parse_when("@daily", "Asia/Kolkata", now=BASE)[1:]
    assert expr == "@daily", expr
    assert fmt(when) == "2026-12-17 00:00", fmt(when)
    # a five-field expression still goes straight through
    when, expr = _parse_when("30 7 * * 1-5", "Asia/Kolkata", now=BASE)[1:]
    assert expr == "30 7 * * 1-5"
    assert fmt(when) == "2026-12-17 07:30", fmt(when)


def test_the_fallback_refuses_a_form_it_would_have_half_read(monkeypatch):
    """Reading "MON#2" as plain Monday fired a reminder every week instead
    of on the second Monday: unreadable is refused, never half-read."""
    monkeypatch.setattr(cronmod, "_croniter", lambda: None)
    assert cronmod.parse_cron_checked("0 9 * * MON#2") is False
    assert cronmod.parse_cron_checked("0 0 L * *") is False
    with pytest.raises(ValueError):
        cronmod.parse_cron("0 9 * * MON#2")
