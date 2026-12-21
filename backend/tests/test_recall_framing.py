"""Recollections are framed as recollections (COMPARISON copy candidates:
IronClaw's recall framing prompt - "near drop-in for the recall injection").

The mechanism is one sentence, and it exists because a fact recalled with no
framing reads as current state: the model repeats "he lives in Exampletown" from a
row that is three months old, with no check and no mention that something
newer may exist. The frame says three things: these are recollections, verify
before claiming, newer evidence wins.

THE FRAME IS READ FROM THE PROMPT, NOT FROM THE SOURCE (12-18). These tests used
to grep `inspect.getsource(agent)` for the contiguous string "These are
recollections, not current state" and then index that same string. The product
builds the sentence across two adjacent literals, so the source text holds
`"recollections, not current state: check before "` and the contiguous phrase
never appears: the first test failed on wording the prompt does have, and the
second raised ValueError on a substring that is not in the file. A test that
reads source cannot see a sentence the product assembles, and it reports a
moved literal as a vanished behaviour.
"""
import tempfile

from solus import sysprompt as S
from test_core import make_app


def _memory_block(lane):
    """The system prompt's memory block, as the model is given it."""
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    app.store.add_message("chat", "user", "hello")
    app.store.memory_dump = lambda limit=40, now=None: ["a fact"]
    app.store.recall_answer = lambda q: []
    seen = []
    real = S.assemble

    def watched(segments, window, tool_chars=0):
        seen.append(list(segments))
        return real(segments, window, tool_chars)

    S.assemble = watched
    try:
        app._system_parts("hello", lane=lane, note="")
    finally:
        S.assemble = real
        srv.stop()
    blocks = [x for x in seen[0] if "Memory you hold right now" in x]
    assert len(blocks) == 1, blocks
    return blocks[0]


def test_the_quick_lane_prompt_frames_its_memory():
    block = _memory_block("quick")
    assert "recollections, not current state" in block, block
    assert "check before you claim" in block, block
    assert "the newer one wins" in block, block


def test_the_frame_sits_above_the_memory_lines_not_below():
    """A caveat under the facts is read after the model has already taken
    them as state; the frame has to come first."""
    block = _memory_block("quick")
    assert block.index("recollections, not current state") < block.index("a fact"), block


def test_the_front_lane_is_not_told_its_memory_is_only_a_recollection():
    """The sentence belongs to the quick lane: the front lane is answering him
    now and its memory is not a side channel to be hedged."""
    block = _memory_block("front")
    assert "recollections, not current state" not in block, block
