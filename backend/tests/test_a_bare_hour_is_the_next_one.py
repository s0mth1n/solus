"""A passed bare hour is a clock he named, so it is asked about, not refused.

Measured on the CI clean run and here: "remind me at 5 to call the plumber and
note that the boiler is making a noise" was answered

    error: his message gives no time. Ask him what time in one short line

The parser was right - at 21:32 "at 5" is genuinely ambiguous, and his 12-16
ruling is that a bare hour that has gone by asks and queues nothing. What was
wrong is the layer above it: the guard asks the parser "did he name a clock?",
reads the ask as a raise, and turns a question into a refusal.

So the parser still asks, the ask names both candidates, and the guard counts
the hour as a clock. These pin both halves and the sentence between them.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from stick import agent as A

TZ = "Asia/Calcutta"
BUNDLED = ("remind me at 5 to call the plumber and note that the boiler is "
           "making a noise")


def _at(hh, mm=0):
    return datetime.now(ZoneInfo(TZ)).replace(hour=hh, minute=mm, second=0,
                                              microsecond=0).timestamp()


def _hm(ts):
    return datetime.fromtimestamp(ts, ZoneInfo(TZ)).strftime("%Y-%m-%d %H:%M")


def test_the_guard_sees_the_clock_in_the_sentence_that_was_refused():
    """The case that reds without the change: the guard's answer, not the
    parser's."""
    now = _at(21, 32)
    assert A._clock_candidates(BUNDLED, TZ, now) == {"17:00"}
    assert A._turn_has_a_time(BUNDLED, TZ, now) is True


def test_the_parser_still_asks_and_names_both_candidates():
    """His 12-16 ruling: nothing is set, he is asked, and the ask carries the
    clock he named and the one it would use instead."""
    now = _at(21, 32)
    with pytest.raises(A._WhenError) as e:
        A._parse_when("at 5", TZ, now=now)
    msg = str(e.value)
    assert "5pm today has passed" in msg, msg
    assert "tomorrow at 5pm" in msg, msg
    # the candidate the ask would take, carried for the guard
    assert getattr(e.value, "candidate", None), e.value


def test_a_bare_hour_still_ahead_is_today_and_needs_no_ask():
    now = _at(9, 0)
    _w, due, _r = A._parse_when("at 5", TZ, now=now)
    assert _hm(due).endswith("17:00"), _hm(due)
    assert _hm(due).startswith(datetime.fromtimestamp(
        now, ZoneInfo(TZ)).strftime("%Y-%m-%d"))


def test_an_explicit_meridiem_and_hour_are_untouched():
    now = _at(21, 32)
    for phrase, want in (("at 5pm", "17:00"), ("at five", "05:00"),
                         ("at 18:00", "18:00")):
        _w, due, _r = A._parse_when(phrase, TZ, now=now)
        assert _hm(due).endswith(want), (phrase, _hm(due))


def test_a_named_day_that_has_passed_still_asks():
    now = _at(21, 32)
    with pytest.raises(A._WhenError):
        A._parse_when("today at 5pm", TZ, now=now)
