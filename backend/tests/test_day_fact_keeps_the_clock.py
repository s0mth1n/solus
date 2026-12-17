"""A day and a clock in one sentence are stored as both.

Measured on 70fa5dde: "the shoot is on friday at 5pm" stored "the shoot is on
Friday 18 Dec 2026" and dropped the hour. Weeks later he asks when the shoot
is, gets the day, and nothing in the answer says the time went missing - a
half-fact he cannot act on, which is worse than a refusal, because a refusal
he can act on.

The boundary this path sits on is the reminder line: an instruction to remind
him is a schedule, never a fact about the world. Both directions are pinned
here, because keeping the clock by pulling "remind me at 5pm on friday" into
the fact path would be worse than the bug being fixed.

A clock with no day is already its own fact (gap D1, "the flight from pune is
at 6pm"), so that case is asserted as it stands rather than left to whichever
branch fires first.
"""
import asyncio
import datetime
import re

from evals.behaviour import Door
from solus import usage


def _today():
    return (datetime.datetime.now(usage.TZ).date() if usage.TZ
            else datetime.date.today())


def _rows(d):
    return [r["text"] for r in d.rows("SELECT id, text FROM memory")]


def _next_friday(today):
    return today + datetime.timedelta(days=(4 - today.weekday()) % 7 or 7)


def test_a_day_and_a_clock_are_both_stored():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            before = _today()
            await d.say("the shoot is on friday at 5pm")
            after = _today()
            rows = _rows(d)
            assert len(rows) == 1, rows
            text = rows[0]
            assert "at 5pm" in text, text
            m = re.search(r"(\d{1,2}) (\w{3}) (\d{4})", text)
            assert m, f"no computed date in {text!r}"
            day = datetime.datetime.strptime(" ".join(m.groups()),
                                             "%d %b %Y").date()
            assert day in (_next_friday(before), _next_friday(after)), text
            # he is told the whole fact, not the half that was kept
            assert "at 5pm" in d.last(), (text, d.last())

    asyncio.run(go())


def test_a_clock_before_the_day_is_the_same_fact():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is at 5pm on friday")
            rows = _rows(d)
            assert len(rows) == 1, rows
            text = rows[0]
            # the clock is not part of the subject: "the shoot at 5pm is on
            # Friday" is a different thing that no later correction of "the
            # shoot" could ever match
            assert "shoot at 5pm is on" not in text, text
            assert re.search(r"\bis on \w+day \d{1,2} \w{3} \d{4} at 5pm$",
                             text), text

    asyncio.run(go())


def test_a_day_with_no_clock_stores_no_clock():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday")
            rows = _rows(d)
            assert len(rows) == 1, rows
            assert " at " not in rows[0], rows[0]

    asyncio.run(go())


def test_a_clock_with_no_day_is_its_own_fact():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is at 5pm")
            assert _rows(d) == ["the shoot is at 5pm"], _rows(d)
            assert "5pm" in d.last(), d.last()

    asyncio.run(go())


def test_a_reminder_is_a_schedule_not_a_fact():
    async def go():
        script = {"front": [{"tool_calls": [("set_reminder", {
                      "when": "friday 5pm", "text": "friday"})]},
                    {"content": "Reminder set for Friday at 5pm."}],
                  "worker": []}
        async with Door(script) as d:
            await d.say("remind me at 5pm on friday")
            assert _rows(d) == [], _rows(d)
            made = (len(d.rows("SELECT id FROM schedules"))
                    + len(d.rows("SELECT id FROM reminders")))
            assert made >= 1, "the reminder was never set"

    asyncio.run(go())

def test_a_reminder_that_names_a_day_is_not_a_fact():
    """The sentence a fact path can actually compose, with "remind" in front
    of it, so the boundary is tested where it could be crossed.

    It is a behaviour pin, not a mutation pin, and that is measured rather
    than assumed: "remind" is refused twice on this path - the instruction
    guard (_DAY_INSTRUCTION) and the subject guard (a subject carrying
    "remind" is not a day fact) - so removing either one alone still stores
    nothing, and the registry does not claim a mutation it cannot show.
    "remind me at 5pm on friday" cannot even reach the composer (no copula),
    which is why the longer sentence is the one that carries this test."""
    async def go():
        script = {"front": [{"tool_calls": [("set_reminder", {
                      "when": "friday 5pm", "text": "shoot"})]},
                    {"content": "Reminder set for Friday at 5pm."}],
                  "worker": []}
        async with Door(script) as d:
            await d.say("remind me the shoot is on friday at 5pm")
            assert _rows(d) == [], _rows(d)
            made = (len(d.rows("SELECT id FROM schedules"))
                    + len(d.rows("SELECT id FROM reminders")))
            assert made >= 1, "the reminder was never set"

    asyncio.run(go())

def test_a_clock_in_a_second_clause_is_not_the_days_clock():
    """A stolen hour is worse than a dropped one: it looks complete."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday, sam arrives at 6pm")
            rows = _rows(d)
            assert len(rows) == 1, rows
            assert "6pm" not in rows[0], rows[0]
            assert re.search(r"is on \w+day \d{1,2} \w{3} \d{4}$",
                             rows[0]), rows[0]

    asyncio.run(go())


def test_a_comma_before_a_preposition_keeps_the_hour():
    """"the shoot is on friday, at 5pm" is one clause and keeps its hour;
    the boundary is the clause, not the punctuation."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday, at 5pm")
            rows = _rows(d)
            assert len(rows) == 1, rows
            assert rows[0].endswith("at 5pm"), rows[0]

    asyncio.run(go())
