"""A progress line is one readable phrase, never his messages echoed back.

Live 12-15, burst of four merged into one turn: the ack he saw at 49s was

  "I need a plan for
   the weekend in pune
   with two friends
   and, researching"

The line carries his own words on purpose (main 12-12: show his ask rather
than a fragment of our synthesized title), but the merged text arrived with
newlines and a trailing joining word, so the result was a four-line echo with
", researching" glued onto a dangling "and".
"""
from solus.agent import _milestone_phrase

MERGED = ("i need a plan for\nthe weekend in pune\nwith two friends\n"
          "and a budget of 5000")


def test_a_merged_ask_becomes_one_line():
    out = _milestone_phrase(MERGED)
    assert "\n" not in out
    assert out == " ".join(out.split())
    assert out


def test_the_line_never_ends_on_a_joining_word():
    out = _milestone_phrase(MERGED)
    assert not out.lower().endswith("and"), out
    assert not out.lower().endswith("with"), out
    assert not out.lower().endswith("for"), out


def test_a_short_ask_is_shown_as_he_wrote_it():
    assert _milestone_phrase("find flights to delhi") == "find flights to delhi"
