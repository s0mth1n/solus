"""A reply carries its own turn's reasoning and usage, or nothing (issue #294).

The second half of the report from the A34: the `reasoning` and `usage` fields
on a reply event belonged to an earlier turn - confirmed across four replies.
A reply that never went near a model ("/new is not available from the app", a
poller line) was sent with the previous turn's thinking and token count
attached, so a reader of the event stream was told last turn's reasoning was
this turn's.

The fix is an identity per turn: the agent marks every turn with a token, a
completed model call stamps what it produced with the token it ran under, and
the reply asks for its own turn's entry. No entry means no fields.
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from solus import appapi  # noqa: E402
from solus.agent import _turn_mark, _turn_unmark  # noqa: E402
from solus import llm as llmmod  # noqa: E402
from test_core import make_app  # noqa: E402


def _with_app(app):
    """The app stream is what carries these fields, and it exists only with
    the app api on (agent __init__ wires reply_meta the same way)."""
    api = appapi.register(app)
    api.reply_meta = app._reply_meta
    return api

USAGE = {"used": 10801, "prompt": 9000, "completion": 1801, "provider": "p1"}


def _events(app, kind="reply"):
    rows = app.store.db.execute(
        "SELECT payload FROM app_outbox WHERE type=? ORDER BY seq", (kind,)
    ).fetchall()
    return [json.loads(r["payload"]) for r in rows]


def _seed_call(app, turn, reasoning="Now answer the question from memory.",
               usage=USAGE):
    """What a completed model call leaves behind, for the turn it ran under."""
    app.llm.last_usage = dict(usage)
    app.llm.last_reasoning = reasoning
    app.llm.last_reasoning_ms = 1200
    app.llm._turn_meta[turn] = {"usage": dict(usage),
                                "reasoning": reasoning, "reasoning_ms": 1200}


def test_a_notice_outside_a_turn_carries_no_reasoning_and_no_usage(tmp_path):
    # THE LIVE CASE: a poller line, or any reply that is not a turn's answer.
    # The llm still holds the last turn's numbers; they are not its.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _with_app(app)
    try:
        _seed_call(app, "turn-1")

        async def go():
            app._emit_app("reply", text="The Telegram poller stopped.")
        asyncio.run(go())
        got = _events(app)
        assert got, "no reply event was written"
        assert "reasoning" not in got[-1], got[-1]
        assert "usage" not in got[-1], got[-1]
        assert "reasoning_ms" not in got[-1], got[-1]
    finally:
        srv.stop()


def test_a_reply_inside_a_turn_carries_that_turns_numbers(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _with_app(app)
    try:
        tok = llmmod.CALL_TURN.set("turn-2")
        try:
            _seed_call(app, "turn-1")          # the turn before this one
            _seed_call(app, "turn-2")          # this turn's own call

            async def go():
                app._emit_app("reply", text="Your spare phone is the A34.")
            asyncio.run(go())
            got = _events(app)[-1]
            assert got["usage"] == USAGE, got
            assert got["reasoning"] == "Now answer the question from memory."
        finally:
            llmmod.CALL_TURN.reset(tok)
    finally:
        srv.stop()


def test_a_new_turn_does_not_inherit_the_last_ones_numbers(tmp_path):
    # THE FOUR REPLIES IN A ROW: turn 1 calls the model and answers; turn 2
    # answers without one (a control reply, a refusal) and used to carry turn
    # 1's thinking and tokens.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        marks = _turn_mark(app, 1)
        try:
            turn1 = llmmod.CALL_TURN.get()
            _seed_call(app, turn1, reasoning="He wants a greeting in five "
                                             "words. Simple.")
        finally:
            _turn_unmark(marks)

        marks = _turn_mark(app, 2)
        try:
            assert llmmod.CALL_TURN.get() != turn1, (
                "two turns share one token, so a reply cannot tell them apart")
            assert app._reply_meta() == {}, app._reply_meta()
        finally:
            _turn_unmark(marks)
    finally:
        srv.stop()


def test_a_call_outside_a_turn_claims_no_turn(tmp_path):
    # Nothing may hand a call to a turn that did not make it: with no token
    # in context the call is stamped for nobody, and a later turn asking for
    # its numbers gets nothing.
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        class P:
            name = "p1"
            context = 0
        app.llm._stamp_last(P(), {"usage": {"total_tokens": 42},
                                  "reasoning": "thinking"})
        marks = _turn_mark(app, 3)
        try:
            assert app._reply_meta() == {}, app._reply_meta()
        finally:
            _turn_unmark(marks)
    finally:
        srv.stop()


def test_the_turn_meta_is_bounded(tmp_path):
    # a long-lived process would otherwise keep one entry per turn for ever
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.llm.TURN_META_KEEP = 4

        class P:
            name = "p1"
            context = 0
        for i in range(10):
            marks = _turn_mark(app, i)
            try:
                app.llm._stamp_last(P(), {"usage": {"total_tokens": i}})
            finally:
                _turn_unmark(marks)
        assert len(app.llm._turn_meta) <= 4, app.llm._turn_meta
    finally:
        srv.stop()
