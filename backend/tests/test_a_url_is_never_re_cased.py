"""A link that opens a reply keeps its own case.

Two passes upper-case the first letter of a sentence: the opener strip in
`style.clean_reply` and the scaffold strip in `agent._drop_scaffold_ref`.
Both used to upper-case whatever came first, so a reply that began with a
one-time link went out as "Http://..." - measured on a real Telegram turn
(issue #63). Most clients cope and some do not, and the link he cannot open
is the one he needed.

Both directions are here on purpose: a guard that stopped capitalising
altogether would pass the link cases and leave every reply lower-case.
"""

from stick.agent import _answer_reply, _drop_scaffold_ref, _report_reply
from stick.style import case_lead, clean_reply


LINKS = [
    "http://127.0.0.1:8080/s/abc123",
    "https://example.com/s/9",
    "ftp://files.example/x",
    "www.example.com/notes",
]


# (what the model wrote, what he should read)
OPENER_STRIPPED = [
    ("Absolutely! https://example.com/s/9", "https://example.com/s/9"),
    ("Great question! http://127.0.0.1:8080/s/abc123",
     "http://127.0.0.1:8080/s/abc123"),
    ("Sure! www.example.com/notes", "www.example.com/notes"),
]


SCAFFOLD_STRIPPED = [
    ("Based on the task brief, http://127.0.0.1:8080/s/abc123",
     "http://127.0.0.1:8080/s/abc123"),
    ("Based on the task brief, https://example.com/s/9",
     "https://example.com/s/9"),
]


def test_an_opener_stripped_reply_that_opens_with_a_link_keeps_its_scheme():
    for wrote, want in OPENER_STRIPPED:
        assert clean_reply(wrote) == want


def test_a_scaffold_stripped_reply_that_opens_with_a_link_keeps_its_scheme():
    for wrote, want in SCAFFOLD_STRIPPED:
        assert _drop_scaffold_ref(wrote) == want


def test_case_lead_leaves_every_scheme_alone():
    for link in LINKS:
        assert case_lead(link) == link


def test_an_ordinary_sentence_is_still_capitalised():
    # the guard must not become "never capitalise": both passes still raise
    # the first letter of a sentence that does not open with a link
    assert case_lead("here is the plan") == "Here is the plan"
    assert clean_reply("Absolutely! here is the plan") == "Here is the plan"
    assert _drop_scaffold_ref(
        "Based on the task brief, here is the plan") == "Here is the plan"


# the two passes that build the reply he actually reads, reached from
# _deliver_inner: a worker's report and a worker's answer (main 12-19)
def test_a_report_that_opens_with_a_link_keeps_its_scheme():
    for link in LINKS[:2]:
        said = f"{link} is up and serving"
        assert _report_reply(said) == said


def test_an_answer_that_is_only_a_link_keeps_its_scheme():
    for link in LINKS[:2]:
        assert _answer_reply(link) == link


def test_a_report_and_an_answer_still_capitalise_an_ordinary_sentence():
    assert _report_reply("here is the plan for the week") \
        == "Here is the plan for the week"
    assert _answer_reply("here is the plan for the week") \
        == "Here is the plan for the week"
