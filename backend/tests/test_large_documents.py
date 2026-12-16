"""A document too long to read whole says how much of it this is.

A 300-page PDF used to arrive as its first 30 pages and a 200,000-row sheet as
its first 1,129 rows, with nothing anywhere saying so: the answer then spoke
about "the document" as though it had all of it, which is the same lie as a
summary of the first thirty seconds presented as a summary of the whole.
"""

import os

from fpdf import FPDF

from solus import docread
from test_core import FakeTG, make_app, run


def pdf(path, pages=300):
    doc = FPDF()
    for i in range(pages):
        doc.add_page()
        doc.set_font("Helvetica", size=11)
        doc.cell(0, 8, f"Page {i + 1}: the freight total is {1000 + i} "
                       "rupees and the note continues.")
    doc.output(str(path))
    return str(path)


def send(app, path, name):
    data = open(path, "rb").read()

    class TG(FakeTG):
        async def file_bytes(self, fid):
            return data

    app.tg = TG()
    run(app.handle({"text": "what does it say?", "message_id": 1,
                    "document_file_id": "f1", "document_name": name}))
    return app.tg


def test_a_long_pdf_reports_which_pages_it_read(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "It says 1000 rupees."}])
    path = pdf(tmp_path / "big.pdf")
    try:
        tg = send(app, path, "big.pdf")
        lines = [b for k, b in tg.sent if k == "text"]
        asked = [r for r in srv.requests]
    finally:
        srv.stop()
    body = str(asked)
    assert "pages 1-30 of 300" in body, body[:400]
    assert lines and "pages 1-30 of 300" in lines[-1], lines
    assert "pages 31-60" in lines[-1], lines


def test_reading_a_page_range_continues_where_it_stopped(tmp_path):
    path = pdf(tmp_path / "big.pdf")
    text, meta = docread.read_document(path, pages=(31, 60))
    assert meta["from"] == 31 and meta["to"] == 60 and meta["total"] == 300
    assert meta["more"] is True
    assert text.startswith("Page 31:"), text[:40]


def test_the_last_range_says_there_is_no_more(tmp_path):
    path = pdf(tmp_path / "big.pdf", pages=40)
    text, meta = docread.read_document(path, pages=(31, 40))
    assert meta["to"] == 40 and meta["total"] == 40 and meta["more"] is False


def test_a_short_document_is_read_whole_and_says_nothing_about_ranges(
        tmp_path):
    app, srv = make_app(tmp_path, [{"content": "It says 1000 rupees."}])
    path = pdf(tmp_path / "small.pdf", pages=3)
    try:
        tg = send(app, path, "small.pdf")
        lines = [b for k, b in tg.sent if k == "text"]
    finally:
        srv.stop()
    assert lines, "he was told nothing"
    assert "pages" not in lines[-1].lower(), lines


def test_a_big_csv_reports_how_much_of_it_was_read(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "It starts at 0."}])
    path = tmp_path / "rows.csv"
    with open(path, "w") as f:
        for i in range(200000):
            f.write(f"{i},item-{i},{i * 3}\n")
    try:
        tg = send(app, str(path), "rows.csv")
        lines = [b for k, b in tg.sent if k == "text"]
    finally:
        srv.stop()
    assert lines and "first 20000 characters" in lines[-1], lines
    assert "the next part" in lines[-1], lines


def test_the_offer_is_made_once_not_on_every_later_reply(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "It says 1000 rupees."},
                                   {"content": "Something else entirely."}])
    path = pdf(tmp_path / "big.pdf")
    try:
        tg = send(app, path, "big.pdf")
        run(app.handle({"text": "and what about the weather",
                        "message_id": 2}))
        lines = [b for k, b in tg.sent if k == "text"]
    finally:
        srv.stop()
    later = [t for t in lines if "Something else" in t]
    assert later and "pages 31-60" not in later[0], lines
