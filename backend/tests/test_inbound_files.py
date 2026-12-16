"""The four things he actually sends: a PDF, a Word document, a spreadsheet
and a photo.

The photo lane has its own file. This one pins the document lane end to end,
through the real message path: the file arrives as a Telegram document, its
bytes are saved, the text is read, and the turn that answers carries that
text. And when a file cannot be read, he is told so in a line of our own
words rather than the turn quietly going on without it.
"""

import io
import json
import zipfile

from test_core import FakeTG, make_app, run

SECRET = "quarterly freight total 4,182 rupees"


def pdf_bytes(text=SECRET):
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, text)
    return bytes(pdf.output())


def docx_bytes(text=SECRET):
    """A real .docx: a zip with word/document.xml in it."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml",
                   '<?xml version="1.0"?><w:document xmlns:w="http://'
                   'schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   "<w:body><w:p><w:r><w:t>" + text
                   + "</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def xlsx_bytes(cell=SECRET):
    """A real .xlsx: shared strings plus one sheet."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml",
                   '<?xml version="1.0"?><sst xmlns="http://schemas.'
                   'openxmlformats.org/spreadsheetml/2006/main">'
                   f"<si><t>{cell}</t></si></sst>")
        z.writestr("xl/worksheets/sheet1.xml",
                   '<?xml version="1.0"?><worksheet xmlns="http://schemas.'
                   'openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                   '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                   "</sheetData></worksheet>")
    return buf.getvalue()


def send(app, srv, data, name, caption="what is in this?"):
    """One message with a document, through the real handler."""
    class TG(FakeTG):
        async def file_bytes(self, fid):
            return data

    app.tg = TG()
    run(app.handle({"text": caption, "message_id": 1,
                    "document_file_id": "f1", "document_name": name}))
    body = json.dumps(srv.requests) if srv.requests else ""
    return body, app.tg


def test_a_pdf_he_sends_is_read_and_used_in_the_turn(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "the freight total is 4,182"}])
    try:
        body, _ = send(app, srv, pdf_bytes(), "freight.pdf")
    finally:
        srv.stop()
    assert SECRET in body, body[:600]


def test_a_word_document_he_sends_is_read_and_used_in_the_turn(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "got it"}])
    try:
        body, _ = send(app, srv, docx_bytes(), "freight.docx")
    finally:
        srv.stop()
    assert SECRET in body, body[:600]


def test_a_spreadsheet_he_sends_is_read_and_used_in_the_turn(tmp_path):
    """The amount keeps its comma: a tab separates the columns, so "4,182"
    is one number and not two."""
    app, srv = make_app(tmp_path, [{"content": "got it"}])
    try:
        body, _ = send(app, srv, xlsx_bytes(), "freight.xlsx")
    finally:
        srv.stop()
    assert SECRET in body, body[:600]


def test_a_file_it_cannot_read_is_said_plainly(tmp_path):
    """A .zip of a CAD file: nothing to read. He gets one line naming the
    file and why, and no turn is spent pretending to have read it."""
    app, srv = make_app(tmp_path, [{"content": "I read it, it says 99"}])
    try:
        body, tg = send(app, srv, b"PK\x03\x04not-really-a-zip", "part.xyz")
    finally:
        srv.stop()
    texts = [b for k, b in tg.sent if k == "text"]
    assert texts, "he was told nothing at all"
    assert "part.xyz" in texts[0], texts
    assert "99" not in texts[0], texts
    assert "read it, it says 99" not in json.dumps(tg.sent), tg.sent


def test_a_scanned_pdf_is_said_plainly(tmp_path):
    """A PDF with no text layer: it cannot be read, and he is told which
    thing to send instead."""
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()
    data = bytes(pdf.output())          # an empty page: no text at all
    app, srv = make_app(tmp_path, [{"content": "I read it"}])
    try:
        body, tg = send(app, srv, data, "scan.pdf")
    finally:
        srv.stop()
    texts = [b for k, b in tg.sent if k == "text"]
    assert texts, "he was told nothing at all"
    assert "scan.pdf" in texts[0], texts
    assert "I read it" not in json.dumps(tg.sent), tg.sent


def test_a_short_real_document_is_not_called_unreadable():
    """The reader's own markers decide, not the shape of the text: a short
    document that opens with a bracket is content."""
    from solus import docread
    for content in ("(draft) notes for the trip", "(1) buy milk",
                    "see (appendix B)", "x"):
        assert docread.unreadable_reason(content) == "", content
    for note, why in (
            ("(unsupported file type)", "unsupported file type"),
            ("(PDF text extraction needs pypdf: pip install pypdf)",
             "needs pypdf"),
            ("(this PDF looks scanned: no text layer; photograph the pages "
             "instead)", "looks scanned"),
            ("(could not read: BadZipFile)", "could not read: BadZipFile"),
            ("", "it came through empty")):
        assert docread.unreadable_reason(note) == why, (note, why)


def test_a_real_document_that_starts_with_a_bracket_still_reaches_the_turn(
        tmp_path):
    """End to end: the same text, sent as a .txt, is read and used."""
    app, srv = make_app(tmp_path, [{"content": "got it"}])
    try:
        body, _ = send(app, srv, b"(draft) freight total 4,182 rupees",
                       "draft.txt")
    finally:
        srv.stop()
    assert "(draft) freight total 4,182 rupees" in body, body[:400]
