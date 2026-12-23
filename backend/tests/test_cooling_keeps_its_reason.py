"""A cooldown line names its cause for as long as the wait lasts.

Live on the box (main 12-16), twenty minutes apart, same bot, same wait:

  {"event": "all_providers_cooling", "wait": 5, "reasons": {"groq-main": "429 for 43s"}}
  {"event": "all_providers_cooling", "wait": 5, "reasons": {}}

Fifty-five of the second in five minutes. The reasons map was built from
_down_until alone, so the moment the cooldown expired while the pool was still
blocked - by a parked key, a set-aside, a spent budget, a missing key - the line
kept saying something was wrong and stopped being able to say what.

What is pinned: a wait that persists past its cooldown still names the thing
holding the pool, the name it gives is the gate that actually stopped the entry,
and a blocked pool with nothing recorded says so in words rather than handing
over an empty map.

Every test here asserts the event that goes out, not the helper that builds it:
stashing the source has to red these on behaviour, and a test that calls
_blocked_reasons directly reds on AttributeError instead, which measures
nothing.
"""

import asyncio
import time

import pytest

from test_core import make_cfg, run
from stick.llm import LLM, AllProvidersDown
from stick.config import Provider


def _llm(tmp_path, enabled=True):
    prov = Provider(name="p1", base_url="http://127.0.0.1:9", api_key_env="K1",
                    model="m1", enabled=enabled)
    import os
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [prov])
    return LLM(cfg)


def _reasons_from_one_call(llm):
    """Drive a real call and return the reasons map the event carried."""
    seen = []
    llm.on_event = lambda name, **kw: seen.append((name, kw))
    with pytest.raises(Exception):
        run(asyncio.wait_for(
            llm._chat([{"role": "user", "content": "hi"}]), timeout=20))
    cooling = [kw for name, kw in seen if name == "all_providers_cooling"]
    assert cooling, [n for n, _ in seen]
    return cooling[0]["reasons"]


def test_a_wait_that_outlived_its_cooldown_still_names_the_cause(tmp_path):
    llm = _llm(tmp_path)
    # the cooldown is over; the key is parked, which is what still blocks
    llm._down_until["p1"] = time.time() - 10
    llm._down_reason["p1"] = "429 for 43s"
    llm.__dict__.setdefault("_parked", {})["p1"] = "bad API key"
    reasons = _reasons_from_one_call(llm)
    assert reasons, "the line went out with no reason at all"
    assert "p1" in reasons, reasons
    assert "parked" in reasons["p1"], reasons


def test_a_disabled_provider_is_not_reported_as_cooling(tmp_path):
    """The name has to be the gate that actually stopped the entry.

    Candidacy checks enabled first, so a provider that is disabled AND cooling
    is never used at all. Reporting the cooldown promises it comes back in 43
    seconds when it never will: an actively wrong sentence, which is worse than
    a vague one (main 12-16)."""
    llm = _llm(tmp_path, enabled=False)
    llm._down_until["p1"] = time.time() + 43
    llm._down_reason["p1"] = "429 for 43s"
    reasons = _reasons_from_one_call(llm)
    assert reasons.get("p1") == "disabled", reasons


def test_a_live_cooldown_still_reports_its_own_reason(tmp_path):
    """A regression guard, not proof of the fix: this passes on the deployed
    code too, because a live cooldown was the one case the old map handled."""
    llm = _llm(tmp_path)
    llm._down_until["p1"] = time.time() + 40
    llm._down_reason["p1"] = "429 for 43s"
    reasons = _reasons_from_one_call(llm)
    assert reasons.get("p1") == "429 for 43s", reasons


