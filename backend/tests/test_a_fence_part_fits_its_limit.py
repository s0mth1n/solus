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
from solus import msgshape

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


def test_a_fence_line_longer_than_the_room_does_not_make_a_part_too_long():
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
    assert "".join(_code_lines(parts)) == "first" + "z" * 5000 + "last"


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
