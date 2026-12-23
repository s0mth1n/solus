"""The router: twenty ways to ask for a document, and nineteen that must not.

The lane is chosen from his words before anything else runs -
photo_doc.wants_document() and photo_pdf.wants() - so a phrasing the predicate
misses lands in the front lane and comes back as prose with no file made. That
was measured on 12-16: six of these twenty missed both predicates ("write it up
as a file", "make this into something I can print", "I need this as a file",
"can you make this printable", "put this on paper for me", and the scan-to-PDF
variant "scan this into a pdf" which the PDF predicate covers).

The cue list is widened for the six. The other half of the table is the guard:
a question must never be pulled into a document lane, because a question
answered with a file is the same defect from the other side.
"""
import pytest

from stick import photo_doc, photo_pdf

# phrase -> the lane it must reach: "docx", "pdf", or "scan" (photo_pdf)
ASKS = {
    "put this in a doc": "docx",
    "type this up": "docx",
    "write it up as a file": "docx",
    "turn this into a PDF": "pdf",
    "save this as a doc": "docx",
    "make this into something I can print": "docx",
    "make a document of this": "docx",
    "scan this into a pdf": "scan",
    "make this a pdf": "pdf",
    "put this into a word document": "docx",
    "convert this to docx": "docx",
    "make a pdf out of these": "pdf",
    "put these pages in a document": "docx",
    "write this out as a document": "docx",
    "I need this as a file": "docx",
    "type this into a document for me": "docx",
    "can you make this printable": "docx",
    "give me this as a word file": "docx",
    "export this as a pdf": "pdf",
    "put this on paper for me": "docx",
}

QUESTIONS = [
    "what does this receipt say?",
    "what is the total on this?",
    "who signed this?",
    "is this a bill or an invoice?",
    "how much did I spend?",
    "what's the date on this?",
    "can you read this for me?",
    "does this add up?",
    "which shop is this from?",
    "what is in this photo?",
    "what's in this file?",
    "can you read this document for me?",
    "does this file look right?",
    "what does this file contain?",
    "is there a total in this document?",
    "what's on this page?",
    "who wrote this document?",
    "how many pages is this file?",
    "can you check this document for me?",
    # the gate's two false positives from widening to "file" (12-16): both are
    # asks ABOUT the file, not for a document made from it
    "make sense of this file",
    "save this file for me",
]


@pytest.mark.parametrize("text,lane", sorted(ASKS.items()))
def test_every_way_of_asking_for_a_document_reaches_a_document_lane(text, lane):
    doc = photo_doc.wants_document(text)
    scan = photo_pdf.wants(text)
    if lane == "docx":
        assert doc == "docx", (text, doc, scan)
    elif lane == "pdf":
        assert doc == "pdf", (text, doc, scan)
    else:                                   # the scan lane
        assert scan is True, (text, doc, scan)


@pytest.mark.parametrize("text", QUESTIONS)
def test_a_question_is_never_pulled_into_a_document_lane(text):
    assert photo_doc.wants_document(text) is None, text
    assert photo_pdf.wants(text) is False, text
