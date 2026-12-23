"""A file he sends is hostile until it is read: the five attack shapes, driven
for real, with the agent still alive afterwards."""
import os
import zipfile

import pytest

from stick import docread, untrusted


def _zip(path, members, ratio_hint=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def _pdf_pages(path, n):
    """A real PDF with n blank pages."""
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(n):
        w.add_blank_page(width=200, height=200)
    with open(path, "wb") as f:
        w.write(f)
    return path


def _docx(tmp_path, body="<w:document><w:body><w:p><w:t>hi</w:t></w:p>"
                           "</w:body></w:document>", extra=None):
    members = {"word/document.xml": body}
    members.update(extra or {})
    return _zip(str(tmp_path / "doc.docx"), members)


# 1. a zip bomb -------------------------------------------------------------
def test_a_zip_bomb_is_refused_before_it_is_expanded(tmp_path):
    path = _zip(str(tmp_path / "bomb.docx"),
                {"word/document.xml": "\0" * (30 * 1024 * 1024)})
    info = untrusted.sniff(path)
    assert info["ratio"] > untrusted.MAX_RATIO, info
    text, why = untrusted.extract(path)
    assert text == "" and "zip bomb" in why, why
    assert str(untrusted.MAX_RATIO) in why, why


# 2. a deeply nested object -------------------------------------------------
def test_a_deeply_nested_document_is_refused(tmp_path):
    depth = untrusted.MAX_DEPTH + 40
    body = ("<w:document>" + "<w:p>" * depth + "<w:t>x</w:t>"
            + "</w:p>" * depth + "</w:document>")
    path = _docx(tmp_path, body)
    text, why = untrusted.extract(path)
    assert text == "" and "nested more than" in why, why
    assert str(untrusted.MAX_DEPTH) in why, why


# 3. an enormous page count ------------------------------------------------
def test_a_pdf_with_too_many_pages_is_refused(tmp_path):
    path = _pdf_pages(str(tmp_path / "many.pdf"), untrusted.MAX_PAGES + 20)
    text, why = untrusted.extract(path)
    assert text == "" and "pages" in why, why
    assert str(untrusted.MAX_PAGES) in why, why


# 4. a malformed structure -------------------------------------------------
def test_a_malformed_pdf_is_refused_not_retried(tmp_path):
    path = str(tmp_path / "broken.pdf")
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >>")
    text, why = untrusted.extract(path)
    assert text == "" and why.startswith("refused:"), why
    assert ("could not be read safely" in why or "trust" in why
            or "no readable pages" in why
            or "Nothing was extracted" in why), why


def test_a_malformed_archive_is_refused(tmp_path):
    path = str(tmp_path / "bad.docx")
    with open(path, "wb") as f:
        f.write(b"PK\x03\x04" + b"\x00" * 40)
    text, why = untrusted.extract(path)
    assert text == "" and "malformed" in why, why


# 5. a macro, an embedded executable, a type that does not match -----------
def test_a_macro_bearing_document_is_named(tmp_path):
    path = _docx(tmp_path, extra={"word/vbaProject.bin": b"\x00" * 32})
    text, why = untrusted.extract(path)
    assert text == "" and "macro" in why and "vbaProject" in why, why


def test_an_embedded_executable_is_named(tmp_path):
    path = _docx(tmp_path, extra={"word/embeddings/evil.exe": b"MZ\x90\x00"})
    text, why = untrusted.extract(path)
    assert text == "" and "executable" in why, why


def test_a_type_that_does_not_match_its_extension_is_named(tmp_path):
    path = _zip(str(tmp_path / "notreally.pdf"), {"a.txt": "x"})
    text, why = untrusted.extract(path)
    assert text == "" and "does not match its name" in why, why
    assert ".pdf" in why and "zip" in why, why


def test_a_pdf_with_a_launch_action_is_named(tmp_path):
    path = str(tmp_path / "run.pdf")
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4\n1 0 obj << /OpenAction << /S /Launch "
                b"/F (calc.exe) >> >>\n%%EOF\n")
    text, why = untrusted.extract(path)
    assert text == "" and "launch or JavaScript" in why, why


# a good file still reads, through the child, with the limits stated -------
def test_a_normal_document_still_reads(tmp_path):
    path = _docx(tmp_path, "<w:document><w:body><w:p><w:t>Quarterly report"
                           "</w:t></w:p></w:body></w:document>")
    assert untrusted.refuse_reason(path) is None
    text = docread.extract_text(path)
    assert "Quarterly report" in text, text


def test_the_limits_are_stated_numbers():
    assert untrusted.MAX_BYTES == 40 * 1024 * 1024
    assert untrusted.MAX_ENTRIES == 2000
    assert untrusted.MAX_RATIO == 120
    assert untrusted.MAX_PAGES == 300
    assert untrusted.MAX_DEPTH == 12
    assert untrusted.TIMEOUT_S == 30
    assert untrusted.MEM_MB == 512


def test_the_parse_runs_in_its_own_process_and_cannot_reach_the_network():
    assert "socket" in untrusted._CHILD and "RLIMIT_AS" in untrusted._CHILD
    assert "RLIMIT_CPU" in untrusted._CHILD
    # the isolation this box actually gives is stated, not assumed
    assert untrusted.isolation()


def test_a_child_that_hangs_is_stopped_and_the_agent_survives(tmp_path,
                                                             monkeypatch):
    """The bomb that would have run for minutes: the wall clock stops it and
    the caller gets a sentence, in this process, alive."""
    # a child that hangs: the wall clock is what stops it
    monkeypatch.setattr(untrusted, "_CHILD",
                        "import time\ntime.sleep(30)\nprint('{}')")
    path = _docx(tmp_path, "<w:document><w:body><w:p><w:t>x</w:t></w:p>"
                           "</w:body></w:document>")
    text, why = untrusted.extract(path, timeout=0.3)
    assert text == "" and "took longer than" in why, why
    # and this process is still here, still able to read a normal file
    monkeypatch.undo()
    good = _docx(tmp_path, "<w:document><w:body><w:p><w:t>alive</w:t></w:p>"
                           "</w:body></w:document>")
    assert "alive" in docread.extract_text(good)
