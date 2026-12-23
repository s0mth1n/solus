"""The parts of a long message are the message (#338 follow-up).

A 6,239-character message split for Telegram arrived as 6,238 characters:
part one ended "the parking permit is" and part two began "under the mat",
so the person read "permit isunder". The splitter joined sentences with a
space while building a part and then started the next part at the sentence,
so the space the join implied was in neither part: one character per
boundary, on every message long enough to split, in the one path whose whole
promise is "approving sends all of it, not only the part shown".

Pinned as a property, not a mechanism: the concatenation of the parts is the
text, at several lengths and several boundary positions, including a cut
that falls exactly on a space and one that falls inside a word. The same
assertion catches the other direction too - a duplicated separator gives a
total one too many, and "permit is  under" reads as wrong as "isunder".
"""
from stick import msgshape

LIMIT = 4000


def _words(n: int, seed: str = "word") -> str:
    """Prose of exactly n characters: words separated by single spaces."""
    out = []
    total = 0
    i = 0
    while total < n:
        w = f"{seed}{i}"
        need = len(w) + (1 if out else 0)
        if total + need > n:
            # pad the last word so the text is exactly n characters
            w = w + "x" * (n - total - need)
        out.append(w)
        total += need
        i += 1
    return " ".join(out)[:n]


def test_the_parts_of_a_long_message_are_the_message():
    for n in (LIMIT + 1, 6239, 6299, 8001, 12000):
        text = _words(n)
        assert len(text) == n
        parts = msgshape.split(text, LIMIT)
        assert len(parts) > 1, (n, len(parts))
        assert "".join(parts) == text, (
            n, "parts sum to", sum(len(p) for p in parts))
        assert max(msgshape._m(p) for p in parts) <= LIMIT, (
            n, [len(p) for p in parts])


def test_a_cut_that_falls_exactly_on_a_space_keeps_it():
    """The space belongs to one side. Dropping it gives "isunder"; writing
    it on both gives "is  under" and a message one character too long."""
    text = "a" * (LIMIT - 1) + " " + "b" * 500
    parts = msgshape.split(text, LIMIT)
    assert len(parts) == 2, [len(p) for p in parts]
    assert "".join(parts) == text
    assert "".join(parts).count(" ") == 1
    assert max(msgshape._m(p) for p in parts) <= LIMIT


def test_a_cut_inside_a_word_loses_nothing():
    """No space to cut on at all: the parts are slices and still the text."""
    text = "z" * (LIMIT * 2 + 7)
    parts = msgshape.split(text, LIMIT)
    assert len(parts) == 3, [len(p) for p in parts]
    assert "".join(parts) == text
    assert max(msgshape._m(p) for p in parts) <= LIMIT


def test_paragraphs_and_lines_keep_their_newlines_at_the_cut():
    """A newline at the cut is the same defect in a different separator: the
    packer stripped it off the part that ended there."""
    para = _words(LIMIT - 40)
    text = para + "\n\n" + para + "\n\n" + para
    parts = msgshape.split(text, LIMIT)
    assert len(parts) > 1
    assert "".join(parts) == text, [len(p) for p in parts]
    assert max(msgshape._m(p) for p in parts) <= LIMIT, [len(p) for p in parts]


def test_every_sentence_boundary_is_the_same_message():
    """Boundary positions are what this defect depends on, so walk the cut
    across a whole sentence instead of trusting one length."""
    for pad in range(0, 120, 7):
        # a message does not end on the space it was written with: trailing
        # whitespace is not a cut, and the splitter is not asked to keep it
        text = ("the parking permit is under the mat. " * 400)[:6000 + pad].rstrip()
        parts = msgshape.split(text, LIMIT)
        assert "".join(parts) == text, (pad, [len(p) for p in parts])
        assert max(msgshape._m(p) for p in parts) <= LIMIT, (
            pad, [len(p) for p in parts])


def test_a_blank_run_at_the_cut_does_not_make_a_part_too_long():
    """The other promise in the same docstring: a part is at most `limit`.

    Giving the closing separator to the part that ends there was right and,
    on its own, pushed a part already at the limit over it: 4,000 a's, a run
    of blank lines and a tail gave parts of 4,002, 4,051 and 4,101. An
    oversized part is a send that fails, which is worse than the space it
    was fixing.
    """
    for n in (1, 50, 100):
        text = "a" * LIMIT + "\n" * (n + 1) + "tail"
        parts = msgshape.split(text, LIMIT)
        assert "".join(parts) == text, (n, [len(p) for p in parts])
        assert max(msgshape._m(p) for p in parts) <= LIMIT, (
            n, [len(p) for p in parts])


def test_a_sentence_at_the_limit_is_not_pushed_over_it():
    """The sentence branch had no backstop (#359 review).

    ("a" * 3999 + ". ") * 2 is two sentences of 4,000 characters each. The
    close correctly refuses to put the space on a part already at the limit,
    but the space then rides on the next sentence, which is itself at the
    limit: [4000, 4001]. _split_words was safe because it hard-cuts; the
    sentence branch had nothing. The property tests missed it because their
    sentences were 33 characters long.
    """
    # no trailing space: a message does not end on one, and the splitter is
    # not asked to keep whitespace after the last word
    text = ("a" * 3999 + ". ") * 2
    text = text.rstrip()
    parts = msgshape.split(text, LIMIT)
    assert "".join(parts) == text, [len(p) for p in parts]
    assert max(msgshape._m(p) for p in parts) <= LIMIT, [len(p) for p in parts]


def test_a_unit_at_the_limit_does_not_get_a_leading_separator_over_it():
    """The same shape at the top-level packer: a unit at the limit plus the
    newline it could not fit."""
    text = "b" * LIMIT + "\n" + "c" * LIMIT
    parts = msgshape.split(text, LIMIT)
    assert "".join(parts) == text, [len(p) for p in parts]
    assert max(msgshape._m(p) for p in parts) <= LIMIT, [len(p) for p in parts]
