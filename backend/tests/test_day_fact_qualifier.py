"""What the composer refuses to say, and what it stores instead (12-19).

Three defects in one shape: the composer would rather store a partial fact
than no fact. "the dinner is on saturday unless priya's flight is delayed"
became a bare Saturday row - confident and half wrong - and a first-person
negation ("I'm not going to the wedding") was dropped entirely.

The rule they now share: where the composer cannot reproduce the sentence
without losing a qualifier, it stores HIS WORDS whole instead. Never a
truncation, because a verbatim fact with its tail cut off is the same
half-truth with the qualifier cut off.
"""
import asyncio
import datetime
import re

from evals.behaviour import Door
from solus import usage


def _live(d):
    return [r["text"] for r in d.rows(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


def _today():
    return (datetime.datetime.now(usage.TZ).date() if usage.TZ
            else datetime.date.today())


def test_a_condition_beside_the_day_keeps_his_words():
    """THE CASE THAT STARTED IT (12-19). The composed line has room for the
    day and no room for "unless priya's flight is delayed", so composing is
    the wrong answer however tidy the row reads."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            said = "the dinner is on saturday unless priya's flight is delayed"
            await d.say(said)
            rows = _live(d)
            assert rows == [said], rows
            assert not re.search(r"\d{1,2} \w{3} \d{4}", " ".join(rows)), (
                "a bare composed day was stored over his condition: "
                + repr(rows))

    asyncio.run(go())


def test_a_correction_is_not_mistaken_for_a_qualifier():
    """THE SENTENCE THAT CAUGHT THE OVER-BROAD TRIGGER (12-19).

    A qualifier test that reads every "not" as a condition stops corrections
    working: "actually the shoot is on saturday, not friday" is the swap
    path's sentence, and a fallback that swallows it leaves the Friday row
    live. This is the difference between a fallback and a fallback that eats
    corrections.
    """
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday")
            # the sentence that actually caught it: the "not" is in the middle
            # and the day it names is a Sunday, so a trailing-negation rule
            # alone does not save it
            await d.say("i meant sunday not friday for the shoot")
            rows = _live(d)
            assert len(rows) == 1, rows
            assert "Sunday" in rows[0], rows
            m = re.search(r"(\d{1,2}) (\w{3}) (\d{4})", rows[0])
            assert m, rows[0]
            day = datetime.datetime.strptime(" ".join(m.groups()),
                                             "%d %b %Y").date()
            assert day.weekday() == 6, rows[0]

    asyncio.run(go())


def test_a_first_person_negation_is_stored_as_he_said_it():
    """A negated fact is a fact (12-19): it was dropped entirely, and a
    composer that stores its positive would be worse. His words, pronoun and
    all - the row is the record, and any awkwardness in a prompt is the
    recall line's problem, not the stored fact's."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("I'm not going to the wedding")
            rows = _live(d)
            assert rows == ["I'm not going to the wedding"], rows

    asyncio.run(go())


def test_a_sentence_too_long_to_store_whole_is_refused_not_trimmed():
    """The cap refuses; it never trims (12-19). A truncated verbatim fact is
    a half-truth with its qualifier cut off, which is the whole reason the
    fallback exists."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            long = ("the dinner is on saturday unless " + " and ".join(
                f"thing {i} happens" for i in range(40)))
            assert len(long.split()) > 80
            await d.say(long)
            assert _live(d) == [], _live(d)

    asyncio.run(go())


def test_the_extraction_path_stores_his_sentence_not_its_paraphrase(tmp_path):
    """The extractor decides what is worth keeping; the fallback decides what
    the row says (12-19).

    The extractor answers "fact: the dinner is on saturday" for a sentence
    that also carried a condition. Storing the extractor's line would lose
    the condition, so the row is HIS sentence - the extraction keeps its job
    (this is worth remembering) and the fallback does its own (say it
    whole).
    """
    import asyncio as _a
    from test_core import make_app, run as _run
    app, srv = make_app(str(tmp_path), {"front": [{"content": "ok"}]})
    app.cfg.auto_memory = True

    async def extract(text, one_thought=False):
        return {"content": "fact: the dinner is on saturday"}

    app._auto_remember_call = extract
    said = "the dinner is on saturday unless priya's flight is delayed"

    async def go():
        await app._auto_remember(said, 1)

    _run(go())
    rows = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    srv.stop()
    assert rows == [said], rows
