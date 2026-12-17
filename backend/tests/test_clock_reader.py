"""One reader for the clock: the span reader asks the resolver what it says.

THE ROW THIS COMES FROM (main 12-17): three guards answered "did he say a
time" with their own digits-with-am/pm pattern instead of asking the
resolver, and each was right in the one notation its author had in mind -
"9pm" - and wrong in every other one he actually writes: "18:00", "at nine",
"9 PM". The resolver is the answer to "what does this phrase mean". The span
reader (_clock_spans) is the one thing left that has to find WHERE a clock
sits rather than what it means, because two callers replace it: the
correction lane swaps the time inside a stored fact, and the flight-row title
strips the hour no row can answer.

This file is the equivalence check. On a corpus of real sentences the span
reader must agree with the resolver, and every sentence where it does not is
named in EXCEPTIONS with the reason and the answer it gives instead. An
exception list rots, so the test also fails when a listed sentence starts
agreeing: the reason has to come out with the entry.
"""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from solus import agent as ag

HERE = os.path.dirname(os.path.abspath(__file__))
CORPUS = os.path.join(HERE, "fixtures", "clock_sentences.txt")
TZ = "Asia/Kolkata"
# A fixed clock early in his day, so a bare hour still has its pm ahead of it:
# the resolver reads "at 9" as the next 21:00, and that answer must not change
# with the hour this suite happens to run at.
NOW = datetime(2026, 12, 17, 9, 0, tzinfo=ZoneInfo(TZ)).timestamp()


def _corpus():
    out = []
    with open(CORPUS, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(line)
    return out


# WHERE THE TWO READERS DIFFER ON PURPOSE, and the answer the reader gives.
# Three classes, all of them the safe side of the difference: a clock this
# misses leaves the text as it was, and a number this claimed as a clock would
# rewrite text that never carried one.
EXCEPTIONS = {
    "remind me tomorrow at 9 to stretch": (
        set(),
        "a bare hour is a clock to the resolver only in context (it reads the "
        "next pm); a bare number in a stored sentence or a page title is as "
        "often a count"),
    "call me at 10": (
        set(),
        "the same bare hour, with nothing around it to say it is a clock"),
    "table for 4 at 8": (
        set(),
        "the same bare hour, and the 4 beside it is exactly why the reader "
        "does not guess"),
    "meeting 9-10pm tomorrow": (
        {"22:00"},
        "a range: the reader takes its am/pm end, the resolver cannot read a "
        "range at all"),
    "pickup at 7.30pm": (
        set(),
        "a dotted clock: a dot in a stored sentence is as often a decimal"),
    "pickup at 7 o'clock": (
        set(),
        "o'clock with no colon: the resolver reaches it through the bare "
        "hour, which the reader does not claim"),
}


def _span_values(text):
    return {"%02d:%02d" % (hh, mm) for _s, _e, (hh, mm) in ag._clock_spans(text)}


@pytest.mark.parametrize("sentence", _corpus())
def test_the_span_reader_answers_the_resolvers_question_the_same_way(sentence):
    resolver = ag._clock_candidates(sentence, TZ, NOW)
    spans = _span_values(sentence)
    if sentence in EXCEPTIONS:
        want, why = EXCEPTIONS[sentence]
        assert spans == want, (
            f"{sentence!r}: the exception says the reader answers {sorted(want)}"
            f" ({why}), and it answered {sorted(spans)}")
        assert spans != resolver, (
            f"{sentence!r} is listed as an exception and now agrees with the "
            f"resolver: take the entry out rather than leaving a reason "
            f"nobody needs")
        return
    assert spans == resolver, (
        f"{sentence!r}: the resolver reads {sorted(resolver)}, the span reader "
        f"reads {sorted(spans)} - either the reader is wrong or the "
        f"difference needs a reason in EXCEPTIONS")


def test_every_listed_exception_is_a_sentence_in_the_corpus():
    """An exception for a sentence nobody runs is a note to nobody."""
    assert set(EXCEPTIONS) <= set(_corpus())


def test_the_span_reader_says_where_the_clock_sits():
    """The question the resolver cannot answer, and the whole reason this
    reader exists: the correction lane has to REPLACE the clock, so it needs
    the span. "9:30 am" is the case a word-token search could never find - it
    splits into 9, 30, am, and no token is a clock - so a stored 9:30 am could
    not be corrected at all (live defect on base, main 12-17)."""
    text = "the visa slot is 9:30 am"
    spans = ag._clock_spans(text)
    assert spans == [(17, 24, (9, 30))], spans
    start, end, _hm = spans[0]
    assert text[:start] + "10:45 am" + text[end:] == \
        "the visa slot is 10:45 am"


def test_a_clock_in_capitals_is_the_clock_it_says():
    """"9 PM" came back 09:00. _clock_to_hm searched the text as it was
    handed in, so a meridiem in capitals was not a meridiem at all.
    _parse_when lowercases before it gets there, which is why the setter was
    right and every other caller of the same reader was nine hours out."""
    assert ag._clock_to_hm("9 PM") == (21, 0)
    assert ag._clock_to_hm("9 pm") == (21, 0)
    assert ag._clock_candidates("Flights - 9 PM Departure", TZ, NOW) == \
        {"21:00"}
    assert ag._clock_spans("Flights - 9 PM Departure") == [(10, 14, (21, 0))]


def test_a_clock_with_punctuation_after_it_is_still_a_clock():
    """Words are split on spaces, so the window handed to the resolver was
    "07:25," and the parse refused it: a sentence carrying a 24-hour clock
    came back as carrying no clock at all."""
    assert ag._clock_candidates("6E 2375 at 07:25, fare 4,899", TZ, NOW) == \
        {"07:25"}
    assert _span_values("6E 2375 at 07:25, fare 4,899") == {"07:25"}
