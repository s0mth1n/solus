"""Dogfood 12-08 T8b + T3: the prompt carries today's weekday and date
and says to count relative dates from it; memory wording is third
person but replies speak to him as 'you'."""

from datetime import datetime, timezone
from types import SimpleNamespace

from solus import prompts
from solus.agent import Solus


def _app(tz="UTC"):
    a = object.__new__(Solus)
    a.cfg = SimpleNamespace(timezone=tz)
    return a


def test_today_str_carries_weekday_and_date():
    a = _app()
    # fixed clock: 2026-12-08 was a Tuesday
    ts = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc).timestamp()
    assert a._today_str(ts) == "Tuesday 2026-12-08"
    ts = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc).timestamp()
    assert a._today_str(ts) == "Monday 2026-12-14"


def test_today_str_uses_his_zone():
    a = _app("Asia/Kolkata")
    # 2026-12-08 23:30 UTC is already Wednesday the 9th in Kolkata
    ts = datetime(2026, 12, 8, 23, 30, tzinfo=timezone.utc).timestamp()
    assert a._today_str(ts) == "Wednesday 2026-12-09"


def test_front_prompt_directs_relative_date_math():
    out = prompts.FRONT.format(today="Tuesday 2026-12-08", tz="UTC",
                                 now="06:35")
    assert "Today is Tuesday 2026-12-08" in out
    assert "counting from this exact weekday and date" in out


def test_front_prompt_speaks_to_him_not_about_him():
    out = prompts.FRONT.format(today="Tuesday 2026-12-08", tz="UTC",
                                 now="06:35")
    assert 'speak TO him' in out
    assert 'never about him as "he" or "his"' in out


def test_front_prompt_covers_versions_and_honest_retractions():
    """captest15 BC-10: a python-version answer came from model memory
    (wrong), and the correction never said the first was unverified."""
    out = prompts.FRONT.format(today="Tuesday 2026-12-08", tz="UTC",
                                 now="06:35")
    assert "version, release or status" in out
    assert "the first figure was unverified" in out


def test_the_front_prompt_carries_the_instant_not_only_the_date():
    """REG-147: the prompt carried the date and the zone and no time of day,
    so "what time is it right now" was answered from the model's guess -
    19:42 when it was 06:35, and 9:30 AM in New York when it was 7:56 PM
    there. An instant is a value the prompt has to hold; a conversion is
    arithmetic on it."""
    from solus import prompts
    src = prompts.FRONT
    assert "{now}" in src, "the prompt has no instant in it"
    line = [ln for ln in src.splitlines() if "{now}" in ln][0]
    assert "{today}" in line and "{tz}" in line, line
    assert "what time is it" in line.lower(), line
    assert "convert" in line.lower(), line
    # and every format site supplies it
    import inspect
    from solus import agent as ag
    code = inspect.getsource(ag)
    n = code.count("prompts.FRONT.format")
    assert code.count("now=self._local_now()") >= n, (n, code.count(
        "now=self._local_now()"))
