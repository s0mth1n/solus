"""Recollections are framed as recollections (COMPARISON copy candidates:
IronClaw's recall framing prompt - "near drop-in for the recall injection").

The mechanism is one sentence, and it exists because a fact recalled with no
framing reads as current state: the model repeats "he lives in Pune" from a
row that is three months old, with no check and no mention that something
newer may exist. The frame says three things: these are recollections, verify
before claiming, newer evidence wins.
"""

from solus import agent as A


def test_the_quick_lane_prompt_frames_its_memory():
    src = __import__("inspect").getsource(A)
    assert "These are recollections, not current state" in src
    assert "the newer one wins" in src


def test_the_frame_sits_above_the_memory_lines_not_below():
    """A caveat under the facts is read after the model has already taken
    them as state; the frame has to come first."""
    src = __import__("inspect").getsource(A)
    i = src.index("These are recollections")
    j = src.index("Memory you hold right now")
    assert i > j, (i, j)
