"""A question that names a file prefers that file, and says when it has
nothing (#206, 12-19).

THE DEFECT, measured on main 72e472dc. docanswer.passages() asks the index for
the question's words and returns the rows in the index's own order, with no
notion of a file the question named:

    boiler.txt   Boiler service record. The boiler service is on 3 March. The
                 engineer will come within two days. The engineer is Dev.
    kitchen.txt  Kitchen notes. The kitchen tap was replaced on 2 December and
                 the plumber charged 1800 for it.

"in the kitchen notes, when does the engineer come" returned kitchen.txt first
(the word "kitchen" is what matched it) and the passage that answers second,
with nothing saying which is which. Nothing was attributed to the wrong file,
so this is not a false claim - it is a question he aimed at one file answered
with another file's passage in front of it.

THE FIX. When a question names a document that is in the index, that
document's passages come first and every passage from another file is marked
secondary, so the renderer can head it "from another file, in case it helps"
instead of leaving the model to work out which is which. A named file that has
nothing to say is said plainly before any other file is offered. With no file
named, the ranking is untouched.
"""
import os

from solus import docanswer, docindex
from solus.store import Store


def _file(tmp_path, name, text):
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def _corpus(tmp_path):
    st = Store(str(tmp_path))
    docindex.index_document(st, _file(
        tmp_path, "boiler.txt",
        "Boiler service record. The boiler service is on 3 March. The engineer "
        "will come within two days. The engineer is Dev."), "boiler.txt")
    docindex.index_document(st, _file(
        tmp_path, "kitchen.txt",
        "Kitchen notes. The kitchen tap was replaced on 2 December and the "
        "plumber charged 1800 for it."), "kitchen.txt")
    return st


def test_the_named_file_leads_and_the_other_is_secondary(tmp_path):
    """The reproduction from the issue: the ask names the kitchen notes."""
    st = _corpus(tmp_path)
    try:
        # the question matches both files ("service" in boiler.txt, the rest
        # in kitchen.txt) and names only one of them
        hits = docanswer.passages(
            st, "in the kitchen notes, what did the plumber charge for the "
                "service")
    finally:
        st.close()
    assert hits, hits
    assert hits[0]["document"] == "kitchen.txt", hits
    others = [h for h in hits if h["document"] != "kitchen.txt"]
    assert others, "the other file should still be offered, as secondary"
    assert all(h.get("secondary") for h in others), others


def test_a_named_file_with_nothing_to_say_is_said_plainly(tmp_path):
    """garden.txt holds the tap note but never the word the question asks
    about, so the answer has to say the named file does not mention it."""
    st = Store(str(tmp_path))
    try:
        docindex.index_document(st, _file(
            tmp_path, "garden.txt",
            "The plumber charged 1800 for the tap and the patio was resealed."),
            "garden.txt")
        docindex.index_document(st, _file(
            tmp_path, "boiler.txt",
            "Boiler service record. The engineer will come within two days. "
            "The engineer is Dev."), "boiler.txt")
        got = docanswer.answer(st, "in the garden notes, when does the "
                                   "engineer come")
        said = docanswer.said(got)
    finally:
        st.close()
    assert got["named"] == ["garden.txt"], got
    assert "garden" in said.lower() and "not mention" in said.lower(), said
    assert "another file" in said.lower(), said


def test_no_file_named_leaves_the_ranking_alone(tmp_path):
    """The guard: a plain question is not reordered and carries no marks."""
    st = _corpus(tmp_path)
    try:
        hits = docanswer.passages(st, "when does the engineer come to do the "
                                      "boiler service")
    finally:
        st.close()
    assert hits and hits[0]["document"] == "boiler.txt", hits
    assert not any(h.get("secondary") for h in hits), hits
