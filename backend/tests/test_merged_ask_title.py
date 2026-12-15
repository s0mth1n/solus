"""A merged burst's internal tag is never part of a title.

Live 12-15 on the integration branch, burst of four: the ack he read was

  "Looking into [4 messages, one thought] i need a plan for the weekend."

The tag is our own bookkeeping for a merged burst, and the escalate line builds
its title from the turn text, so the tag reached the user. The same line also
cut mid-word on the case 2 exchange ("explain the history of river").
"""
from solus.agent import _clean_title, _title_from

MERGED = ("[4 messages, one thought]\ni need a plan for\nthe weekend in pune\n"
          "with two friends\nand a budget of 5000")


def test_the_merged_tag_never_reaches_a_title():
    t = _title_from(MERGED)
    assert "messages" not in t.lower(), t
    assert "[" not in t and "]" not in t, t
    assert t.lower().startswith("i need a plan"), t


def test_the_cleaned_title_drops_it_too():
    t = _clean_title(_title_from(MERGED))
    assert "messages" not in t.lower(), t
    assert "one thought" not in t.lower(), t


def test_handle_each_tag_is_dropped_as_well():
    t = _title_from("[2 messages, handle each]\nexplain the rivers of europe")
    assert "messages" not in t.lower(), t
    assert t.lower().startswith("explain"), t


def test_a_plain_message_is_untouched():
    assert _title_from("find flights to delhi") == "find flights to delhi"
