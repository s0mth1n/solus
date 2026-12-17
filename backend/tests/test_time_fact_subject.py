"""A subject that carries its own verb keeps his clause.

Measured on 70fa5dde, on main:
- "sam arrives at 6pm" stored "the sam arrives are at 6pm"
- "the plumber is coming at 4pm" stored "the plumber is coming is at 4pm"
- "sam arrives on friday" stored "the sam arrives on Friday 18 Dec 2026"
- "the shoot is on friday and sam arrives at 6pm" stored the shoot's row
  correctly and "the sam arrives are at 6pm" beside it

Every one of those is the product writing a fact nobody said, in a shape that
reads like a stored fact: an article invented in front of a name, a second
copula after a verb, and in the two-clause case a whole invented subject. A
missing detail is one thing; a row that names the wrong thing is worse.

The rule both composers now share: if his subject already carries a finite
verb, his clause is kept and only the day or the time is appended, and no
article of ours is put in front of it.
"""
import asyncio
import re

from evals.behaviour import Door


def _rows(d):
    return [r["text"] for r in d.rows("SELECT id, text FROM memory")]


def _say(text, script=None):
    """One message through the front door; the rows it stored."""
    out = {}

    async def go():
        async with Door(script or {"front": [{"content": "Got it."}],
                                   "worker": []}) as d:
            await d.say(text)
            out["rows"] = _rows(d)
            out["said"] = d.last()

    asyncio.run(go())
    return out


def test_a_verb_subject_is_not_given_a_second_copula():
    got = _say("the plumber is coming at 4pm")
    assert got["rows"] == ["the plumber is coming at 4pm"], got["rows"]
    assert "is coming is" not in got["said"], got["said"]


def test_a_name_gets_no_article_of_ours():
    got = _say("sam arrives at 6pm")
    assert got["rows"] == ["sam arrives at 6pm"], got["rows"]
    assert "the sam" not in got["said"], got["said"]


def test_a_verb_subject_on_a_day_keeps_his_clause():
    got = _say("sam arrives on friday")
    assert len(got["rows"]) == 1, got["rows"]
    assert re.fullmatch(r"sam arrives on \w+day \d{1,2} \w{3} \d{4}",
                        got["rows"][0]), got["rows"][0]


def test_a_plain_subject_still_gets_its_copula():
    got = _say("the flight from pune is at 6pm")
    assert got["rows"] == ["the flight from pune is at 6pm"], got["rows"]


def test_the_second_clause_composes_its_own_row():
    got = _say("the shoot is on friday and sam arrives at 6pm")
    rows = got["rows"]
    assert len(rows) == 2, rows
    assert re.fullmatch(r"the shoot is on \w+day \d{1,2} \w{3} \d{4}", rows[0]), rows[0]
    assert rows[1] == "sam arrives at 6pm", rows[1]
    # he is told both, in the words the rows hold
    assert "sam arrives at 6pm" in got["said"], got["said"]
