"""A weekday he names with a modifier is stored, with the date computed.

PARITY C9 says "a weekday is computed, never guessed" and its check sends
"the shoot is next monday" and asserts a stored row that names a real Monday.
On main 70fa5dde that check fails with "nothing was stored": the composer that
writes a dated fact in code (agent._day_fact) reads "<subject> is <weekday>"
and "<subject> is on <weekday>", so the modifier in front of the weekday made
the sentence invisible to it. stick/dates.py resolved the phrase correctly the
whole time - the front prompt carried the date - but nothing composed a fact
for it to pin, so nothing was kept.

Both halves are pinned here, because either one alone produces the same
nothing:

- the SENTENCE is recognised and a row is written (a message in, a stored row
  out), and the reply names the same date the row holds;
- the DATE in that row is the next Monday worked out from the calendar, not
  today and not a weekday read off the phrase's spelling.
"""
import asyncio
import datetime
import re

from evals.behaviour import Door
from stick import usage
from stick.agent import _next_weekday_on


def _today():
    return (datetime.datetime.now(usage.TZ).date() if usage.TZ
            else datetime.date.today())


def _next_monday(today):
    return today + datetime.timedelta(days=(0 - today.weekday()) % 7 or 7)


def _stored_date(d):
    rows = [r["text"] for r in d.rows("SELECT id, text FROM memory")]
    assert rows, "nothing was stored, so no date was resolved"
    m = re.search(r"(\d{1,2}) (\w{3}) (\d{4})", rows[0])
    assert m, f"no computed date in {rows[0]!r}"
    day = datetime.datetime.strptime(" ".join(m.groups()), "%d %b %Y").date()
    return day, rows[0]


def test_a_next_weekday_fact_is_stored_with_the_computed_date():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("the shoot is next monday")
            after = _today()
            day, text = _stored_date(d)
            assert day.weekday() == 0, f"{text!r} names {day.strftime('%A')}"
            assert day in (_next_monday(before), _next_monday(after)), text
            # he is told the date that was kept, not a second reading of it
            said = d.last()
            assert day.strftime("%-d %b %Y") in said, (text, said)

    asyncio.run(go())


def test_a_move_to_a_modifier_weekday_is_stored_with_the_computed_date():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("move the shoot to next monday")
            after = _today()
            day, text = _stored_date(d)
            assert "shoot" in text.lower(), text
            assert day.weekday() == 0, f"{text!r} names {day.strftime('%A')}"
            assert day in (_next_monday(before), _next_monday(after)), text

    asyncio.run(go())


def test_this_weekday_counts_today_and_next_never_does():
    monday = datetime.date(2026, 12, 14)
    assert monday.weekday() == 0
    assert _next_weekday_on("monday", monday, "this") == "14 Dec 2026"
    assert _next_weekday_on("monday", monday, "next") == "21 Dec 2026"
    # a bare weekday keeps the behaviour it had: the next one, never today
    assert _next_weekday_on("monday", monday) == "21 Dec 2026"


def test_a_day_and_an_hour_survive_the_front_door():
    """The whole claim in one message: the day he named, the hour he said,
    the calendar's date, and the same sentence back to him.

    This used to assert the PARITY register's aggregate state instead
    (parity.run(only="C9") coming back PASS). That is a proof artefact keyed
    to a commit: it only reads PASS after a --prove run recorded one, and it
    goes UNPROVEN the moment the tree moves, so the test put a red on main
    that said "no proof recorded" and nothing about the product.
    """
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("the shoot is next monday at 5pm")
            after = _today()
            day, text = _stored_date(d)
            assert day.weekday() == 0, text
            assert day in (_next_monday(before), _next_monday(after)), text
            assert text.endswith("at 5pm"), text
            said = d.last()
            assert day.strftime("%-d %b %Y") in said and "at 5pm" in said, said

    asyncio.run(go())

def test_tomorrow_is_stored_as_the_date_it_names():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("the shoot is tomorrow")
            after = _today()
            day, text = _stored_date(d)
            assert day in (before + datetime.timedelta(days=1),
                           after + datetime.timedelta(days=1)), text
            assert day.strftime("%A").lower() in text.lower(), text

    asyncio.run(go())


def test_next_week_is_stored_as_the_monday_it_names():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("the shoot is next week")
            after = _today()
            day, text = _stored_date(d)
            assert day in (_next_monday(before), _next_monday(after)), text
            assert "monday" in text.lower(), text

    asyncio.run(go())


def test_an_explicit_day_beside_a_weekday_is_the_day_he_wrote():
    """12-19: "the pune flight is on friday 18 dec" stored Friday 25 Dec.

    The phrase readers took the weekday and stopped, so the day-of-month he
    wrote was dropped and the weekday was resolved on its own - a confident
    wrong date in his memory, which is worse than no row at all. The day he
    wrote wins, and the weekday beside it cannot move it.
    """
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the pune flight is on friday 18 dec")
            day, text = _stored_date(d)
            assert (day.day, day.month) == (18, 12), text
            assert day.year == _today().year, text
            assert "25 Dec" not in text, text

    asyncio.run(go())


def test_an_explicit_day_with_no_weekday_is_stored():
    """The other half: "on 18 dec" has no weekday in it at all, and the
    readers knew only weekdays and relative days, so the whole statement
    composed nothing and the day he said was silently dropped."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the pune flight is on 18 dec")
            day, text = _stored_date(d)
            assert (day.day, day.month) == (18, 12), text
            assert day.year == _today().year, text

    asyncio.run(go())


def test_a_weekday_that_disagrees_does_not_move_the_explicit_day():
    """When the two genuinely disagree the day-of-month is stored, not the
    weekday and not a refusal: a stored day he can correct beats a dropped
    fact. 25 Dec 2026 is a Friday, so the row's own label must say Friday
    rather than repeat the Saturday he wrote beside it."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the pune flight is on saturday 25 dec")
            day, text = _stored_date(d)
            assert (day.day, day.month) == (25, 12), text
            assert day.strftime("%A").lower() in text.lower(), text

    asyncio.run(go())


def test_a_duration_he_gave_is_stored_as_the_date_it_lands_on():
    """12-19: "the rent is due in two weeks" stored nothing at all.

    The composer's phrase list knew weekdays, "tomorrow" and "next week", so a
    duration had no path - while stick/dates.py had read "in N weeks" all
    along. The row now carries the date it falls on, and the word he used
    ("due") stays in the sentence rather than being dropped for the day.
    """
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("the rent is due in two weeks")
            after = _today()
            day, text = _stored_date(d)
            want = datetime.timedelta(days=14)
            assert day in (before + want, after + want), text
            assert "due" in text, text

    asyncio.run(go())


def test_a_day_written_with_the_article_is_stored():
    """12-19: "the flight is on the 3rd of january" stored nothing.

    The day phrase had to start at the number, so the "the" in front of it
    meant the statement never matched - the resolver read "3rd of january"
    perfectly well. An explicit day with the article is the same day.
    """
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the flight is on the 3rd of january")
            day, text = _stored_date(d)
            assert (day.day, day.month) == (3, 1), text

    asyncio.run(go())


def test_a_24_hour_clock_beside_the_day_survives():
    """12-19: "the call is at 15:30 on monday" stored nothing.

    Two causes, both fixed: the statement reader wanted the day right after
    the copula, and the clock reader only knew am/pm - so the day was
    invisible and the time was unreadable. The row now carries both, because
    a day without the hour is the half-truth this whole audit is about.
    """
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the call is at 15:30 on monday")
            day, text = _stored_date(d)
            assert day.weekday() == 0, text
            assert "15:30" in text, text

    asyncio.run(go())
