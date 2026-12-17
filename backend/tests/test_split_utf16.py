"""The split counts what the platform counts: UTF-16 code units.

Telegram's 4096 is code units, not characters. An emoji is one character to
Python and two units to Telegram, so a reply of 2,500 emoji measured 2,500 to
len() and 5,000 to the platform - it went up as one message and came back
"message is too long", which is a reply he never sees.

Ported from NousResearch/hermes-agent, gateway/platforms/base.py:222
(`utf16_len`) and gateway/platforms/base_chunking.py (`chunk_markdown_message`
takes the measuring function as `len_fn` for exactly this reason).

The cap the splitter is given stays 4000, so the parts now cost at most 4000
units and sit under Telegram's 4096 with room for the markup the renderer adds.
"""

from solus import msgshape, telegram

CAP = 4000


def _units(s):
    return msgshape.utf16(s)


def test_an_emoji_costs_two_units_and_a_letter_costs_one():
    assert msgshape.utf16("abc") == 3
    assert msgshape.utf16("\U0001F600") == 2      # U+1F600, astral
    assert msgshape.utf16("\u20b9") == 1          # the rupee sign is BMP
    assert len("\U0001F600") == 1                 # and len() disagrees


def test_a_message_that_is_short_in_characters_and_long_in_units_splits():
    """2,500 emoji: 2,500 to len(), 5,000 to Telegram. Before the port this
    was one part and the platform refused it."""
    text = "\U0001F600" * 2500
    assert len(text) < 4096, "the old measure would have called this short"
    parts = msgshape.split(text, CAP)
    assert len(parts) >= 2, [len(p) for p in parts]
    for p in parts:
        assert _units(p) <= CAP, _units(p)
    assert "".join(parts) == text, "every character, in order, exactly once"


def test_a_message_just_under_the_cap_in_units_stays_one_part():
    text = "\U0001F600" * 2000                    # exactly 4,000 units
    assert _units(text) == 4000
    assert msgshape.split(text, CAP) == [text]


def test_every_part_of_a_mixed_message_is_under_the_cap_in_units():
    text = "\n".join(["line with an emoji \U0001F600 and words " * 4] * 60)
    parts = msgshape.split(text, CAP)
    assert len(parts) > 1
    for p in parts:
        assert _units(p) <= CAP, _units(p)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_the_telegram_door_uses_the_same_measure():
    """telegram._split is the only path a reply takes to him, so the rule has
    to hold there and not only in msgshape."""
    parts = telegram._split("\U0001F600" * 3000)
    assert len(parts) >= 2
    for p in parts:
        assert _units(p) <= 4096, _units(p)


def test_plain_ascii_still_splits_the_way_it_did():
    text = "\n".join(["a line of ordinary words that is not special"] * 300)
    parts = msgshape.split(text, CAP)
    assert len(parts) > 1
    for p in parts:
        assert _units(p) <= CAP
        assert len(p) <= CAP
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")
