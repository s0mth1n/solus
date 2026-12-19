"""Row 10: the front system message is built stable blocks first, volatile last.

WHAT IS PINNED. The order of the blocks in the message `_system_parts`
assembles, not the wording of any of them. Two builds are made that differ in
everything a conversation changes from one message to the next - his message,
the recalled memory, today's notes, a task in flight, the running summary -
and the test asks two things of the pair:

1. The head of the message is byte-identical between them. The head is the
   typed rules and the capability block (`prompts.front_system`, which must be
   the very first thing in the message), then the weekdays list, the worker
   note and the voice. That is the part a provider can cache, and it can only
   be cached if nothing that changes per message is written into it.
2. Every volatile block sits after that head, and the recalled memory - the
   block that changes on every message, because recall is keyed on the message
   - closes the message.

The earlier check (tests/test_fixes.py::test_front_system_prompt_stable_prefix)
measured the shared prefix against the length of FRONT alone and compared one
pair of headers, so a volatile block moved in between FRONT and the voice, or
a running-tasks block moved to the top, left it green. It also read the real
clock twice, so a pair built across a minute boundary differed inside rule 7.

THE OTHER HALF, MEASURED HERE (12-19). Order is not caching: a block can be in
the right place and still carry a value that changes on every message, and the
prefix ends there. That is what had happened - the turn's block id was written
about 300 characters into FRONT and the clock in rule 7 about 8,300 in, so two
real turns shared 301 characters of an 18.8k head. Both values now ride
prompts.now_block(), which agent._system_parts appends after the voice, and
the rules name that line. `test_two_real_turns_share_the_whole_stable_head`
builds two real turns - two clocks, two block ids - and measures the prefix;
it also reds if a volatile value is ever rendered back inside the head.
"""
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402

from solus import prompts, tools  # noqa: E402

# the per-message blocks, by the text each one starts with
VOLATILE_HEADS = (
    "\nNotes from today and yesterday",
    "\nRunning tasks right now",
    "\nEarlier in this chat",
    "\nMemory you hold right now",
)
VOICE_HEAD = "\nVoice (from SOUL.md):\n"


def _shared(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _hold_clock(app, monkeypatch, when):
    monkeypatch.setattr(app, "_local_now", lambda ts=None: when)


def _system(app, text):
    return app._front_messages(text)[0]["content"]


def test_volatile_blocks_close_the_message_and_leave_the_head_alone(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "hi"}],
                                   "worker": []})
    try:
        when = datetime(2026, 12, 8, 1, 5, tzinfo=timezone.utc)
        _hold_clock(app, monkeypatch, when)

        app.store.remember("fact", "he likes teal", status="confirmed")
        first = _system(app, "hello there")

        # everything a conversation moves between two messages
        app.store.remember("fact", "his sister is Meera", status="confirmed")
        from solus.dates import owner_day
        app.store.daily_note_add("closed the thread about trains",
                                 day=owner_day())
        app.store.task_create("compare two phones", "brief for the worker")
        app.store.chat_summary_set("we talked about phones and trains", 0)
        text = "something else entirely"
        second = _system(app, text)
    finally:
        srv.stop()

    # the typed rules and the capability block open the message, unchanged
    head = prompts.front_system(app.cfg, lang_clause=app._lang_clause(text))
    assert second.startswith(head), (
        "the front system message does not open with the typed rules and the "
        "capability block")

    # the stable head runs through the voice, and is byte-identical
    v = second.index(VOICE_HEAD)
    stable_end = second.index("\n", v + len(VOICE_HEAD) + len(app._soul())) + 1
    assert stable_end > len(head)
    shared = _shared(first, second)
    assert shared >= stable_end, (
        f"shared prefix {shared} of a {stable_end}-char stable head: a block "
        f"that changes per message was written into it, near "
        f"{second[shared:shared + 60]!r}")
    for word in ("Meera", "trains", "compare two phones"):
        assert word not in second[:stable_end], word

    # every per-message block comes after the head, and memory closes it
    at = {}
    for h in VOLATILE_HEADS:
        assert h in second, h
        at[h] = second.index(h)
        assert at[h] >= stable_end, (h, at[h], stable_end)
    mem = at["\nMemory you hold right now"]
    assert mem == max(at.values()), at
    assert second.rindex("Meera") > mem
    tail = second[mem:]
    for h in VOLATILE_HEADS[:-1]:
        assert h not in tail, f"{h!r} after the memory block"


def test_two_real_turns_share_the_whole_stable_head(tmp_path, monkeypatch):
    """THE MEASUREMENT THE CACHE LIVES OR DIES ON (12-19).

    Two turns that differ in everything a real pair differs in - his message,
    the block id, the clock - and the byte-identical prefix has to reach the
    end of the stable head. It was 301 characters of an 18.8k head while the
    id sat in the first paragraph and the clock in rule 7; with both on the
    turn's own line it is 19,216, which is the head plus the part of that line
    before the clock.

    The second half is the guard the fix needs: a volatile value rendered back
    inside the head reds this even when the ordering still looks right, which
    is the shape the old check missed."""
    app, srv = make_app(tmp_path, {"front": [{"content": "hi"}],
                                   "worker": []})
    try:
        when1 = datetime(2026, 12, 8, 1, 5, tzinfo=timezone.utc)
        _hold_clock(app, monkeypatch, when1)
        id1 = tools.new_untrusted_boundary()    # what a turn does first
        first = _system(app, "hello there")
        when2 = datetime(2026, 12, 8, 1, 6, tzinfo=timezone.utc)
        _hold_clock(app, monkeypatch, when2)
        id2 = tools.new_untrusted_boundary()    # the next turn
        second = _system(app, "hello again")
    finally:
        srv.stop()

    v = second.index(VOICE_HEAD)
    stable_end = second.index("\n", v + len(VOICE_HEAD)
                              + len(app._soul())) + 1
    shared = _shared(first, second)
    assert shared >= stable_end, (
        f"shared prefix {shared} of a {stable_end}-char stable head: a value "
        f"that changes per turn is rendered inside the head, near "
        f"{second[shared:shared + 60]!r}")

    # both values reach the model, on the turn each belongs to
    assert id1 != id2 and id1 in first and id2 in second
    assert f"and his time is {when1.strftime('%H:%M')}" in first
    assert f"and his time is {when2.strftime('%H:%M')}" in second
    # and neither is inside the head: this is the line that reds the day one
    # of them is rendered back into it
    head = second[:stable_end]
    for volatile in (id2, when2.strftime("%H:%M"), app._today_str()):
        assert volatile not in head, (
            f"{volatile!r} is rendered inside the stable head again: the "
            "prefix ends there and the cache is gone")
