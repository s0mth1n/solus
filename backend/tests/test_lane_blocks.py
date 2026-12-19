"""His blocks are in every lane, and only the conversation's are not.

THE DIVERGENCE THIS CLOSES (12-17). Three lanes build a system message: the
front turn, a side chat and the quick lane. The side chat and the quick lane
carried neither his standing rules nor the facts he pinned, so the same agent
told a different story about who it works for depending on which lane answered.
Main's ruling: standing rules and pinned facts are HIS, not the conversation's,
so every lane carries them. Notes, recalled memory, the running summary and the
tasks in flight are conversation-scoped, so a lane that is not that
conversation does not get them.

Each test names what must be there and what must not, because "carries his
rules" and "does not carry the main chat's summary" are two different claims
and a lane can fail either.
"""

import asyncio
import tempfile
from datetime import datetime, timedelta, timezone

from test_core import make_app, run


def _app():
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    app.store.chat_summary_set("He talked about the main chat's roof.", 1)
    app.store.daily_notes_recent = lambda: ["a note from today"]
    app.store.memory_dump = lambda limit=40, now=None: ["a recalled fact"]
    app.store.recall_answer = lambda q: []
    app.store.pinned_facts = lambda limit=40: ["kept: the gate code is 4417"]
    app.store.instructions = lambda limit=20: [{"text": "be terse"},
                                               {"text": "never invent"}]
    app._context_info = lambda: {"full_tokens": 32000, "used_tokens": 0,
                                 "source": "estimate"}
    return app, srv


HIS = ("Standing rules from the owner", "Kept for good")
CONVERSATION = ("Notes from today and yesterday",
                "Earlier in this chat (a running summary")


def _system_of(app, seen):
    return seen[-1][0]["content"] if seen else ""


def test_the_front_carries_his_blocks_and_the_conversation_blocks():
    app, srv = _app()
    system = app._front_messages("what did i say")[0]["content"]
    for marker in HIS:
        assert marker in system, marker
    for marker in CONVERSATION:
        assert marker in system, marker
    srv.stop()


def test_a_side_chat_carries_his_blocks_and_not_the_main_conversation():
    app, srv = _app()
    seen = []

    async def fake_chat(msgs, **kw):
        seen.append(msgs)
        return {"content": "ok"}

    app.llm.chat = fake_chat
    made = run(app.side_action("create", {"title": "t"}))
    sid = made["id"]
    run(app.side_action("message", {"id": sid, "text": "what did i say"}))
    system = _system_of(app, seen)
    assert system, "the side chat built no message"
    for marker in HIS:
        assert marker in system, marker
    for marker in CONVERSATION:
        assert marker not in system, marker
    srv.stop()


def test_the_quick_lane_carries_his_blocks_and_not_the_main_conversation():
    app, srv = _app()
    seen = []

    async def fake_chat(msgs, **kw):
        seen.append(msgs)
        return {"content": "DEFER"}

    app.llm.chat = fake_chat
    # the lane's guards, set to what a turn in progress looks like
    app._turn_started = asyncio.new_event_loop().time() - 60
    app.cfg.quick_lane_after = 0
    from solus import lookup as _lookup
    real_ok = _lookup.quick_ok
    _lookup.quick_ok = lambda t: True
    try:
        async def go():
            await app._handle_lock.acquire()
            try:
                return await app._quick_lane({"text": "what is my name?"})
            finally:
                app._handle_lock.release()
        run(go())
    finally:
        _lookup.quick_ok = real_ok
    system = _system_of(app, seen)
    if not system:
        # the lane's guards are its own business; if it declined, say so
        # rather than passing on a message it never built
        raise AssertionError("the quick lane built no message to check")
    for marker in HIS:
        assert marker in system, marker
    for marker in CONVERSATION:
        assert marker not in system, marker
    srv.stop()


def test_his_blocks_are_defined_once():
    """One definition, so a lane cannot carry a different copy of his rules.
    A structural guard: it says the definition is shared, not that every lane
    uses it - the three tests above say that."""
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[1] / "solus" / "agent.py"
    text = src.read_text(encoding="utf-8")
    assert text.count("def _his_blocks(self)") == 1
    # one definition, read once, inside the one builder every lane calls
    assert text.count("self._his_blocks()") == 1
    # FOUR CALL SITES, AND THE FOURTH IS THE MEASUREMENT (12-19): the front
    # lane, the quick lane, the worker path and the context-floor probe that
    # builds the message only to measure how small it can get before the
    # tools do not fit. The count is a guard against a lane growing its own
    # builder again, so it names the number the tree actually has rather
    # than the number it had when the guard was written.
    assert text.count("self._system_parts(") == 4
