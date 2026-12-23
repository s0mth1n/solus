"""A fenced part counts the fence it carries (#362).

`_split_fence` decided how much code fits by subtracting a `reserve` from the
limit, but the reserve counted the markers wrongly and the check was skipped
for the first line of a part. A 3,990-character line inside a ```python fence
came out as a 4,004-character part and a 5,000-character one as 5,014 - over
WhatsApp's 4,096 body cap, which does not re-split what it is handed, so the
message failed there and worked on Telegram only because Telegram re-splits.

Pinned here: every part is within the limit, the code comes back whole and in
order, and every part is still a closed fence around its own lines.
"""
from stick import msgshape

LIMIT = 4000


def _code_lines(parts: list[str]) -> list[str]:
    """The code lines of a set of fenced parts, in order."""
    out: list[str] = []
    for part in parts:
        lines = part.split("\n")
        assert lines[0].startswith("```"), part[:40]
        assert lines[-1].strip() == "```", part[-40:]
        out.extend(lines[1:-1])
    return out


def test_the_fence_path_measures_the_part_it_emits():
    """THE FIRST CAUSE, ON ITS OWN (#362).

    No `_flat`, no fallback, no `split`: this is what _split_fence returns
    for a line longer than the room the fence leaves. On main it is [4004]
    for the 3,990 line and [5014] for the 5,000 one, which is the arithmetic
    producing an oversized part with nothing else involved.
    """
    for n in (3990, 5000):
        text = "```python\n" + "x" * n + "\n```"
        unit = msgshape._units(text.split("\n"))[0]
        parts = msgshape._split_fence(unit, LIMIT)
        assert all(msgshape._m(p) <= LIMIT for p in parts), (
            n, [msgshape._m(p) for p in parts])
        assert "".join(_code_lines(parts)) == "x" * n, (
            "the code did not come back whole")


def test_a_long_code_line_survives_the_whole_splitter():
    """THE SECOND CAUSE, ON ITS OWN (#362).

    The parts _split_fence returns are correct, and then the "nothing was
    lost" guard compares them with their source, decides they differ (every
    part carries its own fence, and a cut line becomes two lines) and hands
    the whole thing to the unfenced fallback. This goes through split() so
    that path is on it: revert the _flat change alone and this test reds
    while the one above stays green.
    """
    for n in (3990, 5000):
        text = "```python\n" + "x" * n + "\n```"
        parts = msgshape.split(text, LIMIT)
        assert all(msgshape._m(p) <= LIMIT for p in parts), (
            n, [msgshape._m(p) for p in parts])
        # a cut inside a code line is a part boundary, so the pieces carry
        # no newline the source did not have: compare the characters
        assert "".join(_code_lines(parts)) == "x" * n, (
            "the code did not come back whole")


def test_a_long_line_between_short_ones_keeps_the_order():
    text = ("```\nfirst\n" + "z" * 5000 + "\nlast\n```")
    parts = msgshape.split(text, LIMIT)
    assert all(msgshape._m(p) <= LIMIT for p in parts), (
        [msgshape._m(p) for p in parts])
    # EVERY BODY LINE IS A WHOLE SOURCE LINE, or a piece of the one long
    # line: no two source lines are merged. A character join cannot see a
    # merge, and merging two short lines inside a cut block is invisible to
    # _flat by design - so the place to notice it is here, where the lines
    # are produced, and the next person to edit _split_fence is exactly the
    # person who would make that edit.
    merged: list[str] = []
    for ln in _code_lines(parts):
        if merged and ln and set(ln) == {"z"} and set(merged[-1]) == {"z"}:
            merged[-1] += ln
        else:
            merged.append(ln)
    assert merged == ["first", "z" * 5000, "last"], [len(m) for m in merged]


def test_an_ordinary_fence_still_splits_between_lines():
    """The fix must not turn a normal long block into hard cuts: lines are
    still the unit, and each part still carries its own fence."""
    lines = [f"line {i:04d} " + "q" * 60 for i in range(200)]
    text = "```\n" + "\n".join(lines) + "\n```"
    parts = msgshape.split(text, LIMIT)
    assert len(parts) > 1, [msgshape._m(p) for p in parts]
    assert all(msgshape._m(p) <= LIMIT for p in parts)
    # no line was cut, so the lines come back exactly, in order
    assert "\n".join(_code_lines(parts)) == "\n".join(lines)
    # every part ends on a whole line: no part starts mid-line
    for part in parts:
        body = part.split("\n")[1:-1]
        assert all(ln.startswith("line ") for ln in body), body[:2]


def test_a_fence_body_with_spaces_is_not_sent_to_the_fallback():
    """The ordinary input (#362 review).

    Code that reads like prose. `_flat` rstripped each fence body, so a body
    that ended in a space - which happens whenever a cut lands right after
    one - compared one character short, the guard rejected a correct split,
    and `split()` handed the block to the unfenced fallback: part 0 opening a
    fence and never closing it, the last part ending with a stray one.

    Four of these bodies are the shapes the reviewer measured. The one that
    survived before was the one whose cut landed mid-word, which is why every
    body in this file used to be space-free.
    """
    cases = {
        "words": "```\n" + " ".join(["word"] * 1000) + "\n```",
        "x-space": "```\n" + "x " * 2500 + "\n```",
        "double spaces": "```\n" + "a  " * 1400 + "\n```",
        "cut after a space": "```\n" + "y" * 3985 + " " + "z" * 100 + "\n```",
        "short lines": "```\n" + "\n".join(["ab cd "] * 700) + "\n```",
    }
    for name, text in cases.items():
        unit = msgshape._units(text.split("\n"))[0]
        fenced = msgshape._split_fence(unit, LIMIT)
        assert msgshape.split(text, LIMIT) == fenced, (
            name, "the split went to the fallback")
        assert all(msgshape._m(p) <= LIMIT for p in fenced), (
            name, [msgshape._m(p) for p in fenced])
