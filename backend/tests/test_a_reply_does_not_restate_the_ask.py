"""The reply leads with the answer, not with his question handed back.

He knows what he asked. A reply that opens by saying it again spends the
first line of a terse message on nothing, and it reads like a form letter.
The opening sentence goes when it only restates the ask - and stays when it
is the answer, when it carries a figure, or when it is a quote he needs.

Both directions are in the corpus on purpose: a guard that dropped every
opening would pass the first half and ruin every reply.
"""

import pytest

from solus.style import clean_reply

# (what he asked, what the model wrote, what he should read)
RESTATED = [
    ("cheapest flight to delhi thursday morning",
     "You asked me to find the cheapest flight to Delhi on Thursday morning. "
     "The cheapest is the 6am IndiGo at 4,120.",
     "The cheapest is the 6am IndiGo at 4,120."),
    ("summarise the meeting notes",
     "You wanted a summary of the meeting notes. Three decisions: the "
     "release moves to Friday, the budget is unchanged, and Ravi owns the "
     "rollback.",
     "Three decisions: the release moves to Friday, the budget is unchanged, "
     "and Ravi owns the rollback."),
    ("remind me about the invoice",
     "The ask was to remind you about the invoice. Done - Friday at 9.",
     "Done - Friday at 9."),
    ("what time is the standup",
     "You asked what time the standup is. Standup is at 9:30.",
     "Standup is at 9:30."),
    ("how many open tasks are there",
     "Your question was how many open tasks there are. Twelve.",
     "Twelve."),
    ("book a table for four on saturday",
     "You asked for a table for four on Saturday. Booked at 8pm under your "
     "name.",
     "Booked at 8pm under your name."),
]

UNTOUCHED = [
    # leads with the answer already
    ("cheapest flight to delhi thursday morning",
     "The cheapest is the 6am IndiGo at 4,120.",
     "The cheapest is the 6am IndiGo at 4,120."),
    # echoes his words and is the answer: the figure is the point
    ("cheapest flight to delhi thursday morning",
     "Delhi Thursday: 4,120 on the 6am, the only non-stop.",
     "Delhi Thursday: 4,120 on the 6am, the only non-stop."),
    # one line, nothing after the opening: dropping it would leave nothing
    ("is the vps up",
     "You asked whether the vps is up.",
     "You asked whether the vps is up."),
    # a quote he asked for
    ("what did the landlord say about the deposit",
     'He said: "the deposit comes back within ten days".',
     'He said: "the deposit comes back within ten days".'),
    # an answer that happens to share his nouns
    ("summarise the meeting notes",
     "Meeting notes summary: three decisions, one owner each.",
     "Meeting notes summary: three decisions, one owner each."),
    # the subject appears only in the first sentence: dropping it would
    # leave "It is, and it answered in 40ms" with nothing to be about
    ("is the vps up",
     "You're asking whether the vps is up. It is, and it answered in 40ms.",
     "You're asking whether the vps is up. It is, and it answered in 40ms."),
    ("what did the landlord say about the deposit",
     "Your question was what the landlord said about the deposit. He wants "
     "it back by the fifth.",
     "Your question was what the landlord said about the deposit. He wants "
     "it back by the fifth."),
    # a correction that opens by naming what it corrects
    ("what is the deposit",
     "The deposit figure I gave you was wrong. It comes back in ten days.",
     "The deposit figure I gave you was wrong. It comes back in ten days."),
    # a name he did not write: the sentence is saying something
    ("who owns the rollback",
     "You asked who owns the rollback, and Ravi does from Friday.",
     "You asked who owns the rollback, and Ravi does from Friday."),
    # a date he did not write
    ("when is the release",
     "You wanted the release date. It moves to the 21st.",
     "You wanted the release date. It moves to the 21st."),
    # no ask to compare against
    ("", "You asked me to check the logs. Nothing in them since Tuesday.",
     "You asked me to check the logs. Nothing in them since Tuesday."),
]


@pytest.mark.parametrize("ask,written,expected", RESTATED)
def test_an_opening_that_restates_the_ask_is_dropped(ask, written, expected):
    assert clean_reply(written, ask) == expected


@pytest.mark.parametrize("ask,written,expected", UNTOUCHED)
def test_an_opening_that_is_the_answer_is_kept(ask, written, expected):
    assert clean_reply(written, ask) == expected
