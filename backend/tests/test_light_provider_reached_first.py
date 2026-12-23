"""Row 85: which turns reach the light provider first, driven end to end.

The light flag is configuration (Provider.light) and LLM._available_inner
puts light-flagged entries first when a call asks for light. Two things on
the front door ask for it:
  - the front agent's own _effort_tier: a short plain-chat turn is "simple"
    and goes to the light entry first (a turn that needs a tool is switched
    back off light, which tests/test_light_turn.py covers);
  - explicit fast mode: llm.fast makes the front chat call pass light=True.

tests/test_hermes_core.py::test_fast_forces_light_on_front_chat_calls stubs
_chat_inner, so it shows the flag is passed and nothing past that, and
tests/test_light_turn.py::test_a_short_chat_turn_stays_light reads the light
flag off the trace, not which provider answered. These drive a real turn
through the provider chain and read who served it.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick.agent import _effort_tier, _names_tool_work  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 19, 11, 0, tzinfo=IST)

#: plain chat, short enough to be "simple"
SHORT_CHAT = "how are you"

#: plain chat long enough that _effort_tier does not call it simple, with no
#: tool word, so the only thing that can make it light is fast mode
LONG_CHAT = ("tell me a bit about the old harbour town my grandmother grew "
             "up in, the one by the sea")


def _app(tmp_path):
    """p1 is the ordinary front entry, p2 is marked light."""
    def step(body):
        return {"content": "It was a fishing town."}
    app, srv = make_app(tmp_path, {"front": [step] * 4, "worker": [step]},
                        two_providers=True)
    app.cfg.providers[1].light = True
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    app.events = events
    return app, srv


def _first_turn(app, srv, text):
    async def go():
        await app.handle({"text": text, "message_id": 1})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    turns = [f for e, f in app.events if e == "llm_turn"]
    assert turns, [e for e, _f in app.events]
    return turns[0]


def test_the_asks_are_what_the_tests_say_they_are():
    assert _effort_tier(SHORT_CHAT) == "simple"
    assert _effort_tier(LONG_CHAT) != "simple"
    assert not _names_tool_work(SHORT_CHAT)
    assert not _names_tool_work(LONG_CHAT)


def test_a_short_chat_turn_reaches_the_light_provider_first(tmp_path):
    """The front agent's own classifier routes this one: no fast mode, no
    caller flag, and the light entry answers. Breaking the
    `tier = _effort_tier(user_content)` call in _front_loop_raw reds this."""
    turn = _first_turn(*_app(tmp_path), SHORT_CHAT)
    assert turn.get("light") is True, turn
    assert turn.get("provider") == "p2", turn


def test_fast_mode_reaches_the_light_provider_first(tmp_path):
    """Fast on, a long plain-chat turn that _effort_tier keeps off light is
    served by the light entry first. Taking out the `kw["light"] = True`
    line in _chat turns this red."""
    app, srv = _app(tmp_path)
    app.llm.fast = True
    turn = _first_turn(app, srv, LONG_CHAT)
    assert turn.get("provider") == "p2", turn


def test_an_ordinary_long_turn_does_not_reach_the_light_provider(tmp_path):
    """The other side: the same turn with fast off stays on the ordinary
    front entry, so the two reds above are the routing's and not the
    chain's."""
    turn = _first_turn(*_app(tmp_path), LONG_CHAT)
    assert turn.get("light") is False, turn
    assert turn.get("provider") == "p1", turn
