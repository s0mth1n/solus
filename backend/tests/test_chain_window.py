"""A provider that cannot hold the floor is not a candidate.

WHY (main 12-17). The chain built its candidates from the config order, the
pin and the cooldown ladder, and never asked how big any window was: an 8k
entry was picked for a front turn whose rules, capabilities and tool schemas
cannot fit in 8k, so the turn either went out and came back truncated or was
refused every time. Refusing in a loop is worse than not offering the route.

The awkward cases are the point of these tests: an unknown context is not a
small one, and his pin is his choice even when the pinned entry is too small.
"""

import os
import tempfile

from solus.config import Config, Provider
from solus.llm import LLM


def _llm(providers, pin=None):
    for p in providers:
        os.environ.setdefault(p.api_key_env, "x")
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=providers, data_dir=tempfile.mkdtemp())
    llm = LLM(cfg)
    if pin:
        llm.pin_provider(pin)
    return llm


def _p(name, context):
    return Provider(name=name, base_url="https://%s.example/v1" % name,
                    model="m-" + name, api_key_env="K_" + name.upper(),
                    context=context)


def test_an_8k_and_a_16k_picks_the_16k():
    llm = _llm([_p("small", 8000), _p("roomy", 16000)])
    llm.min_context = 11750
    got = [p.name for p in llm._window_filter(llm._available())]
    assert got == ["roomy"], got


def test_two_8k_entries_take_the_larger_and_record_once():
    notes = []
    llm = _llm([_p("small", 8000), _p("biggish", 9000)])
    llm.min_context = 11750
    llm.on_event = lambda ev, **kw: notes.append((ev, kw))
    got = [p.name for p in llm._window_filter(llm._available())]
    assert got == ["biggish"], got
    assert [e for e, _k in notes] == ["chain_all_under_floor"], notes
    _ev, kw = notes[0]
    assert kw["chosen"] == "biggish" and kw["need"] == 11750
    assert kw["short"] == 11750 - 9000
    # a second identical pick says nothing new
    llm._window_filter(llm._available())
    assert len(notes) == 1, notes


def test_an_unknown_context_is_not_a_small_one():
    llm = _llm([_p("declared", 0), _p("small", 8000)])
    llm.min_context = 11750
    got = [p.name for p in llm._window_filter(llm._available())]
    assert got == ["declared"], got


def test_a_pinned_small_entry_is_kept_and_named():
    notes = []
    llm = _llm([_p("small", 8000), _p("roomy", 16000)], pin="small")
    llm.min_context = 11750
    llm.on_event = lambda ev, **kw: notes.append((ev, kw))
    got = [p.name for p in llm._window_filter(llm._available())]
    assert got == ["small"], got          # his pin, not a quiet switch
    assert [e for e, _k in notes] == ["chain_pin_under_floor"], notes
    assert notes[0][1]["pinned"] == "small"


def test_no_floor_means_no_filter():
    llm = _llm([_p("small", 8000)])
    got = [p.name for p in llm._window_filter(llm._available())]
    assert got == ["small"], got


def test_window_shortfall_names_the_entry_he_would_get():
    llm = _llm([_p("small", 8000), _p("biggish", 9000)])
    assert llm.window_shortfall(11750) == ("biggish", 9000)
    # nothing short: no note, so the refusal does not invent an entry
    assert llm.window_shortfall(8000) == ("", 0)
    # an unknown context is not a number to report
    llm2 = _llm([_p("declared", 0)])
    assert llm2.window_shortfall(11750) == ("", 0)
    # and it honours the pin: the entry named is the one he would get
    llm3 = _llm([_p("small", 8000), _p("biggish", 9000)], pin="small")
    assert llm3.window_shortfall(11750) == ("small", 8000)
