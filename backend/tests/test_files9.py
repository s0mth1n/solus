"""Survey 9 file handling: xlsx rows, Devanagari PDFs, scanned-PDF honesty."""
import os
import zipfile

import pytest

from solus import docread


def _xlsx(path, sheets, shared):
    """A minimal real xlsx: named sheets, shared strings, numbers."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/sharedStrings.xml",
                   '<sst xmlns="http://schemas.openxmlformats.org/'
                   'spreadsheetml/2006/main">'
                   + "".join(f"<si><t>{s}</t></si>" for s in shared)
                   + "</sst>")
        z.writestr("xl/workbook.xml",
                   '<workbook xmlns="http://schemas.openxmlformats.org/'
                   'spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/'
                   'officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{n}" sheetId="{i}" '
                             f'r:id="rId{i}"/>'
                             for i, (n, _) in enumerate(sheets, 1))
                   + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="t" '
                             f'Target="worksheets/sheet{i}.xml"/>'
                             for i in range(1, len(sheets) + 1))
                   + "</Relationships>")
        for i, (_, rows) in enumerate(sheets, 1):
            body = "".join(
                f"<row>" + "".join(
                    f'<c r="{col}{rn}" t="{t}"><v>{v}</v></c>'
                    for col, t, v in cells) + "</row>"
                for rn, cells in enumerate(rows, 1))
            z.writestr(f"xl/worksheets/sheet{i}.xml",
                       '<worksheet xmlns="http://schemas.openxmlformats.'
                       'org/spreadsheetml/2006/main"><sheetData>'
                       + body + "</sheetData></worksheet>")


def test_xlsx_rows_resolve_shared_strings(tmp_path):
    """Survey 9.1: one CSV-ish line per row, sheet-name header per sheet,
    shared strings resolved, numbers as-is, dates noted as serials."""
    p = str(tmp_path / "book.xlsx")
    _xlsx(p, [("People", [[("A", "s", "0"), ("B", "s", "1")],
                          [("A", "s", "2"), ("B", "n", "42")]]),
              ("Cities", [[("A", "s", "3")]])],
          ["name", "city", "tester", "exampletown"])
    text = docread.extract_text(p)
    assert "(dates are serial numbers)" in text
    assert "[People]" in text and "[Cities]" in text
    lines = text.splitlines()
    assert "name\tcity" in lines
    assert "tester\t42" in lines
    assert lines[lines.index("[Cities]") + 1] == "exampletown"


def test_pdf_with_devanagari_builds_with_pinned_ttf(tmp_path, monkeypatch):
    """Survey 9.2: a Devanagari brief builds with the TTF the owner put in
    the data dir, when its sha256 matches the pin."""
    pytest.importorskip("fpdf")
    import hashlib
    import solus.docgen as dg
    from solus import docgen
    font = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Thin.ttf"
    if not os.path.isfile(font):
        pytest.skip("no Devanagari TTF on this box")
    d = tmp_path / "data"
    d.mkdir()
    import shutil
    shutil.copy(font, d / dg.DEV_FONT_NAME)
    monkeypatch.setattr(dg, "DEV_FONT_SHA256",
                        hashlib.sha256(open(font, "rb").read()).hexdigest())
    p = str(tmp_path / "h.pdf")
    docgen.build_pdf("जयपुर योजना", "- पहला बिंदु\n- दूसरा बिंदु", p,
                     data_dir=str(d))
    text = docread.extract_text(p)
    assert "जयपुर" in text and "पहला" in text


def test_font_with_wrong_sha256_is_ignored(tmp_path):
    """A file at the right name but not the pinned bytes is never used."""
    import solus.docgen as dg
    d = tmp_path / "data"
    d.mkdir()
    (d / dg.DEV_FONT_NAME).write_bytes(b"not the font" * 100)
    lines = []
    assert dg._dev_font(str(d), log=lines.append) is None
    assert len(lines) == 1 and "sha256" in lines[0]


def test_font_env_var_is_honoured(tmp_path, monkeypatch):
    import hashlib
    import solus.docgen as dg
    f = tmp_path / "x.ttf"
    f.write_bytes(b"bytes")
    monkeypatch.setattr(dg, "DEV_FONT_SHA256",
                        hashlib.sha256(b"bytes").hexdigest())
    monkeypatch.setenv("SOLUS_DEVANAGARI_FONT", str(f))
    assert dg._dev_font(None) == str(f)


def test_font_is_never_fetched_over_the_network(tmp_path, monkeypatch):
    """No silent runtime fetch: with no font present, no URL is opened."""
    import urllib.request
    import solus.docgen as dg

    def boom(*a, **k):
        raise AssertionError("network fetch attempted")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.delenv("SOLUS_DEVANAGARI_FONT", raising=False)
    assert dg._dev_font(str(tmp_path)) is None


def test_pdf_without_font_falls_back_with_one_log_line(tmp_path):
    """Survey 9.2: no TTF and no network still builds; one log line."""
    pytest.importorskip("fpdf")
    from solus import docgen
    d = tmp_path / "data"
    d.mkdir()
    lines = []
    import solus.docgen as dg
    orig = dg._dev_font
    dg._dev_font = lambda data_dir, log=print: None   # offline, no font
    try:
        p = str(tmp_path / "f.pdf")
        docgen.build_pdf("जयपुर", "- बिंदु", p, data_dir=str(d),
                         log=lines.append)
    finally:
        dg._dev_font = orig
    assert os.path.getsize(p) > 0
    assert lines == ["docgen: Devanagari font unavailable, "
                     "building with Helvetica fallback"]


def test_scanned_pdf_says_so(tmp_path):
    """Survey 9.3: under ~10 chars/page of text the read says the PDF
    looks scanned instead of returning a near-empty string.

    THE PROPERTY, NOT THE SENTENCE (12-19). This line has been two different
    things in two days: at afbdc503 a scan came back as "(refused: scan.pdf:
    looks scanned. Nothing was extracted.)" - a refusal, the same shape a
    damaged file gets - and 881ec22d made it a note with advice of its own.
    Pinning the sentence reds on either change and says nothing about which
    of the two the reader is doing. So the test asks what the line must do:
    name the file as a scan, not as a refusal, say what to do instead, and
    not be the damaged-file line.
    """
    import re
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.add_blank_page(width=200, height=200)
    p = str(tmp_path / "scan.pdf")
    with open(p, "wb") as f:
        w.write(f)
    out = docread.extract_text(p)
    assert out, "a scan came back as nothing at all"
    assert "scann" in out.lower(), out              # named as a scan
    assert "refused" not in out.lower(), out        # not the damaged shape
    assert re.search(r"photograph|send (?:me )?the text|paste|type it",
                     out, re.I), out                # and what to do instead

    # AND IT IS NOT THE DAMAGED-FILE LINE. A scan and a file the reader
    # cannot open are two different problems for the person holding the
    # phone: one is answered with a note, the other with a refusal, and
    # neither may read as the other.
    from solus import untrusted
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >>")
    scan_text, scan_refusal = untrusted.extract(p)
    _broken_text, broken_refusal = untrusted.extract(str(broken))
    assert not scan_refusal, scan_refusal
    assert broken_refusal, "a damaged PDF was not refused"
    assert "scann" in scan_text.lower(), scan_text
    assert "scann" not in broken_refusal.lower(), broken_refusal
    assert scan_text.strip("()") != broken_refusal.strip("()")


def test_scanned_pdf_note_and_corrupt_pdf_refusal_are_different(tmp_path):
    """A scan's actionable note is distinct from a PDF the reader cannot
    open: one is returned as a note, the other as a refusal."""
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    from solus import untrusted

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_blank_page(width=200, height=200)
    scanned = tmp_path / "scan.pdf"
    with open(scanned, "wb") as f:
        writer.write(f)

    corrupt = tmp_path / "broken.pdf"
    corrupt.write_bytes(
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >>")

    scan_text, scan_refusal = untrusted.extract(str(scanned))
    corrupt_text, corrupt_refusal = untrusted.extract(str(corrupt))
    assert scan_text.startswith("(this PDF looks scanned:"), scan_text
    assert docread.unreadable_reason(scan_text) == "looks scanned"
    assert not scan_refusal, scan_refusal
    assert corrupt_text == "", corrupt_text
    assert corrupt_refusal.startswith("refused: broken.pdf:"), corrupt_refusal
    assert "could not read" in corrupt_refusal.lower(), corrupt_refusal
