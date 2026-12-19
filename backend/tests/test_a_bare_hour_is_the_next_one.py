"""A bare "at 5" is the next 5 o'clock, not a refusal (main 12-19).

Measured on the CI clean run and here: "remind me at 5 to call the plumber and
note that the boiler is making a noise" was answered

    error: his message gives no time. Ask him what time in one short line

because the resolver read "at 5" as 5pm today, saw that 5pm had passed, and
raised. The guard that asks "did he name a time?" reads a raise as no clock at
all, so the most natural reminder shape in the language was refused.

The rule, pinned here: a bare hour means that hour's pm today while it is
still ahead, and the next day at that hour once it has gone by. A time he
named with a day ("5pm today") still raises, because there he named a day and
it has passed - that one is a question, not a guess.
"""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from solus import agent as A

TZ = "Asia/Calcutta"
BUNDLED = ("remind me at 5 to call the plumber and note that the boiler is "
           "making a noise")


def _at(hh, mm=0):
    d = datetime.now(ZoneInfo(TZ)).replace(hour=hh, minute=mm, second=0,
                                           microsecond=0)
    return d.timestamp()


def _hm(ts):
    return datetime.fromtimestamp(ts, ZoneInfo(TZ)).strftime("%Y-%m-%d %H:%M")


def test_a_bare_hour_still_ahead_is_today():
    now = _at(9, 0)                     # 09:00, so 5pm is ahead
    _w, due, _r = A._parse_when("at 5", TZ, now=now)
    assert _hm(due).endswith("17:00"), _hm(due)
    assert _hm(due).startswith(datetime.fromtimestamp(
        now, ZoneInfo(TZ)).strftime("%Y-%m-%d"))


def test_a_bare_hour_that_has_passed_is_the_next_one():
    now = _at(21, 32)                   # 21:32, 5pm has gone by
    _w, due, _r = A._parse_when("at 5", TZ, now=now)
    assert _hm(due).endswith("17:00"), _hm(due)
    tomorrow = datetime.fromtimestamp(now + 86400, ZoneInfo(TZ))
    assert _hm(due).startswith(tomorrow.strftime("%Y-%m-%d")), _hm(due)
    assert due > now


def test_the_guard_sees_the_clock_in_the_sentence_that_was_refused():
    now = _at(21, 32)
    assert A._clock_candidates(BUNDLED, TZ, now) == {"17:00"}
    assert A._turn_has_a_time(BUNDLED, TZ, now) is True


def test_an_explicit_meridiem_and_hour_still_work():
    now = _at(21, 32)
    for phrase, want in (("at 5pm", "17:00"), ("at five", "05:00"),
                         ("at 18:00", "18:00")):
        _w, due, _r = A._parse_when(phrase, TZ, now=now)
        assert _hm(due).endswith(want), (phrase, _hm(due))


def test_a_named_day_that_has_passed_is_still_a_question():
    """The bare-hour rule must not swallow the case it was built beside."""
    now = _at(21, 32)
    try:
        A._parse_when("today at 5pm", TZ, now=now)
    except A._WhenError as e:
        assert "has passed" in str(e)
    else:
        raise AssertionError("an explicit past time must ask, not guess")


def test_a_relative_offset_is_untouched():
    assert A._relative_minutes("in an hour") == 60
    assert A._relative_minutes("in half an hour") == 30
