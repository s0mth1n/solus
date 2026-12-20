"""Backlog block 4, "grounding he can see": the two halves that were open.

- **A reply with a live value names its source and when it was read.** The
  Sources footer already named the pages. A URL on its own dates nothing: the
  same page can say one price in the morning and another in the evening, so
  every line now carries the time its text reached the turn, printed in his
  zone rather than the box's - a VPS in UTC dating a page he watched being
  read at 21:14 as 15:44 is a receipt that is confidently wrong.

- **A "nothing found" answer says where it looked and what it could not
  open.** It named its queries and stopped, so a challenge wall on the one
  site he meant read exactly like a world in which the thing does not exist.
  It now names the queries and the pages this run opened and got nothing
  usable from, from the fetch's own record.

Both are built in code from the turn's own record, for the reason the footer
is: a model that forgets leaves a source uncited, and a model that guesses
cites a page nobody opened.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

from solus import sources, tools

# 20 Dec 2026, 15:44 UTC - 21:14 in the owner's zone, which is the hour this
# file pins everywhere: the box and he are not the same clock.
INSTANT = datetime(2026, 12, 20, 15, 44, tzinfo=timezone.utc).timestamp()


def _ctx(zone="Asia/Calcutta", **kw):
    base = dict(cfg=SimpleNamespace(timezone=zone))
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------------------- the footer names the hour too
def test_the_footer_says_when_each_page_was_read():
    ctx = _ctx()
    sources.note(ctx, "https://a.test/prices", at=INSTANT)
    out = sources.apply("It costs 100 rupees a month.", ctx)
    assert "- https://a.test/prices (read 21:14)" in out, out


def test_the_read_time_is_his_clock_and_not_the_box_s():
    """The canfail for the zone: the same instant, two zones, two hours. A
    footer that printed the box's clock would pass the first test above on a
    box that happened to be set to his zone and be wrong on every VPS."""
    his = _ctx("Asia/Calcutta")
    box = _ctx("UTC")
    for ctx in (his, box):
        sources.note(ctx, "https://a.test/one", at=INSTANT)
    assert "(read 21:14)" in sources.apply("Answer.", his)
    assert "(read 15:44)" in sources.apply("Answer.", box)


def test_an_unknown_zone_still_dates_the_page():
    """A config naming a zone the box does not know falls back to the
    machine's, which is what the rest of the app does. The receipt keeps its
    hour rather than losing it to a spelling."""
    ctx = _ctx("Not/AZone")
    sources.note(ctx, "https://a.test/one", at=INSTANT)
    out = sources.apply("Answer.", ctx)
    assert "- https://a.test/one (read " in out, out


def test_every_page_carries_its_own_hour():
    """Two pages read an hour apart are two readings, and the footer says so
    rather than stamping one hour on both."""
    ctx = _ctx()
    sources.note(ctx, "https://a.test/first", at=INSTANT)
    sources.note(ctx, "https://a.test/second", at=INSTANT + 3600)
    out = sources.apply("Answer.", ctx)
    assert "(read 21:14)" in out, out
    assert "(read 22:14)" in out, out


def test_a_source_with_no_recorded_time_carries_no_time():
    """An entry made without an instant is still a source; it is not given an
    hour it does not have."""
    ctx = _ctx()
    sources.ledger(ctx).append(sources.Entry(url="https://a.test/one"))
    out = sources.apply("Answer.", ctx)
    assert "- https://a.test/one" in out, out
    assert "(read" not in out, out


def test_the_footer_is_written_once_with_one_time_per_page():
    ctx = _ctx()
    sources.note(ctx, "https://a.test/one", at=INSTANT)
    once = sources.apply("Answer.", ctx)
    twice = sources.apply(once, ctx)
    assert twice == once, (once, twice)
    assert twice.count("(read ") == 1, twice


# ------------------------------------ the honest no says where it looked
def test_an_honest_no_names_the_queries_it_searched():
    ctx = _ctx(search_tried=["pune metro fare", "pune metro card"])
    out = tools.not_found_text(ctx)
    assert out.startswith(tools.NOT_FOUND), out
    assert "searched the web" in out, out
    assert '"pune metro fare"' in out and '"pune metro card"' in out, out


def test_an_honest_no_names_the_pages_it_could_not_open():
    ctx = _ctx(search_tried=["pune metro fare"])
    tools._mark_unusable(ctx, "https://wall.test/pune", "wall")
    tools._mark_unusable(ctx, "https://empty.test/pune", "empty")
    out = tools.not_found_text(ctx)
    assert "https://wall.test/pune (a challenge or consent wall)" in out, out
    assert "https://empty.test/pune (no readable text)" in out, out


def test_an_honest_no_with_nothing_unopened_says_so_by_omission():
    """No page failed to open, so none is named: the list is the run's record
    and not a shape the sentence fills in."""
    ctx = _ctx(search_tried=["pune metro fare"])
    out = tools.not_found_text(ctx)
    assert "Couldn't open" not in out, out


def test_the_unopened_list_is_capped_and_counts_the_rest():
    ctx = _ctx(search_tried=["pune metro fare"])
    for n in range(3):
        tools._mark_unusable(ctx, f"https://wall{n}.test/pune", "wall")
    out = tools.not_found_text(ctx)
    assert "wall0.test" in out and "wall1.test" in out, out
    assert "wall2.test" not in out, out
    assert "and 1 more" in out, out


def test_a_page_it_read_is_never_listed_as_one_it_could_not_open():
    """The record is written by the fetch itself, so a page that answered is
    not in it. A sentence naming a page it read as unreadable would be the
    same false receipt as citing a page it never opened."""
    ctx = _ctx(search_tried=["pune metro fare"])
    sources.note(ctx, "https://a.test/prices", at=INSTANT)
    out = tools.not_found_text(ctx)
    assert "a.test/prices" not in out, out


# ------------------------------- the research path's reasons, not just codes
def test_a_research_page_says_the_reason_the_research_path_recorded():
    """The research path records a sentence, not a code ("it did not answer
    within 12s..."). It reaches him as that sentence rather than flattened
    into a label that says less: a reader does not care which path the page
    came from, only why it did not open."""
    ctx = _ctx(search_tried=["pune metro fare"])
    tools._mark_unusable(
        ctx, "https://slow.test/pune",
        "it did not answer within 12s. The site may be slow or down.")
    out = tools.not_found_text(ctx)
    assert "https://slow.test/pune (it did not answer within 12s)" in out, out


def test_a_research_wall_keeps_its_reason_and_drops_the_aside():
    ctx = _ctx(search_tried=["pune metro fare"])
    tools._mark_unusable(
        ctx, "https://wall.test/pune",
        "it is a challenge or consent wall (cloudflare), not the page")
    out = tools.not_found_text(ctx)
    assert "(it is a challenge or consent wall)" in out, out


def test_a_reason_too_short_to_be_a_sentence_says_nothing_usable():
    """The fallback, kept honest: a record with no reason at all still gets a
    clause rather than an empty bracket."""
    ctx = _ctx(search_tried=["pune metro fare"])
    tools._mark_unusable(ctx, "https://x.test/pune", "")
    out = tools.not_found_text(ctx)
    assert "https://x.test/pune (nothing usable)" in out, out
