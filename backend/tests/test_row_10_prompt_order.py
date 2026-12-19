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
Here the clock and the turn's block id are held, because both are rendered
INSIDE the rules today; see the xfail below for what that costs.
"""
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402

from solus import agent as agent_mod  # noqa: E402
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
        boundary = tools.new_untrusted_boundary()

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
    head = prompts.front_system(
        app.cfg, app._today_str(), app._zone_for_prompt(),
        when.strftime("%H:%M"), agent_mod._utc_stamp(when),
        lang_clause=app._lang_clause(text), untrusted_id=boundary)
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


@pytest.mark.xfail(strict=True, reason=(
    "KNOWN GAP (12-19): the turn's block id is rendered at about char 300 of "
    "FRONT and the clock in rule 7 at about char 8300, so across two real "
    "turns the byte-identical prefix ends at the id. Moving both to a line "
    "at the end of the message is an owner decision: the id sits next to the "
    "sentence that explains it (12-17) and REG-147 pins the instant on the "
    "rule that says how to use it. When it is fixed this XPASSes and fails."))
def test_two_real_turns_share_the_whole_stable_head(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "hi"}],
                                   "worker": []})
    try:
        _hold_clock(app, monkeypatch,
                    datetime(2026, 12, 8, 1, 5, tzinfo=timezone.utc))
        tools.new_untrusted_boundary()          # what a turn does first
        first = _system(app, "hello there")
        _hold_clock(app, monkeypatch,
                    datetime(2026, 12, 8, 1, 6, tzinfo=timezone.utc))
        tools.new_untrusted_boundary()          # the next turn
        second = _system(app, "hello again")
    finally:
        srv.stop()
    v = second.index(VOICE_HEAD)
    assert _shared(first, second) > v
