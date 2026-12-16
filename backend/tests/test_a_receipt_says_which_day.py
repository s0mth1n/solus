"""A receipt that reads as today when it is about last week is a wrong time.

The timestamps in a receipt are the records' own times - the turn's ts, the log
row's ts, a rule's created_at - not the moment he asked, so the clock alone
cannot tell him which day he is reading about (main 12-17).
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solus import receipts  # noqa: E402


def test_todays_record_shows_the_time_and_nothing_extra():
    out = receipts._hhmmss(time.time())
    assert len(out) == 8 and out[2] == ":" and out[5] == ":", out


def test_an_old_record_says_which_day():
    out = receipts._hhmmss(time.time() - 3 * 86400)
    assert ", " in out, out
    assert out.count(":") == 2, out
    assert any(d in out for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat",
                                  "Sun")), out


def test_a_bad_timestamp_is_still_a_shape_not_an_exception():
    for bad in (None, "not a time", object()):
        assert receipts._hhmmss(bad) == "--:--:--"
