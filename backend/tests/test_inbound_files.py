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
    from stick import docread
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


# ---- every way a document comes back unreadable ---------------------------
#
# The reader's note is not the answer. Each shape below used to reach the
# model as "file contents" and come back to him as a guess about a file
# nothing had read: the note the child-process reader writes - "(refused:
# ...)" - was not one of the notes unreadable_reason knew, so every refusal
# read as content (main 12-19). One rule for all of them: one line naming the
# file and the true reason, and no turn spent on a file that was never read.

import pytest


def _docx_with(extra=None, text="hi"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml",
                   '<?xml version="1.0"?><w:document xmlns:w="http://'
                   'schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   "<w:body><w:p><w:r><w:t>" + text
                   + "</w:t></w:r></w:p></w:body></w:document>")
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def _pdf_with_pages(n):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(n):
        w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _refused(app, srv, data, name):
    """(the lines he got, what the model was asked) for one document."""
    body, tg = send(app, srv, data, name)
    return [b for k, b in tg.sent if k == "text"], body


_REFUSED = [
    ("a malformed archive", b"PK\x03\x04" + b"\x00" * 40, "part.docx",
     "damaged"),
    ("a format nothing here reads", b"\x00\x01\x02binary", "part.bin",
     "format"),
    ("an empty file", b"", "notes.txt", "nothing"),
    ("a PDF nothing can open",
     b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >>", "broken.pdf",
     "damaged"),
    ("a picture named a PDF", b"\x89PNG\r\n\x1a\n" + b"\x00" * 40,
     "shot.pdf", "disagree"),
    ("a macro", _docx_with({"word/vbaProject.bin": b"\x00" * 32}),
     "form.docx", "macro"),
    ("an executable inside",
     _docx_with({"word/embeddings/evil.exe": b"MZ\x90\x00"}), "report.docx",
     "program"),
    ("a zip bomb", _docx_with({"word/bomb.bin": "\0" * (30 * 1024 * 1024)}),
     "bomb.docx", "unpacks"),
    ("a document nested too deep",
     _docx_with(text="<w:p>" * 60 + "x" + "</w:p>" * 60), "deep.docx",
     "nested"),
    ("too many pages", _pdf_with_pages(320), "many.pdf", "more pages"),
    ("a PDF that runs something",
     b"%PDF-1.4\n1 0 obj << /OpenAction << /S /Launch /F (calc.exe) >> >>\n"
     b"%%EOF\n", "run.pdf", "runs"),
    ("a truncated archive", b"PK\x03\x04" + b"\x00" * 4, "empty.docx",
     "damaged"),
]


@pytest.mark.parametrize("label,data,name,said", _REFUSED,
                         ids=[c[0] for c in _REFUSED])
def test_a_document_that_cannot_be_read_is_said_plainly(
        tmp_path, label, data, name, said):
    app, srv = make_app(tmp_path, [{"content": "I read it, it says 99"}])
    try:
        lines, asked = _refused(app, srv, data, name)
    finally:
        srv.stop()
    assert lines, f"{label}: he was told nothing at all"
    assert name in lines[0], (label, lines)
    assert said in lines[0].lower(), (label, lines[0])
    assert "99" not in lines[0], (label, lines[0])
    assert asked == "", (
        f"{label}: the model was asked about a file nothing had read")


def test_a_document_with_no_text_part_is_said_plainly(tmp_path):
    """A real zip, a real name, and nothing inside it to read."""
    data = _docx_with({"word/settings.xml": "<w:settings/>"})
    data = data.replace(b"word/document.xml", b"word/notes.xml")
    app, srv = make_app(tmp_path, [{"content": "I read it, it says 99"}])
    try:
        lines, asked = _refused(app, srv, data, "notes.docx")
    finally:
        srv.stop()
    assert lines and "notes.docx" in lines[0], lines
    assert "nothing" in lines[0].lower(), lines[0]
    assert asked == "", "the model was asked about a file nothing had read"


def test_a_file_over_the_size_limit_is_said_plainly(tmp_path):
    """A 41 MB file is past the 40 MB the reader takes: he hears the size,
    and nothing is opened."""
    data = b"%PDF-1.4\n" + b"\x00" * (41 * 1024 * 1024)
    app, srv = make_app(tmp_path, [{"content": "I read it, it says 99"}])
    try:
        lines, asked = _refused(app, srv, data, "huge.pdf")
    finally:
        srv.stop()
    assert lines and "huge.pdf" in lines[0], lines
    assert "bigger" in lines[0].lower(), lines[0]
    assert asked == "", "the model was asked about a file nothing had read"


def test_no_refusal_note_is_ever_read_as_content():
    """The seam, on its own: whatever the reader refused, its note is a
    refusal and never a document."""
    from stick import docread
    for note in ("(refused: part.xyz is a malformed archive and I could not "
                 "read its index. Nothing was opened.)",
                 "(refused: whatever the reader says next)",
                 "(refused:)"):
        assert docread.unreadable_reason(note) != "", note


def test_a_long_word_document_offers_its_next_part_as_text(tmp_path):
    """A 25,000-character .docx is more than one read. The next part is more
    of its text, not the bytes of the zip it is stored in."""
    text = "".join(f"line {i:05d} " for i in range(2500))
    data = _docx_with(text=text)
    app, srv = make_app(tmp_path, [{"content": "It is a long note."},
                                   {"content": "Continued."}])
    try:
        body, tg = send(app, srv, data, "long.docx")
        lines = [b for k, b in tg.sent if k == "text"]
        assert lines and "the next part" in lines[-1], lines
        run(app.handle({"text": "the next part", "message_id": 2}))
        asked = str(srv.requests[-1])
    finally:
        srv.stop()
    assert "line 0" in asked, asked[-400:]
    assert "PK" not in asked and "word/document.xml" not in asked, asked[-400:]


def test_the_read_document_tool_says_it_could_not_read_the_file(tmp_path):
    """The worker's own reader. A file it cannot open used to come back as
    the document's contents, wrapped as untrusted text, so a tool that had
    read nothing answered as though it had."""
    import pathlib

    from stick import tools as T
    app, srv = make_app(tmp_path, [{"content": "x"}])
    try:
        data = pathlib.Path(app.cfg.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        doc = data / "part.docx"
        doc.write_bytes(b"PK\x03\x04" + b"\x00" * 40)
        ctx = T.ToolContext(app.cfg, app.store)
        out = str(T._IMPLS["read_document"]({"path": str(doc)}, ctx, app))
    finally:
        srv.stop()
    assert "part.docx" in out, out
    assert "damaged" in out, out
    assert "<untrusted" not in out, out


def test_pages_with_no_text_are_not_called_the_end_of_the_document(tmp_path):
    """He asks for the second half of a document that is a scan: he hears
    that those pages have no text in them, not that he has the whole thing."""
    from fpdf import FPDF
    doc = FPDF()
    for i in range(30):
        doc.add_page()
        doc.set_font("Helvetica", size=11)
        doc.cell(0, 8, f"Page {i + 1}: the freight total is 1000 rupees.")
    for _ in range(10):
        doc.add_page()                       # the scanned half: no text
    data = bytes(doc.output())
    app, srv = make_app(tmp_path, [{"content": "It says 1000 rupees."},
                                   {"content": "unused"}])
    try:
        body, tg = send(app, srv, data, "half-scan.pdf")
        run(app.handle({"text": "pages 31-40", "message_id": 2}))
        lines = [b for k, b in tg.sent if k == "text"]
    finally:
        srv.stop()
    assert lines, "he was told nothing"
    assert "no text in them" in lines[-1], lines
    assert "whole thing" not in lines[-1], lines
