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


def test_a_delivered_document_never_carries_that_sentence(tmp_path):
    """The other direction, and the one the original defect was about: when a
    document goes, the sentence must not be anywhere in what he reads."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    _pdf(app, tid, "flight_list.pdf")
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "I read three airline pages and compared four "
                              "fares. The cheapest was 8,400 rupees on "
                              "Indigo.",
                      "files": []}))
    srv.stop()
    said = " ".join(_texts(app))
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert docs, app.tg.sent
    assert NOTE not in said, said
