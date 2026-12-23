"""Ask across his documents: every claim carries its file and page, and a
claim no passage backs is refused instead of blended in.

The index, the chunking and the page were already there (row 78's stated
criterion is met and landed). What was missing is the answer surface, and the
half that makes a citation mean something: a sentence the model writes is
checked against the passages, and one with nothing behind it comes back
marked, so it cannot be said as if it were read from a file. A figure in the
sentence is checked by value, not by spelling, so a page reading 412.50 does
not carry a sentence saying 900.
"""
import os

import re

import pytest

from stick import docanswer, docindex
from stick.store import Store
from stick import tools as T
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


# ---- a figure is part of the claim (issue #117) ----------------------------
#
# THE DEFECT, measured on 586d5701: words() keeps [A-Za-z] and a digit cannot
# match it, so a number was in no comparison at all. "The invoice total was
# 900 pounds" came back GROUNDED AND CITED to a file reading 412.50, while a
# changed word ("5 April") or a changed name ("Priya") was refused. A check
# that attaches a citation to a wrong figure is worse than no check: it looks
# checked, and the model then says "Answered from the files."
#
# THE FIX. Every figure in the claim has to be one the passage states, by
# value and unit (figures.py) - the comparison research.check already makes
# for a web claim and receipt.check makes for a printed total. 412.50, 412.5
# and "£412.50" are one figure; 900 is not it.

BOILER = ("Boiler service record. The boiler service is on 3 March. "
          "The invoice total was 412.50 pounds. The engineer is called Dev.")


def _one_file(tmp_path, text, name="boiler.txt"):
    """One indexed text file, so a claim is checked against a page that says
    exactly what the text says."""
    st = Store(str(tmp_path))
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    docindex.index_document(st, str(p), name)
    return st


THE_FIVE = [
    # the claim, whether the page carries it, and what a refusal must name
    ("The boiler service is on 3 March", True, ""),
    ("The invoice total was 412.50 pounds", True, ""),
    ("The invoice total was 900 pounds", False, "412.50 pounds"),
    ("The boiler service is on 5 April", False, "3 March"),
    ("The engineer is called Priya", False, "priya"),
]


@pytest.mark.parametrize("claim,carried,wrong", THE_FIVE)
def test_the_five_sentences_from_the_report(tmp_path, claim, carried, wrong):
    """Issue #117's reproduction, all five sentences: the two the file states
    are grounded, the three it does not are refused, and a wrong figure is
    refused with the figure the page does state."""
    st = _one_file(tmp_path, BOILER)
    try:
        got = docanswer.ground(st, claim, question="boiler service record")
    finally:
        st.close()
    assert got["grounded"] is carried, got
    if carried:
        assert got["document"] == "boiler.txt", got
        assert got["page"] == 1, got
    else:
        assert wrong in got["why"], got


def test_the_answer_refuses_the_wrong_total_instead_of_citing_it(tmp_path):
    """What he is told: no citation on a sentence the file does not state,
    and the number it does state, so the refusal is checkable."""
    st = _one_file(tmp_path, BOILER)
    try:
        res = docanswer.answer(st, "what does the boiler record say",
                               ["The invoice total was 900 pounds"])
        text = docanswer.said(res)
    finally:
        st.close()
    assert res["grounded"] == [], res
    assert "I cannot find this in your files" in text, text
    assert "900 pounds" in text and "412.50 pounds" in text, text
    assert "page 1]" not in text, text


def test_the_figure_comparison_is_what_refuses_the_wrong_total(tmp_path,
                                                               monkeypatch):
    """The check bites: take the figure comparison out and the same sentence
    is grounded again by the word rule alone, which is exactly the defect."""
    from stick import figures
    st = _one_file(tmp_path, BOILER)
    try:
        monkeypatch.setattr(figures, "missing", lambda claim, src: [])
        got = docanswer.ground(st, "The invoice total was 900 pounds",
                               question="boiler service record")
    finally:
        st.close()
    assert got["grounded"] is True, got


NOTATIONS = [
    # the page, the claim: one figure written two ways
    ("The invoice total was £412.50.",
     "The invoice total was 412.50 pounds"),
    ("The invoice total was 412.5 pounds.",
     "The invoice total was 412.50 pounds"),
    ("The boiler service is on 03/03/2026.",
     "The boiler service is on 3 March"),
    ("The invoice total was 1,299 dollars.",
     "The invoice total was $1299"),
]


