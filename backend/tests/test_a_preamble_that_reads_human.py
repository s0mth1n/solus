"""The line that marks a late answer reads as English, sentence by sentence.

"This answers your earlier message about the build the deserts table - here it
is." is a verb phrase wearing an article: the article rule was written for
briefs that name a thing, and a brief that gives an instruction went through it
unchanged. The first fix over-corrected the other way - four words on the verb
list are also ordinary nouns, so "list of flights to delhi" became "asking me to
list of flights to delhi", and a brief carrying its own "me" doubled it:
"asking me to get me the price of the pixel".

So these are read out loud rather than argued about: each case asserts the whole
sentence, exactly.
"""
from stick.agent import Stick

REPLY = "Here it is."

CASES = [
    # his instruction, joined as a request
    ("build the deserts table",
     "This answers your earlier message asking me to build the deserts "
     "table - here it is."),
    # a brief that carries its own "me" never doubles it
    ("get me the price of the pixel",
     "This answers your earlier message asking me to get the price of the "
     "pixel - here it is."),
    # a verb word that is also a noun, with a determiner: still a request
    ("book a table for friday",
     "This answers your earlier message asking me to book a table for "
     "friday - here it is."),
    # noun phrases that open with a verb word stay noun phrases
    ("list of flights to delhi",
     "This answers your earlier message about the list of flights to "
     "delhi - here it is."),
    ("book recommendations for december",
     "This answers your earlier message about the book recommendations for "
     "december - here it is."),
    ("test results for the build",
     "This answers your earlier message about the test results for the "
     "build - here it is."),
    ("order status for the router",
     "This answers your earlier message about the order status for the "
     "router - here it is."),
    # a thing with its own article, unchanged
    ("the flights as a pdf",
     "This answers your earlier message about the flights as a pdf - here "
     "it is."),
    # a verb followed by "for" is still his instruction
    ("search for hotels in goa",
     "This answers your earlier message asking me to search for hotels in "
     "goa - here it is."),
]


def _marked(brief):
    a = object.__new__(Stick)
    a._last_answered_mid = 0
    a.trace = lambda *args, **kw: None
    a._tt = lambda: ({}, {1: brief})
    a._note_answered(2)                 # turn two answered before turn one
    return a._late_reply_marked(REPLY, 1, task_brief=brief)


def test_every_brief_reads_as_english():
    for brief, expected in CASES:
        out = _marked(brief)
        assert out == expected + "\n\n" + REPLY, (brief, out)