def test_a_blocked_pool_with_nothing_recorded_says_so_in_words(tmp_path):
    """The fallback branch, as a unit guard rather than a behaviour test.

    A real call cannot reach it: every way _chat finds an empty pool is a way
    this map can name, which is the point. It is kept because the branch is the
    last line of defence against the empty map that started this row, and a
    future gate that candidacy gains and the map does not would land here."""
    llm = _llm(tmp_path)
    reasons = llm._blocked_reasons()
    assert reasons, "an empty reasons map reads as nothing at all"
    assert "?" in reasons, reasons
    assert "blocked" in reasons["?"], reasons


def test_a_parked_key_that_is_also_set_aside_names_the_gate_that_stopped_it(
        tmp_path):
    """Candidacy checks set-aside before parked, so a key that is both was
    stopped by the set-aside. The pair is pinned because it is the ordering
    fix, and an ordering can regress without anything else noticing. A unit
    test rather than a behaviour one: two gates on one entry cannot both be
    reached through a call whose outcome is the same either way."""
    llm = _llm(tmp_path)
    llm._setaside["p1"] = time.time() + 600
    llm.__dict__.setdefault("_parked", {})["p1"] = "bad API key"
    reasons = llm._blocked_reasons()
    assert reasons.get("p1") == "set aside after repeated failures", reasons


def test_a_disabled_entry_the_worker_prefers_is_not_reported_as_disabled(
        tmp_path):
    """The enabled check has an override in candidacy: a disabled entry is
    admitted when it is the worker's preference, so "disabled" is not the gate
    that stopped it - the missing key is (main 12-16)."""
    from stick.llm import WORKER_PREF
    import os

    llm = _llm(tmp_path, enabled=False)
    # NO KEY, and the fixture has to say so: with K1 set the entry is admitted
    # and the map comes back empty, so the "?" fallback satisfies a != "disabled"
    # assertion without the gate ever being named. Absent, the gate is the key.
    had = os.environ.pop("K1", None)
    tok = WORKER_PREF.set("p1")
    try:
        reasons = llm._blocked_reasons()
    finally:
        WORKER_PREF.reset(tok)
        if had is not None:
            os.environ["K1"] = had
    assert reasons.get("p1") == "no key", reasons


def test_the_vision_filter_hands_its_dropped_names_to_the_line(tmp_path):
    """The vision door is the filter, and the map only knows what it is told.

    _blocked_reasons stopped asking _sees_images itself, so the names the
    candidacy filter dropped arrive as an argument. Nothing pinned that the
    argument is still passed: deleting blind=_blind left all the other tests
    green, because a blind entry with a key has no other reason and simply
    falls out of the map - the line then says the pool is blocked and cannot
    say that the photo is why. This drives a real vision call with one blind
    entry and one parked entry and asserts the exact map the line carries.
    """
    import os

    os.environ["K1"] = "test"
    os.environ["K2"] = "test"
    # p1 claims image input and the probe proved it blind, which is the case
    # the filter exists for: a gateway that drops the picture and answers 200.
    # p2 claims eyes too, so the setup still has a vision entry - otherwise the
    # call raises NoVisionProvider before the line is built at all, and this
    # would be measuring a different branch.
    blind = Provider(name="p1", base_url="http://127.0.0.1:9", api_key_env="K1",
                     model="m1", vision=True)
    parked = Provider(name="p2", base_url="http://127.0.0.1:9",
                      api_key_env="K2", model="m2", vision=True)
    llm = LLM(make_cfg(tmp_path, [blind, parked]))
    llm.__dict__["_eyes"] = {"p1": False}
    llm.__dict__.setdefault("_parked", {})["p2"] = "bad API key"
    seen = []
    llm.on_event = lambda name, **kw: seen.append((name, kw))
    with pytest.raises(Exception):
        run(asyncio.wait_for(
            llm._chat([{"role": "user", "content": "what colour is this"}],
                      needs_vision=True), timeout=20))
    cooling = [kw for name, kw in seen if name == "all_providers_cooling"]
    assert cooling, [n for n, _ in seen]
    reasons = cooling[0]["reasons"]
    assert reasons == {"p1": "cannot read images",
                       "p2": "parked: bad API key"}, reasons
