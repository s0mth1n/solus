"""THE "NO DOCUMENT" SENTENCE, PINNED IN ITS OWN WORDS.

The sentence is a claim about what the system did: "No document came out of
that run; what it found is above." It must be said when a run has a report and
nothing to attach, and it must not be said when something was attached.

The first version of this test asserted a pattern that three different
sentences satisfy, so it could not tell whether the note existed at all - the
gate made the note impossible and the test stayed green. This one asserts the
sentence itself.
"""
import os

from pypdf import PdfWriter

from test_core import _texts, make_app, run

NOTE = ("No document came out of that run; what it found is above.")


def _pdf(app, tid, name):
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    path = os.path.join(d, name)
    with open(path, "wb") as fh:
        w.write(fh)
    return path


def test_a_report_with_nothing_to_attach_says_so_in_its_own_words(tmp_path):
    """The run has something to report and no document: the sentence he reads
    is this one, word for word."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    run(app._deliver({"task_id": tid, "ok": False,
                      "text": "I read three airline pages and compared four "
                              "fares. The cheapest was 8,400 rupees on "
                              "Indigo.",
                      "files": []}))
    srv.stop()
    said = " ".join(_texts(app))
    assert "The cheapest was 8,400 rupees" in said, said
    assert NOTE in said, said
    assert not [b for k, b in app.tg.sent if k == "doc"], app.tg.sent


def test_a_file_the_scan_found_never_carries_that_sentence(tmp_path):
    """THE ONE PLACE THE TWO RECORDS CAN DISAGREE (gate 2, 12-17).

    The sentence is about what came out of the run. The record it reads is
    res["files"], which the assembly point fills: the registered names plus
    the disk scan. The worker registered nothing here and the pdf is only on
    disk, so the scan is the sole reason anything goes out - and the sentence
    must not be said.

    The identity assertion is the whole test. Without it this passed with the
    scan switched off, because the product then builds a document from the
    answer ("flight-pdf.pdf") and any doc at all satisfies "a document went".
    What is pinned is that the file he got is the one the scan found."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    path = _pdf(app, tid, "flight_list.pdf")
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "I read three airline pages and compared four "
                              "fares. The cheapest was 8,400 rupees on "
                              "Indigo.",
                      "files": []}))
    srv.stop()
    docs = [b for k, b in app.tg.sent if k == "doc"]
    said = " ".join(_texts(app))
    assert [os.path.basename(str(d)) for d in docs] == ["flight_list.pdf"], \
        app.tg.sent
    assert NOTE not in said, said
