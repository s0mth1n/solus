"""A long reply keeps its bold across a split, instead of showing the asterisks.

Our split runs on the source markdown, so a cut can land inside ``**bold**``
and both halves then carry one unbalanced marker: the HTML renderer finds no
pair, escapes it, and he reads literal asterisks on both sides of the
boundary - a formatting glitch that is really the splitter breaking
something it did not understand (main 12-16).

Hermes fixes exactly this for its own chunks (plugins/platforms/telegram/
telegram_chunking.py, split_formatted_mdv2 and _carry): an entity still open
at a chunk's end is closed there and reopened at the start of the next, so
both halves render styled. Their version is MarkdownV2-specific - it carries
``*``/``_``/``~``/``||`` against a Bot API parser and escapes the (N/M)
indicator - so what is ported here is the carry itself, against the
delimiters our own renderer knows: **bold**, __bold__, *italic*, _italic_.

The test is parametrised the way theirs is: every delimiter unit, at every
offset that moves the boundary through it.
"""

from stick import msgshape
from stick.telegram import _md_to_html, _rendered

LIMIT = 4000

UNITS = (
    ("**viktig fetstil**", "<b>"),
    ("__viktig fetstil__", "<b>"),
    ("*en kursiv rad*", "<i>"),
    ("_en kursiv rad_", "<i>"),
)


def _long(unit, pad):
    return "x" * pad + ("words " + unit + " more words ") * 260


def test_every_part_of_a_split_bold_is_balanced():
    for unit, tag in UNITS:
        for pad in range(0, 60, 3):
            parts = msgshape.split(_long(unit, pad), LIMIT)
            assert len(parts) > 1, (unit, pad)
            for part in parts:
                assert msgshape.open_marks(part) == [], (unit, pad, part[-60:])
                assert tag in _md_to_html(part), (unit, pad, part[-60:])


def test_no_part_shows_a_literal_marker():
    # the failure he saw: "**" on both sides of the cut, rendered as text
    for unit, tag in UNITS:
        for pad in range(0, 60, 3):
            for html, plain in _rendered(_long(unit, pad)):
                assert "**" not in html and "__" not in html, (unit, pad, html[-80:])
                assert tag in html, (unit, pad, html[-80:])


def test_the_carry_adds_nothing_that_was_not_there():
    # closing and reopening is the only change: the words are the same
    unit, _tag = UNITS[0]
    text = _long(unit, 7)
    parts = msgshape.split(text, LIMIT)
    stripped = "".join(p.replace("**", "", 1) if i else p for i, p in
                       enumerate(parts))
    assert msgshape._flat(stripped.replace("**", "")) == msgshape._flat(
        text.replace("**", ""))


def test_arithmetic_is_not_an_entity():
    # "5 * 3" must not gain a closing asterisk at the boundary, and must
    # never be read as emphasis
    text = ("five * three is fifteen " * 200)
    parts = msgshape.split(text, LIMIT)
    assert len(parts) > 1
    for part in parts:
        assert msgshape.open_marks(part) == []
        assert "<i>" not in _md_to_html(part)
    # nothing was inserted at any boundary
    assert msgshape._flat("\n".join(parts)) == msgshape._flat(text)


def test_an_escaped_marker_is_text_not_an_entity():
    text = ("Use \\*args here. " * 200) + "done"
    parts = msgshape.split(text, LIMIT)
    for part in parts:
        assert msgshape.open_marks(part) == []
        assert not part.rstrip().endswith("\\*"), part[-40:]


def test_a_marker_inside_a_code_span_is_not_an_entity():
    text = ("a `**not bold**` span " * 200) + "end"
    parts = msgshape.split(text, LIMIT)
    for part in parts:
        assert msgshape.open_marks(part) == []
