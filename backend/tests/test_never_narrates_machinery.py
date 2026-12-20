"""A reply never narrates our own machinery (backlog, section 2, #294).

VISION.md: "It understands plain messages", "It is honest about what it
checked", and the owner's own register - a message about the work is not a
message about his request. The vocabulary is the tell: a reply that says "the
worker is running", "my tool call failed" or "Step 1: search the fares" is
telling him about our plumbing.

Two things are tested, and the second is the one that matters:

* the detector, over a corpus that includes ordinary sentences using the same
  words - "the workers at the site are on strike", "the app is open" - so a
  guard that catches everything fails here;
* the wiring, through `telegram.outgoing_text`, which is the last thing every
  message passes before it leaves. A detector nobody calls is the defect this
  repo keeps finding.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import style, telegram  # noqa: E402

#: Sentences that name our machinery at work. Each must be caught.
CAUGHT = [
    "I'll spin up a worker to do that.",
    "My tool call failed, trying again.",
    "The worker is running now.",
    "The agent has finished the search.",
    "I delegated it to a sub-agent.",
    "The MCP server is retrying.",
    "Step 1: search the fares.",
    "Step two: compare the prices.",
    "My context window is full, so I compacted it.",
]

#: Ordinary sentences that use the same words about the world. Each must be
#: left alone: over-dropping is the worse failure, because the answer he asked
#: for is the thing that disappears.
KEPT = [
    "The workers at the site are on strike.",
    "I'll check the fares tonight.",
    "The app is open on your phone.",
    "Working on it.",
    "1. The cheap fare\n2. The direct one",
    "The agent at the counter said the desk closes at six.",
    "Your prompt reply would help.",
    "Booked: 4,200 for the 6:10.",
]


def test_every_narrating_sentence_is_caught():
    for text in CAUGHT:
        assert style.narrates_machinery(text), f"missed: {text!r}"


def test_no_ordinary_sentence_is_caught():
    for text in KEPT:
        got = style.narrates_machinery(text)
        assert got == "", f"caught {got!r} in {text!r}"


def test_the_detector_says_which_fragment_it_caught():
    """Not a bool: a caller has to be able to say what it caught, and a test
    has to be able to tell which half fired."""
    got = style.narrates_machinery("Booked: 4,200. The worker is running now.")
    assert got == "The worker is running now.", got


def test_outgoing_text_drops_the_narration_and_keeps_the_answer():
    """The wiring, on the real path: the sentence about our work goes, the
    sentence he asked for stays."""
    out = telegram.outgoing_text(
        "I'll spin up a worker to do that. The fares are 4,200.")
    assert "worker" not in out.lower(), out
    assert "4,200" in out, out


def test_outgoing_text_drops_a_step_list_and_keeps_what_follows():
    out = telegram.outgoing_text("Step 1: search the fares.\n"
                                 "The cheap one is 4,200.")
    assert "step 1" not in out.lower(), out
    assert "4,200" in out, out


def test_outgoing_text_leaves_an_ordinary_sentence_alone():
    line = "The workers at the site are on strike. Your train is at 6."
    assert telegram.outgoing_text(line) == line


def test_an_everyday_agent_and_an_instruction_survive():
    """Review, 12-19: "agent" is an everyday noun and a single labelled step is
    how he is told what to do. Neither is narration about our machinery."""
    keep = [
        "I'll ask the letting agent about the deposit.",
        "The travel agent sent the itinerary.",
        "Step 1: turn the boiler off.",
        "Step 1: search your inbox for the receipt.",
    ]
    for text in keep:
        assert style.narrates_machinery(text) == "", text
    caught = [
        "Step 1: search the fares.",
        "Step 1: fetch the listing. Step 2: compare the prices.",
        "I'll spin up a worker to do that.",
    ]
    for text in caught:
        assert style.narrates_machinery(text), text
