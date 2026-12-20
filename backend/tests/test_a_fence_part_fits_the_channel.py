"""A part of a long fence fits the channel it is going to (#362).

`_split_fence` reserved space by guessing what its own markers would cost -
`_m("```" + lang) + _m("\\n```") + 2` - and then added a line whenever the
running total allowed it. Two things fell out of that, both measured at
`2bbd44e9e`:

    split("```python\\n" + "x"*3990 + "\\n```", 4000) -> one part of 4004
    split("```\\n" + "y"*5000 + "\\n```", 4000)       -> one part of 5008

The first is four characters over - exactly the fence markers the reserve
did not account for - and the second is a single line with no path in the
loop that could ever refuse it. WhatsApp's cap is 4,000 and `whatsapp.send`
does not re-split, so both are messages that fail to send on one channel
while Telegram, which re-splits in `_cap_sources`, hides the bug.

Pinned as a property: every part a fence produces fits the channel, every
part is still code, and the pieces hold every character of the original
body.
"""
from solus import msgshape
from solus.whatsapp import TEXT_LIMIT

LIMIT = TEXT_LIMIT


def _fenced(lang: str, body: str) -> str:
    return "```" + lang + "\n" + body + "\n```"


def _bodies(parts: list[str]) -> list[str]:
    """The body of each part, with its own markers taken off."""
    out = []
    for p in parts:
        first, rest = p.split("\n", 1)
        assert first.startswith("```"), p[:40]
        assert rest.endswith("\n```"), p[-40:]
        out.append(rest[:-4])
    return out


def test_a_line_too_long_for_its_fence_still_fits_the_channel():
    """The measured case: 3,990 characters of code and a language tag."""
    text = _fenced("python", "x" * (LIMIT - 10))
    parts = msgshape.split(text, LIMIT)
    assert max(msgshape._m(p) for p in parts) <= LIMIT, (
        [len(p) for p in parts])
    assert "".join(_bodies(parts)) == "x" * (LIMIT - 10)


def test_a_code_line_longer_than_a_whole_part_is_cut_and_fenced():
    """5,000 characters on one line: nothing in the old loop could refuse it,
    so it went out as one 5,008-character part."""
    body = "y" * 5000
    parts = msgshape.split(_fenced("", body), LIMIT)
    assert len(parts) > 1, [len(p) for p in parts]
    assert max(msgshape._m(p) for p in parts) <= LIMIT, (
        [len(p) for p in parts])
    assert "".join(_bodies(parts)) == body
    for p in parts:
        assert p.startswith("```") and p.endswith("```"), p[:40]


def test_a_fence_that_fits_is_untouched():
    text = _fenced("python", "print(1)\nprint(2)")
    assert msgshape.split(text, LIMIT) == [text]


def test_a_long_fence_in_the_middle_of_prose_keeps_both_halves():
    prose = " ".join(f"w{i}" for i in range(400))
    body = "z" * 4500
    text = prose + "\n" + _fenced("python", body)
    parts = msgshape.split(text, LIMIT)
    assert max(msgshape._m(p) for p in parts) <= LIMIT, (
        [len(p) for p in parts])
    fenced = [p for p in parts if p.startswith("```")]
    assert fenced, "the code left without its markers"
    assert "".join(_bodies(fenced)) == body


def test_prose_still_concatenates_exactly():
    """The fence cut must not have bought its fix from the prose path."""
    text = " ".join(f"word{i}" for i in range(1500))
    parts = msgshape.split(text, LIMIT)
    assert "".join(parts) == text
    assert max(msgshape._m(p) for p in parts) <= LIMIT
