"""A rate limit that resets every minute is not a half-hour of a dead box.

Live on the box (main 12-16): after a run of 429s the only key was set aside
for 30 minutes on a provider whose limit resets every minute, and the line he
read said "1 key set aside for 30 minutes; the next one is usable in about 27
minutes". The box was healthy the whole time and could not answer, because the
duration was a constant of ours read back as a fact of theirs.

Every number here is pinned with a tight band, not an upper bound: a ceiling of
"no more than five minutes" cannot tell a sixty-second window from a clamped
half hour, which is the whole defect. The bands also pin where the number came
from - the provider's own Retry-After, and the doubling after it - so a
_window_of that ignored the provider and returned a minute would fail.
"""

import time

from test_core import make_cfg
from stick.llm import LLM
from stick.config import Provider


def _llm(tmp_path, **kw):
    import os
    os.environ["K1"] = "test"
    prov = Provider(name="p1", base_url="http://127.0.0.1:9", api_key_env="K1",
                    model="m1", **kw)
    return LLM(make_cfg(tmp_path, [prov])), prov


def _wait(llm):
    return llm._setaside["p1"] - time.time()


def _n_429s(llm, p, retry_after, n=3):
    for _ in range(n):
        llm._count_429(p, retry_after)


def test_a_sixty_second_window_is_a_sixty_second_wait(tmp_path):
    llm, p = _llm(tmp_path)
    _n_429s(llm, p, 60)
    wait = _wait(llm)
    assert 55 <= wait <= 65, f"a 60s window produced {round(wait)}s"
    assert "until about" in llm._setaside_reason["p1"], llm._setaside_reason


def test_the_providers_own_ten_minutes_are_kept(tmp_path):
    """The number is theirs: a Retry-After of 600 must not become our 60."""
    llm, p = _llm(tmp_path)
    _n_429s(llm, p, 600)
    wait = _wait(llm)
    assert 595 <= wait <= 605, f"a 600s window produced {round(wait)}s"


def test_a_very_long_window_is_not_clamped_down(tmp_path):
    llm, p = _llm(tmp_path)
    _n_429s(llm, p, 900)
    wait = _wait(llm)
    assert 895 <= wait <= 905, f"a 900s window produced {round(wait)}s"


def test_the_fourth_failure_doubles_the_wait(tmp_path):
    """One window per consecutive failure past the threshold: the doubling is
    why a short window still backs off when the provider keeps saying no, and
    deleting it left every other test green."""
    llm, p = _llm(tmp_path)
    _n_429s(llm, p, 60, n=4)
    wait = _wait(llm)
    assert 115 <= wait <= 125, f"the fourth 429 produced {round(wait)}s"


def test_an_unknown_window_backs_off_short_and_owns_itself(tmp_path):
    """Nothing tells us the window: a minute - and the sentence must not
    attribute that minute to the provider, because it is ours."""
    llm, p = _llm(tmp_path)
    _n_429s(llm, p, 0)
    wait = _wait(llm)
    assert 55 <= wait <= 65, round(wait)
    reason = llm._setaside_reason["p1"]
    assert "its own" not in reason, reason
    assert "until about" in reason, reason


def _pin_clock(monkeypatch, hour, minute=0):
    """Pin llm's clock and his zone, so the sentence is judged at a known
    hour rather than at whatever hour the suite runs.

    THE UNPINNED VERSION WAS RED ONLY BETWEEN 05:00 AND 05:30 IST (12-17):
    the daily cap resets at UTC midnight, which is 05:30 in his zone, so for
    those thirty minutes the reset is TODAY and "about 05:30" is the honest
    sentence with no day in it. The test demanded a day word anyway. Both
    sides are pinned here so neither can drift with the clock again."""
    from datetime import datetime, timedelta, timezone
    from stick import dates, llm as llm_mod
    IST = timezone(timedelta(hours=5, minutes=30))
    pinned = datetime(2026, 12, 17, hour, minute, tzinfo=IST).timestamp()
    monkeypatch.setattr(llm_mod.time, "time", lambda: pinned)
    dates.set_zone("Asia/Calcutta")
    return pinned


def test_a_spent_daily_cap_names_the_day_not_just_a_clock(tmp_path,
                                                          monkeypatch):
    """A daily window can be a day out: "until about 18:30" would read as
    tonight when it means tomorrow. At noon his time the UTC-midnight reset
    is tomorrow, so the day has to be named."""
    _pin_clock(monkeypatch, 12)
    llm, p = _llm(tmp_path, rpd=5)
    llm._win_day["p1"] = [(time.time(), 1)] * 5
    _n_429s(llm, p, 60)
    reason = llm._setaside_reason["p1"]
    assert "daily" in reason, reason
    # at noon his time the reset is exactly tomorrow, so the sentence says so
    assert "tomorrow" in reason, (
        "the day is missing from a wait that crosses midnight: " + reason)
    assert _wait(llm) > 60, "a daily cap is not a minute"


def test_a_daily_cap_that_resets_within_the_hour_names_no_day(tmp_path,
                                                              monkeypatch):
    """The other half, and the half that was missing: just before 05:30 his
    time the reset is today, minutes away, and naming a day there would be
    the same defect from the other side."""
    _pin_clock(monkeypatch, 5, 6)
    llm, p = _llm(tmp_path, rpd=5)
    llm._win_day["p1"] = [(time.time(), 1)] * 5
    _n_429s(llm, p, 60)
    reason = llm._setaside_reason["p1"]
    # and nothing more: the sentence ends at the clock, with no day word
    assert reason.endswith("out until about 05:30"), reason
    assert "tomorrow" not in reason and " on " not in reason, reason


def test_the_line_he_reads_names_the_clock_time(tmp_path):
    llm, p = _llm(tmp_path)
    _n_429s(llm, p, 60)
    line = llm.pool_line()
    assert "out until about" in line, line
    assert "30 minutes" not in line, line


def test_three_refusals_then_an_answer_on_the_next_attempt(tmp_path):
    """End to end, through real calls: a provider that 429s three times and
    then answers must be out for about a minute, not half an hour, and the
    next attempt after that window has to answer.

    The window is moved forward by hand rather than slept, because what this
    measures is which number the set-aside used, not the wall clock: the old
    code's number was 1800 and it fails here before the fourth call is made.
    """
    import pytest as _pytest
    from test_core import make_app, run
    from stick.llm import AllProvidersDown

    app, srv = make_app(tmp_path, [
        {"status": 429, "headers": {"Retry-After": "60"}},
        {"status": 429, "headers": {"Retry-After": "60"}},
        {"status": 429, "headers": {"Retry-After": "60"}},
        {"content": "answered after the window"}])
    try:
        for _ in range(3):
            with _pytest.raises((AllProvidersDown, Exception)):
                run(app.llm.chat([{"role": "user", "content": "hi"}]))
        wait = app.llm._setaside.get("p1", 0) - time.time()
        assert wait > 0, "three refusals left the key usable at once"
        assert 55 <= wait <= 65, (
            f"three refusals set the key aside for {round(wait)}s")
        # the window passes, as it would on a real clock
        app.llm._setaside["p1"] = time.time() - 1
        app.llm._down_until["p1"] = time.time() - 1
        msg = run(app.llm.chat([{"role": "user", "content": "hi"}]))
        assert msg["content"] == "answered after the window", msg
    finally:
        srv.stop()
