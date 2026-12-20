"""A task title ends on a word, never on a cut word or a dangling "vs".

Issue #191. Two asks, live at 4a00f491, and the titles stored on the task
rows:

- "research the best standing desks under 300 dollars and write it up" ->
  "Best standing desks under 300 dollar" (the plural lost its s);
- "compare the standing desks I was looking at with the cheaper ones on that
  site and write up which is better value" -> "Standing desks I was looking
  at vs" (a comparison with nothing after it).

Neither came from the three functions the live lane checked one at a time.
The titler is their composition: the two fast paths build
_clean_title(_title_from(text)) - the clear-work fast delegate and the
plain-command route - and delegate() then runs _canonical_title over it,
which is where the plural went. So these tests hold the whole path that
writes the column, not one function of it.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402

DESKS = "research the best standing desks under 300 dollars and write it up"
COMPARE = ("compare the standing desks I was looking at with the cheaper "
           "ones on that site and write up which is better value")

# words a title can never end on: a conjunction, a preposition, or the
# comparison word itself with nothing after it
_NEVER_LAST = frozenset(
    "a an the and or but with vs versus as in on at to for of by from into "
    "about that which than then".split())


def _stored_titles(tmp_path, ask, mid):
    """The title column as the product writes it, through a real turn."""
    app, srv = make_app(tmp_path, [{"content": "stub answer"}])
    try:
        asyncio.run(app.handle({"text": ask, "message_id": mid}))
    finally:
        srv.stop()
    return [str(r[0]) for r in app.store.db.execute(
        "SELECT title FROM tasks ORDER BY id")]


def test_a_quantified_plural_is_not_folded_away(tmp_path):
    """"300 dollars" is a quantity, not a plural to singularise: dropping
    the s read as a word cut in half (issue #191)."""
    assert _stored_titles(tmp_path, DESKS, 191) == [
        "Best standing desks under 300 dollars"]


def test_a_comparison_title_names_both_sides(tmp_path):
    """A compare ask says "A vs B"; the sixty-character cut kept the first
    side and the word "vs" (issue #191)."""
    assert _stored_titles(tmp_path, COMPARE, 192) == [
        "Standing desks I was looking at vs the cheaper ones"]


def test_the_whole_title_path_ends_on_a_word():
    """The composition the two fast paths and delegate() run, without a
    turn: the title ends on a word, and never on the comparison word."""
    from solus.agent import _canonical_title, _clean_title, _title_from
    cases = (
        (DESKS, "Best standing desks under 300 dollars"),
        (COMPARE, "Standing desks I was looking at vs the cheaper ones"),
        # a comparison whose second side is only an instruction still ends
        # on the first side, not on "vs"
        ("compare the two and tell me which is better", "Two"),
        ("compare the camera on the pixel 10 pro with the one on the "
         "iphone 17 pro",
         "Camera on the pixel 10 pro vs the one on the iphone 17 pro"),
    )
    for ask, want in cases:
        got = _canonical_title(_clean_title(_title_from(ask)))
        assert got == want, (ask, got)
        assert got.split()[-1].lower() not in _NEVER_LAST, (ask, got)