@pytest.mark.parametrize("page,claim", NOTATIONS)
def test_the_same_figure_in_another_notation_is_not_refused(tmp_path, page,
                                                            claim):
    """The check must not fire when the page states the same number its own
    way: a symbol for a word, a trailing zero, an ISO date for a written one,
    a separator."""
    st = _one_file(tmp_path, page, name="doc.txt")
    try:
        got = docanswer.ground(st, claim,
                               question="invoice total boiler service")
    finally:
        st.close()
    assert got["grounded"] is True, got


def test_a_claim_that_is_only_a_figure_the_page_states_is_grounded(tmp_path):
    """The rule research.check already applies to a bare "1299 dollars": a
    figure the page states exactly is support on its own."""
    st = _one_file(tmp_path, "The invoice total was 412.50 pounds.")
    try:
        ok = docanswer.ground(st, "412.50 pounds", question="invoice total")
        no = docanswer.ground(st, "900 pounds", question="invoice total")
    finally:
        st.close()
    assert ok["grounded"] is True, ok
    assert no["grounded"] is False, no
    assert "412.50 pounds" in no["why"], no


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
    from stick import docindex, tools

    app, srv = make_app(tmp_path, {})   # no front lane: these exercise the tool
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
        assert re.match(r'<untrusted\b[^>]*source="passage from', via_tool), via_tool
        assert via_tool.endswith("</untrusted>"), via_tool
        assert in_chat == _unwrap(via_tool), (in_chat, via_tool)
        assert "lease.txt page 1" in in_chat, in_chat
        # and with a vector half configured, which is the other retrieval
        # path: the tool used to skip index.retrieve entirely when nothing
        # was configured, so the two could answer from different halves
        from stick import index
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

def test_the_tool_path_goes_through_the_one_seam(tmp_path):
    """The seam is a call, and this pins the call.

    docanswer.passages used to ask store.search_documents directly whenever no
    embedder was configured. Both branches now ask index.retrieve, and the way
    to see the difference is not the bytes - with nothing configured,
    retrieve() IS search_documents - but whether retrieve is consulted at all.
    A sentinel returned by retrieve() only reaches the caller if the seam is
    used.
    """
    from test_core import make_app
    from stick import docanswer, index

    app, srv = make_app(tmp_path, {})   # no front lane: these exercise the tool
    try:
        # the sentinel carries the claim's own words, so grounding can score
        # it: the point is which half answered, not what it found
        sentinel = [{"document": "sentinel.txt", "page": 7,
                     "text": "the deposit is refunded within fourteen days"}]
        real = index.retrieve
        index.retrieve = lambda store, cfg, q, k=5: list(sentinel)
        try:
            got = docanswer.passages(app.store, "anything at all",
                                     cfg=app.cfg)
            # and the module's own grounding path, which is the caller that
            # passed no cfg before: the claim and the passage list beside it
            # must answer from the same half
            grounded = docanswer.ground(app.store,
                                        "the deposit is refunded",
                                        question="deposit", cfg=app.cfg)
        finally:
            index.retrieve = real
        assert got == sentinel, (
            "docanswer did not ask index.retrieve, so the one-seam comment is "
            f"wrong: it asked something else and got {got}")
        assert grounded.get("document") == "sentinel.txt", (
            "docanswer.ground did not ask index.retrieve: grounding answered "
            f"from another half and got {grounded}")
    finally:
        srv.stop()


def test_with_nothing_configured_retrieve_is_the_word_index(tmp_path):
    """The other half of the claim, stated rather than assumed: with no
    embedder configured, retrieve() returns exactly what the word index
    returns - which is why the two paths could not be told apart by bytes."""
    import os
    from test_core import make_app
    from stick import docindex, index

    app, srv = make_app(tmp_path, {})   # no front lane: these exercise the tool
    try:
        p = os.path.join(str(tmp_path), "lease.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("The deposit is refunded within fourteen days.")
        docindex.index_document(app.store, p, "lease.txt")
        app.cfg.doc_vectors_embedder = ""
        assert index.retrieve(app.store, app.cfg, "deposit", k=4) == \
            app.store.search_documents("deposit", limit=4)
    finally:
        srv.stop()
