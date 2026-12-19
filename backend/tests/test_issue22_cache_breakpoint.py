"""Issue 22: the Anthropic cache breakpoint sits at the end of the stable head.

WHAT IS PINNED. Row 10 made the head of the front system message
byte-identical across two real turns (the turn's block id and clock ride the
"Now, for this turn" line after the voice). That is only worth something on
anthropic if the cache_control breakpoint stops there: the provider caches
everything up to the breakpoint and reuses it only when all of it matches.
With the breakpoint at the end of the whole message, the cached prefix took
in the turn's own values and the recalled memory, so it differed on every
turn and was never reused.

So the test builds two real turns (two messages, two clocks, two block ids),
sends each through the LLM to an anthropic provider, and reads back the part
of the system message up to and including the block that carries the
breakpoint. It asks three things:

1. That cached prefix is the same text on both turns.
2. It ends at the stable head's end - the position, found the way row 10's
   test finds it (the end of the voice line), not a total length - so a
   reworded rule cannot red this for the wrong reason.
3. The text is untouched: the blocks joined are the message byte for byte,
   and a provider that does not price the breakpoint gets the same request
   it got before (the system message as one string, no cache_control).
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402
from test_prompt_cache import FakeClient, _marked  # noqa: E402

from solus import tools  # noqa: E402
from solus.config import Config, Provider  # noqa: E402
from solus.llm import LLM  # noqa: E402

VOICE_HEAD = "\nVoice (from SOUL.md):\n"


def _two_real_turns(tmp_path, monkeypatch):
    """The front messages of two turns that differ in what a real pair
    differs in, plus where the stable head ends and each turn's values."""
    app, srv = make_app(tmp_path, {"front": [{"content": "hi"}],
                                   "worker": []})
    try:
        when1 = datetime(2026, 12, 8, 1, 5, tzinfo=timezone.utc)
        monkeypatch.setattr(app, "_local_now", lambda ts=None: when1)
        id1 = tools.new_untrusted_boundary()
        first = app._front_messages("hello there")
        when2 = datetime(2026, 12, 8, 1, 6, tzinfo=timezone.utc)
        monkeypatch.setattr(app, "_local_now", lambda ts=None: when2)
        id2 = tools.new_untrusted_boundary()
        second = app._front_messages("hello again")
        soul = app._soul()
    finally:
        srv.stop()
    ends = []
    for msgs in (first, second):
        system = msgs[0]["content"]
        v = system.index(VOICE_HEAD)
        ends.append(system.index("\n", v + len(VOICE_HEAD) + len(soul)) + 1)
    return (first, second), ends, (id1, id2), (when1, when2)


def _send(tmp_path, provider, messages):
    os.environ["K_ONE"] = "x"
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[provider], data_dir=str(tmp_path / "llm"),
                 prompt_cache=True)
    llm = LLM(cfg)
    fake = FakeClient()
    llm._client = fake
    asyncio.run(asyncio.wait_for(llm._call(provider, messages, [], 256), 30))
    return fake.bodies[0]


ANTHROPIC = Provider(name="anthropic", base_url="https://api.anthropic.com/v1",
                     api_key_env="K_ONE", model="claude-x")
OPENAI = Provider(name="openai", base_url="https://api.openai.com/v1",
                  api_key_env="K_ONE", model="gpt-x")


def _cached_prefix(body):
    """The system text up to and including the block with the breakpoint."""
    blocks = body["messages"][0]["content"]
    assert isinstance(blocks, list), blocks
    at = [i for i, b in enumerate(blocks) if "cache_control" in b]
    assert len(at) == 1, at                 # one breakpoint on the system
    return "".join(b["text"] for b in blocks[:at[0] + 1]), blocks


def test_the_anthropic_breakpoint_caches_the_stable_head_across_two_turns(
        tmp_path, monkeypatch):
    turns, ends, ids, whens = _two_real_turns(tmp_path, monkeypatch)
    assert ends[0] == ends[1]               # row 10: the head is the same
    stable_end = ends[1]

    prefixes = []
    for msgs in turns:
        body = _send(tmp_path, ANTHROPIC, msgs)
        cached, blocks = _cached_prefix(body)
        system = msgs[0]["content"]
        # the text is untouched: the blocks joined are the message
        assert "".join(b["text"] for b in blocks) == system
        assert all(b["type"] == "text" for b in blocks)
        # THE POSITION: the breakpoint closes the stable head, not the message
        assert len(cached) == stable_end, (
            f"the breakpoint sits at {len(cached)} of a {len(system)}-char "
            f"message; the stable head ends at {stable_end}, near "
            f"{system[len(cached) - 40:len(cached) + 20]!r}")
        assert cached == system[:stable_end]
        assert len(_marked(body)) == 1      # no tools here, so just the one
        # the rest of the request is what it was
        assert body["messages"][1:] == msgs[1:]
        prefixes.append(cached)

    # the cached prefix is the same text on both turns: a cache hit
    assert prefixes[0] == prefixes[1]
    # and the turn's own values are after it, where they are read again
    for volatile in (ids[0], ids[1], whens[0].strftime("%H:%M"),
                     whens[1].strftime("%H:%M")):
        assert volatile not in prefixes[0], volatile


def test_a_provider_that_does_not_price_it_gets_the_same_request(
        tmp_path, monkeypatch):
    turns, _ends, _ids, _whens = _two_real_turns(tmp_path, monkeypatch)
    for msgs in turns:
        body = _send(tmp_path, OPENAI, msgs)
        assert _marked(body) == []
        assert body["messages"] == msgs     # one string, as built


def test_a_message_without_the_turn_line_is_marked_at_its_end(tmp_path):
    system = "You are Solus, his agent. " * 20
    body = _send(tmp_path, ANTHROPIC, [{"role": "system", "content": system},
                                       {"role": "user", "content": "hi"}])
    blocks = body["messages"][0]["content"]
    assert blocks == [{"type": "text", "text": system,
                       "cache_control": {"type": "ephemeral"}}]
