"""A rate limit that resets every minute is not a half-hour of a dead box.

Live on the box (main 12-16): after a run of 429s the only key was set aside
for 30 minutes on a provider whose limit resets every minute, and the line he
read said "1 key set aside for 30 minutes; the next one is usable in about 27
minutes". The box was healthy the whole time and could not answer, because the
duration was a constant of ours read back as a fact of theirs.

What is pinned: the wait comes from the provider's own window, a per-minute
limit is never sat out for more than a few minutes, a spent daily cap is named
as a daily window rather than a minute one, and the sentence names the clock
time it comes back instead of a constant.
"""

import time

from test_core import make_cfg
from solus.llm import LLM
from solus.config import Provider


def _llm(tmp_path, **kw):
    import os
    os.environ["K1"] = "test"
    prov = Provider(name="p1", base_url="http://127.0.0.1:9", api_key_env="K1",
                    model="m1", **kw)
    return LLM(make_cfg(tmp_path, [prov])), prov


def _three_429s(llm, p, retry_after):
    for _ in range(3):
        llm._count_429(p, retry_after)


def test_a_per_minute_limit_is_not_sat_out_for_half_an_hour(tmp_path):
    """Three 429s carrying the provider's own 60-second window."""
    llm, p = _llm(tmp_path)
    _three_429s(llm, p, 60)
    wait = llm._setaside["p1"] - time.time()
    assert wait > 0, "the key was not set aside at all"
    assert wait <= llm.SETASIDE_CAP_S + 5, (
        f"set aside for {round(wait)}s on a limit that clears in 60s")
    assert "until about" in llm._setaside_reason["p1"], llm._setaside_reason


def test_an_unknown_window_backs_off_short_not_long(tmp_path):
    """Nothing tells us the window: a minute, because a short wait that fails
    costs one request and a long one costs him a working box."""
    llm, p = _llm(tmp_path)
    _three_429s(llm, p, 0)
    wait = llm._setaside["p1"] - time.time()
    assert 0 < wait <= llm.SETASIDE_CAP_S + 5, round(wait)


def test_a_spent_daily_cap_is_named_as_a_daily_window(tmp_path):
    llm, p = _llm(tmp_path, rpd=5)
    llm._win_day["p1"] = [(time.time(), 1)] * 5
    _three_429s(llm, p, 60)
    reason = llm._setaside_reason["p1"]
    assert "daily" in reason, reason
    assert llm._setaside["p1"] - time.time() > 60, "a daily cap is not a minute"


def test_the_line_he_reads_names_the_clock_time(tmp_path):
    llm, p = _llm(tmp_path)
    _three_429s(llm, p, 60)
    line = llm.pool_line()
    assert "out until about" in line, line
    assert "30 minutes" not in line, line
