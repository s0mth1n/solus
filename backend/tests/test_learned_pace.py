"""Pace is configured or learned, never assumed."""
import asyncio
import time

import httpx
import pytest

from stick.config import Config, Provider
from stick.llm import LLM
from test_failure_paths import make, ok, run


def prov(rpm=0):
    return Provider(name="p0", base_url="http://p0.test/v1",
                    api_key_env="K_FP0", model="m", rpm=rpm)


def llm_for(tmp_path, rpm=0, **cfgkw):
    import os
    os.environ["K_FP0"] = "k"
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[prov(rpm)],
                 data_dir=str(tmp_path), **cfgkw)
    return LLM(cfg), cfg.providers[0]


def test_unset_rpm_starts_conservative_from_config(tmp_path):
    l, p = llm_for(tmp_path, pace_start_rpm=7)
    assert l.pace_of(p) == 7
    l2, p2 = llm_for(tmp_path, rpm=30)
    assert l2.pace_of(p2) == 30            # the owner's number wins


def test_429_cuts_pace_to_floor_never_below(tmp_path):
    l, p = llm_for(tmp_path, pace_start_rpm=20, pace_floor_rpm=3, pace_down=0.5)
    seen = []
    l.cfg.pace_down_gap_s = 0
    for _ in range(6):
        l._learn_429(p)
        seen.append(l.pace_of(p))
    assert seen[:3] == [10, 5, 3] and seen[-1] == 3


def test_a_burst_of_429s_is_one_cut(tmp_path):
    l, p = llm_for(tmp_path, pace_start_rpm=20, pace_down=0.5)
    for _ in range(8):
        l._learn_429(p)
    assert l.pace_of(p) == 10
    l._learn[p.name]["down_ts"] -= 31            # the window has passed
    l._learn_429(p)
    assert l.pace_of(p) == 5


def test_success_streak_eases_up_to_the_configured_ceiling(tmp_path):
    l, p = llm_for(tmp_path, rpm=12, pace_ok_streak=2, pace_up=1.5)
    l._learn_429(p)
    low = l.pace_of(p)
    assert low == 6
    for _ in range(40):
        l._learn_ok(p)
    assert l.pace_of(p) == 12              # back to, never past, configured
    # no ceiling configured: it keeps easing up until the next 429
    l2, p2 = llm_for(tmp_path, pace_start_rpm=4, pace_ok_streak=1, pace_up=2)
    for _ in range(5):
        l2._learn_ok(p2)
    assert l2.pace_of(p2) > 50
    top = l2.pace_of(p2)
    l2._learn_429(p2)
    assert l2.pace_of(p2) < top


def test_streak_needs_consecutive_successes(tmp_path):
    l, p = llm_for(tmp_path, pace_start_rpm=10, pace_ok_streak=3)
    l._learn_ok(p); l._learn_ok(p)
    l._learn_429(p)
    l._learn_ok(p); l._learn_ok(p)
    assert l.pace_of(p) == 5               # streak restarted after the 429


def test_real_429_through_chat_lowers_pace_and_success_eases(tmp_path):
    calls = {"n": 0}

    def h(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        return ok()(req)
    l = make(tmp_path, [h, ok()])
    p = l.cfg.providers[0]
    before = l.pace_of(p)
    run(l.chat([{"role": "user", "content": "hi"}]))
    assert l.pace_of(p) <= before          # the 429 cut it (a later ok may ease)
    assert l._learn[p.name]["rate"] >= 1


def test_pace_actually_spaces_calls(tmp_path):
    l, p = llm_for(tmp_path, rpm=600)       # 10 per second, bucket of 600
    async def go():
        t = time.time()
        for _ in range(3):
            await l._pace(p)
        return time.time() - t
    assert asyncio.run(go()) < 0.5          # a full bucket allows the burst
    l._learn_429(p)                         # one token left, rate halved
    async def three():
        t = time.time()
        await l._pace(p)                    # the kept token: no wait
        first = time.time() - t
        await l._pace(p)                    # then ~0.2s at 300 rpm
        return first, time.time() - t
    a, b = asyncio.run(three())
    assert a < 0.05 and 0.05 < b < 1.0


def test_bad_pace_config_is_refused(tmp_path):
    for kw in ({"pace_down": 1.5}, {"pace_down_gap_s": -1}, {"pace_up": 1.0}, {"pace_floor_rpm": 0},
               {"pace_start_rpm": 0}, {"pace_ok_streak": 0},
               {"rpm_per_worker": 0}):
        with pytest.raises(ValueError, match="pace|rpm_per_worker"):
            llm_for(tmp_path, **kw)[0].cfg.validate()


def test_local_servers_are_not_paced_until_they_429(tmp_path):
    from stick.llm import _is_local, _OPEN
    for u in ("http://127.0.0.1:8080/v1", "http://localhost:11434/v1",
              "http://192.168.1.5/v1", "http://[::1]:9/v1"):
        assert _is_local(u)
    for u in ("https://integrate.api.nvidia.com/v1", "http://8.8.8.8/v1", "", None):
        assert not _is_local(u)
    import os
    os.environ["K_FP0"] = "k"
    p = Provider(name="loc", base_url="http://127.0.0.1:1/v1",
                 api_key_env="K_FP0", model="m")
    l = LLM(Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                   data_dir=str(tmp_path)))
    assert l.pace_of(p) == _OPEN
    l._learn_429(p)                         # even a local one backs off
    assert l.pace_of(p) == 10
