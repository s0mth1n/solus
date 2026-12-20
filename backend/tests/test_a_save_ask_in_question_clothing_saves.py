"""An explicit save in question clothing saves (#294, rule 32).

Found on the A34 against main 9255af7. He said "remember that my spare phone
is the A34" and the remember tool refused it:

    refused: that message was a question - answer it from memory or search
    instead of saving it

and the fact only landed later through the background extractor, which is why
the same sentence worked or did not from the outside.

The turn-level guard read a leading question word as a retrieval, and the
extractor had the exception for it ("can you remember that ...?" still writes,
dogfood parity K2) while the tool did not: two readings of one sentence, and
the deliberate path was the one that lost. What is pinned here is the pair -
a save request phrased as a question saves, a question that asks for something
back still refuses - and that both paths read one cue.
"""
import asyncio

import pytest

from test_core import make_app, run
from solus import tools


SAVE_ASKS = [
    "can you remember that my spare phone is the A34",
    "could you save this: my spare phone is the A34",
    "will you remember that my spare phone is the A34",
    "remember that my spare phone is the A34",
    "hey, remember that my spare phone is the A34",
]

REAL_QUESTIONS = [
    "what is my spare phone",
    "which phone do i use as a spare",
    "do i have a spare phone",
]


def _app(tmp_path, text, turn):
    app, srv = make_app(tmp_path, {
        "front": [{"tool_calls": [("remember", {"kind": "fact",
                                                "text": text})]},
                  {"content": "ok"}],
        "memory": [{"content": "NOTHING"}] * 6,
        "supersede": [{"content": "NONE"}] * 6,
        "quick": [{"content": "ok"}] * 6})
    async def go():
        await app.handle({"text": turn, "message_id": 1, "chat_id": 555})
        await asyncio.sleep(0.5)
    run(asyncio.wait_for(go(), 30))
    srv.stop()
    return app


def _rows(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


@pytest.mark.parametrize("turn", SAVE_ASKS)
def test_a_save_request_phrased_as_a_question_saves(tmp_path, turn):
    app = _app(tmp_path, "my spare phone is the A34", turn)
    assert any("A34" in r for r in _rows(app)), (turn, _rows(app))


@pytest.mark.parametrize("turn", REAL_QUESTIONS)
def test_a_question_that_wants_something_back_still_refuses(tmp_path, turn):
    app = _app(tmp_path, "my spare phone is the A34", turn)
    assert _rows(app) == [], (turn, _rows(app))


def test_the_tool_and_the_extractor_read_one_cue():
    """One cue, two readers: the drift is what made the two paths disagree."""
    from solus import store
    from solus.agent import Solus          # noqa: F401 - import order only
    for phrase in ("remember that my spare phone is the A34",
                   "can you remember that x",
                   "save this: x",
                   "keep in mind that x"):
        assert store.SAVE_CUE.search(phrase), phrase
    for phrase in ("what did i save last week", "what is my spare phone"):
        assert not store.SAVE_CUE.search(phrase), phrase


def test_the_tool_names_the_refusal_it_gives(tmp_path):
    """The refusal is a sentence the model can pass on, not a silent no."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}] * 4,
        "memory": [{"content": "NOTHING"}] * 4,
        "quick": [{"content": "ok"}] * 4})
    ctx = tools.ToolContext(None, app.store)
    ctx.is_worker = False
    from solus import agent as A
    token = A._TURN_TEXT.set("what is my spare phone")
    try:
        out = run(tools.run_tool("remember",
                                 {"kind": "fact",
                                  "text": "my spare phone is the A34"},
                                 ctx, app=app))
    finally:
        A._TURN_TEXT.reset(token)
    assert out.startswith("refused:"), out
    assert "question" in out, out
    srv.stop()
