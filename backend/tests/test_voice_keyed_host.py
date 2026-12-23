"""A host configured with only his own speech endpoint can speak.

Measured on main e0f4efc1 before this: engines(cfg) == ["keyed"] and
engine(cfg) == "keyed", so the speak tool was offered and /voice said nothing
was missing - and voice_plan(cfg, "en") answered "No speech engine is set up
on this host", so synthesize returned None and no note ever came. engines()
knew the host could speak; the plan did not. engines() and engine() are
measured here rather than patched, so a green means this host, not a fixture.
"""
import asyncio
import sys
import types

from stick import tts


class _Endpoint:
    base_url = "https://tts.example/v1"
    model = "tts-1"

    def __init__(self, key="sk-live"):
        self._k = key

    def api_key(self):
        return self._k


def _host(monkeypatch, endpoint, edge=False):
    """A cfg with no local voice folder, and edge_tts as the test wants it."""
    monkeypatch.setitem(sys.modules, "edge_tts",
                        types.ModuleType("edge_tts") if edge else None)
    return types.SimpleNamespace(tts=endpoint, data_dir="/nonexistent-voice",
                                 voice_local_dir="", voice_speed=1.0)


def test_a_keyed_only_host_is_planned_in_every_language(monkeypatch):
    cfg = _host(monkeypatch, _Endpoint())
    assert tts.engines(cfg) == ["keyed"]
    for lang in ("en", "hinglish", "hi"):
        plan = tts.voice_plan(cfg, lang)
        assert plan.get("engine") == "keyed", (lang, plan)
        assert "why" not in plan, (lang, plan)


def test_the_keyed_plan_reaches_his_endpoint(monkeypatch):
    cfg = _host(monkeypatch, _Endpoint())
    asked = []

    async def fake_keyed(text, endpoint):
        asked.append((text, endpoint))
        return b"OggS-audio", "ogg"
    monkeypatch.setattr(tts, "_keyed", fake_keyed)
    got = asyncio.run(tts.synthesize("Booked for 7:40 pm.", cfg,
                                     language="en"))
    assert got == (b"OggS-audio", "ogg"), got
    assert asked and asked[0][1] is cfg.tts, asked


def test_a_keyed_host_with_no_key_is_its_own_case(monkeypatch):
    """Configured but unkeyed is not "no engine configured", and it is not a
    keyed plan either: nothing is sent to an endpoint with no key."""
    cfg = _host(monkeypatch, _Endpoint(key=""))
    assert tts.engines(cfg) == []
    assert tts.engine(cfg) is None
    plan = tts.voice_plan(cfg, "en")
    assert "why" in plan and "engine" not in plan, plan
    traced = []
    assert asyncio.run(tts.synthesize("Booked for 7:40 pm.", cfg,
                                      trace=lambda *a, **k: traced.append(a),
                                      language="en")) is None
    assert traced and traced[0][0] == "tts_no_voice", traced


def test_a_host_with_edge_still_uses_edge(monkeypatch):
    """The fix does not steal the voice from a host that already speaks."""
    cfg = _host(monkeypatch, _Endpoint(), edge=True)
    assert tts.engines(cfg) == ["keyed", "edge"]
    for lang in ("en", "hinglish", "hi"):
        assert tts.voice_plan(cfg, lang)["engine"] == "edge", lang
    assert tts.engine(cfg) == "edge"


def test_a_gender_he_asked_for_is_not_faked_on_the_keyed_engine(monkeypatch):
    """The endpoint has one voice and no speed. Asking for a man's voice and
    getting that one anyway would be the engine doing something else."""
    cfg = _host(monkeypatch, _Endpoint())
    for want in ({"gender": "male"}, {"gender": "female"}):
        plan = tts.voice_plan(cfg, "en", want)
        assert "engine" not in plan, plan
        assert "one style" in plan["why"], plan


def test_every_host_that_names_an_engine_can_be_planned(monkeypatch):
    """The property the keyed host broke, over each single-engine host and
    the two-engine one: if engines() names something, a reply has an engine
    and engine() agrees with the plan about which one."""
    hosts = [
        ("keyed only", _Endpoint(), False),
        ("edge only", None, True),
        ("keyed and edge", _Endpoint(), True),
    ]
    for name, endpoint, edge in hosts:
        cfg = _host(monkeypatch, endpoint, edge=edge)
        assert tts.engines(cfg), name
        plan = tts.voice_plan(cfg, "en")
        assert plan.get("engine"), (name, plan)
        assert tts.engine(cfg) == plan["engine"], name
