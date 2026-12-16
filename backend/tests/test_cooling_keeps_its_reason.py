"""A cooldown line names its cause for as long as the wait lasts.

Live on the box (main 12-16), twenty minutes apart, same bot, same wait:

  {"event": "all_providers_cooling", "wait": 5, "reasons": {"groq-main": "429 for 43s"}}
  {"event": "all_providers_cooling", "wait": 5, "reasons": {}}

Fifty-five of the second in five minutes. The reasons map was built from
_down_until alone, so the moment the cooldown expired while the pool was still
blocked - by a parked key, a set-aside, a spent budget, a missing key - the line
kept saying something was wrong and stopped being able to say what.

What is pinned: a wait that persists past its cooldown still names the thing
holding the pool, and a blocked pool with nothing recorded says so in words
rather than handing over an empty map.
"""

import asyncio
import time

import pytest

from test_core import make_cfg, run
from solus.llm import LLM, AllProvidersDown
from solus.config import Provider


def _llm(tmp_path, **kw):
    prov = Provider(name="p1", base_url="http://127.0.0.1:9", api_key_env="K1",
                    model="m1", **kw)
    import os
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [prov])
    return LLM(cfg)


def _cooling_events(llm):
    seen = []
    llm.on_event = lambda name, **kw: seen.append((name, kw))
    return seen


def test_a_wait_that_outlived_its_cooldown_still_names_the_cause(tmp_path):
    llm = _llm(tmp_path)
    seen = _cooling_events(llm)
    # the cooldown is over; the key is parked, which is what still blocks
    llm._down_until["p1"] = time.time() - 10
    llm._down_reason["p1"] = "429 for 43s"
    llm.__dict__.setdefault("_parked", {})["p1"] = "bad API key"
    with pytest.raises(AllProvidersDown):
        run(asyncio.wait_for(
            llm._chat([{"role": "user", "content": "hi"}]), timeout=20))
    cooling = [kw for name, kw in seen if name == "all_providers_cooling"]
    assert cooling, [n for n, _ in seen]
    reasons = cooling[0]["reasons"]
    assert reasons, "the line went out with no reason at all"
    assert "p1" in reasons, reasons
    assert "parked" in reasons["p1"], reasons


def test_a_blocked_pool_with_nothing_recorded_says_so_in_words(tmp_path):
    """The empty map must never be the answer: if every predicate says the
    entry is fine and the pool is still blocked, the line says that instead of
    handing over {}."""
    llm = _llm(tmp_path)
    reasons = llm._blocked_reasons()
    assert reasons, "an empty reasons map reads as nothing at all"
    assert "?" in reasons, reasons
    assert "blocked" in reasons["?"], reasons


def test_a_live_cooldown_still_reports_its_own_reason(tmp_path):
    """The old behaviour has to survive: an entry that really is cooling says
    what it was cooling for."""
    llm = _llm(tmp_path)
    llm._down_until["p1"] = time.time() + 40
    llm._down_reason["p1"] = "429 for 43s"
    reasons = llm._blocked_reasons()
    assert reasons.get("p1") == "429 for 43s", reasons
