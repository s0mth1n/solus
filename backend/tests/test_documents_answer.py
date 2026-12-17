"""Ask across his documents: every claim carries its file and page, and a
claim no passage backs is refused instead of blended in.

The index, the chunking and the page were already there (row 78's stated
criterion is met and landed). What was missing is the answer surface, and the
half that makes a citation mean something: a sentence the model writes is
checked against the passages, and one with nothing behind it comes back
marked, so it cannot be said as if it were read from a file.
"""
import os

import pytest

from solus import docanswer, docindex
from solus.store import Store
from solus import tools as T
from test_core import make_cfg


def _pdf(tmp_path, name, pages):
    """A real PDF, so the page a claim is cited to is a real page and not a
    guess: the text-file path indexes a whole file as page 1."""
    from fpdf import FPDF
    doc = FPDF()
    for line in pages:
        doc.add_page()
        doc.set_font("Helvetica", size=11)
        doc.cell(0, 8, line)
    path = tmp_path / name
    doc.output(str(path))
    return str(path)


def _unwrap(text: str) -> str:
    """The passage as a person reads it: the model's copy carries the
    <untrusted> wrapper, his copy does not."""
    import re
    return re.sub(r"</?untrusted[^>]*>", "", text).strip("\n")


def _indexed(tmp_path):
    st = Store(str(tmp_path))
    contract = _pdf(tmp_path, "contract.pdf", [
        "The supplier is Chalk Point Engineering.",
        "Termination requires sixty days written notice to the other party.",
    ])
    invoice = _pdf(tmp_path, "invoice.pdf", [
        "Invoice 4471 for the freight total of 4291 rupees.",
        "Payment is due within thirty days of the invoice date.",
    ])
    docindex.index_document(st, contract, "contract.pdf")
    docindex.index_document(st, invoice, "invoice.pdf")
    return st


# ---- the claim check -------------------------------------------------------

def test_a_claim_taken_from_a_passage_is_grounded_with_its_page(tmp_path):
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, "termination requires sixty days written "
                                   "notice", question="what does the contract "
                                   "say about termination")
    finally:
        st.close()
    assert got["grounded"] is True, got
    assert got["document"] == "contract.pdf", got
    assert got["page"] == 2, got


def test_a_claim_no_document_backs_is_refused(tmp_path):
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, "the supplier is paid in euros every "
                                   "quarter", question="how is the supplier "
                                   "paid")
    finally:
        st.close()
    assert got["grounded"] is False, got
    assert got.get("why"), got


def test_a_claim_from_the_right_document_but_the_wrong_fact_is_refused(tmp_path):
    """The near miss: same file, same subject, a fact the file does not say.
    This is the case a citation would paper over if the check were loose."""
    st = _indexed(tmp_path)
    try:
        got = docanswer.ground(st, "termination requires ninety days notice "
                                   "by email",
                               question="what does the contract say about "
                                        "termination")
    finally:
        st.close()
    assert got["grounded"] is False, got
    # it names the closest passage it looked at, and the words that are the
    # whole difference between the file and the sentence
    assert got.get("document"), got
    assert "does not carry" in got["why"], got
    assert "ninety" in got["why"], got


def test_the_answer_says_which_claims_it_cannot_ground(tmp_path):
    st = _indexed(tmp_path)
    try:
        res = docanswer.answer(st, "what does the contract say", [
            "termination requires sixty days written notice",
            "the contract renews automatically for five years",
        ])
    finally:
        st.close()
    text = docanswer.said(res)
    assert "sixty days written notice" in text, text
    assert "[contract.pdf page 2]" in text, text
    assert "I cannot find this in your files" in text, text
    assert "renews automatically" in text, text


def test_nothing_in_the_files_answers_that(tmp_path):
    st = _indexed(tmp_path)
    try:
        res = docanswer.answer(st, "what is the airspeed of a swallow")
        text = docanswer.said(res)
    finally:
        st.close()
    assert "Nothing in the files" in text, text


# ---- the tool a turn can call ---------------------------------------------

def test_the_tool_answers_with_the_file_and_page(tmp_path):
    st = _indexed(tmp_path)
    ctx = T.ToolContext(make_cfg(tmp_path, []), st)
    import asyncio
    out = asyncio.run(T.run_tool("documents",
                                 {"question": "when is payment due"}, ctx))
    assert "invoice.pdf page 2" in out, out
    assert "thirty days" in out, out
    st.close()


def test_the_tool_refuses_a_claim_it_cannot_ground(tmp_path):
    import asyncio
    st = _indexed(tmp_path)
    ctx = T.ToolContext(make_cfg(tmp_path, []), st)
    try:
        out = asyncio.run(T.run_tool(
            "documents",
            {"question": "what does the invoice say",
             "claims": ["payment is due within thirty days",
                        "the invoice is payable in gold"]}, ctx))
    finally:
        st.close()
    assert "thirty days" in out, out
    assert "I cannot find this in your files" in out, out
    assert "gold" in out, out

def test_the_chat_command_and_the_tool_render_the_same_answer(tmp_path):
    """One question, two surfaces: /docs in chat and the documents tool.

    They were two renderers - cite() marks a cut with "...", the tool cut at
    160 with no mark - and two retrieval paths - /docs asked index.retrieve,
    the tool asked store.search_documents when no embedder was configured. So
    the same question could come back in different bytes, and each surface was
    only ever asserted on its own.
    """
    import os
    from test_core import make_app
    from solus import docindex, tools

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 2})
    try:
        p = os.path.join(str(tmp_path), "lease.txt")
        with open(p, "w", encoding="utf-8") as f:
            # long enough that a renderer which cuts at 160 bytes has to
            # decide what it does at the cut: that is where the two used to
            # differ, so the equality test has to be able to see it
            f.write("The deposit is refunded within fourteen days of the "
                    "inspection, which the landlord carries out with the "
                    "tenant present, and nothing is withheld for normal wear "
                    "and tear, ordinary cleanliness, or the cost of any "
                    "repair the landlord was already obliged to make under "
                    "the tenancy agreement.")
        docindex.index_document(app.store, p, "lease.txt")
        question = "deposit refunded"
        in_chat = app._docs_text(question)
        via_tool = tools._IMPLS["documents"]({"question": question},
                                             tools.ToolContext(app.cfg,
                                                               app.store),
                                             app)
        # THE ONE DIFFERENCE IS THE WRAPPER (12-17), and it is deliberate: the
        # tool result goes to the model, so the document's own wording is
        # marked <untrusted>; /docs renders the same passage to HIM, where a
        # tag would be noise. Same words, same citation, one channel marked.
        assert via_tool.startswith('<untrusted source="passage from'), via_tool
        assert via_tool.endswith("</untrusted>"), via_tool
        assert in_chat == _unwrap(via_tool), (in_chat, via_tool)
        assert "lease.txt page 1" in in_chat, in_chat
        # and with a vector half configured, which is the other retrieval
        # path: the tool used to skip index.retrieve entirely when nothing
        # was configured, so the two could answer from different halves
        from solus import index
        app.cfg.doc_vectors_embedder = "hashed-trigrams"
        index.index_chunks(app.store, embed=index.hashed_embedder,
                           model="hashed-trigrams")
        in_chat2 = app._docs_text(question)
        via_tool2 = tools._IMPLS["documents"]({"question": question},
                                              tools.ToolContext(app.cfg,
                                                                app.store),
                                              app)
        assert in_chat2 == _unwrap(via_tool2), (in_chat2, via_tool2)
    finally:
        srv.stop()
