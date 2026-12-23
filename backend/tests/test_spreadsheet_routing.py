"""A spreadsheet ask is answered with a workbook, not with a PDF (row 67).

main 12-17: "spreadsheet" is one of _wants_pdf's document words, so a request
for a spreadsheet was answered with a PDF of a table. That is the worst shape a
wrong routing can take - the answer is a file, it opens, and it is the wrong
file - so these cases assert the old path is OFF as well as the new one being
on. A test that only proved the new tool works would not notice the PDF still
winning.

The writer itself is held by tests/test_xlsx_write.py, which reads the file back
through docread, a reader that predates the writer.
"""
from stick import agent, tools


def test_a_spreadsheet_ask_is_not_a_pdf_ask():
    """The phrasing matters, and this is the one that was broken: a spreadsheet
    ask that also carries a document word. _wants_pdf's last line is
    _DOC_WORDS, which holds report, document and checklist but not spreadsheet,
    so "a spreadsheet of expenses" alone was already False - it is
    "a spreadsheet REPORT of expenses" that made the PDF win."""
    for ask in ("make me a spreadsheet report of this month's expenses",
                "build me a report as a spreadsheet",
                "an expense spreadsheet report"):
        assert agent._wants_spreadsheet(ask, "") is True, ask
        assert agent._wants_pdf(ask, "") is False, ask
    # and a spreadsheet is a file deliverable: a "done" with no file is a
    # failure, which "make me a spreadsheet ..." was not read as before
    assert agent._wants_file(
        "make me a spreadsheet of this month's expenses", "") is True


def test_the_word_alone_is_enough_and_xlsx_counts_too():
    assert agent._wants_spreadsheet("an xlsx of the rows please", "")
    assert agent._wants_pdf("an xlsx of the rows please", "") is False


def test_a_pdf_ask_is_still_a_pdf_ask():
    assert agent._wants_pdf("make me a pdf brief", "") is True
    assert agent._wants_spreadsheet("make me a pdf brief", "") is False


def test_a_denied_spreadsheet_is_not_an_ask():
    """'give me the numbers, not a spreadsheet' is a text answer."""
    assert agent._wants_spreadsheet("give me the numbers, not a spreadsheet",
                                    "") is False


def test_a_pdf_named_alongside_a_spreadsheet_keeps_the_pdf():
    assert agent._wants_pdf("put it in a spreadsheet and send a pdf", "") is True
    assert agent._wants_spreadsheet("put it in a spreadsheet and send a pdf",
                                    "") is False


def test_the_tool_is_registered_and_is_not_offered_to_a_read_only_ask():
    assert "spreadsheet" in tools._IMPLS
    assert "spreadsheet" in tools.READ_ONLY_OFF


def test_an_object_pronoun_does_not_defeat_a_file_ask():
    """The same regex serves both formats, so both are pinned here (main
    12-17). The format word had to follow the verb directly, so the "me" in
    "make me a pdf" and in "make me a spreadsheet" defeated the match and a
    done with no file was accepted for either."""
    for ask in ("make me a pdf", "make me a spreadsheet",
                "make us a docx", "build him a csv", "make me an xlsx"):
        assert agent._FILE_ASK.search(ask), ask
        assert agent._wants_file(ask, "") is True, ask
    # the words that were already covered still are
    for ask in ("save it as a pdf", "send it to a text file",
                "create a spreadsheet"):
        assert agent._wants_file(ask, "") is True, ask
    # and nothing that is not a file ask became one
    for ask in ("make me a sandwich", "what is the capital of france",
                "make a plan for the weekend", "remind me in 20 minutes"):
        assert agent._wants_file(ask, "") is False, ask
