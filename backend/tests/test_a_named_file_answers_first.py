"""A question that names a file prefers that file, and says when it is silent
(12-19).

MEASURED ON MAIN 72e472dc: "in the kitchen notes, when does the engineer come"
returned the kitchen passage first (it has nothing about the engineer) and the
boiler passage - the one that answers - second, with nothing saying which was
which. Each passage carries its own file name, so nothing was misattributed;
the cost was a question aimed at one file answered from another, with the
wrong one on top.

WHAT IS DONE HERE:
  * the file the question names is found by name or stem, and its passages
    come first;
  * passages from other files are kept - a named file with nothing to say must
    not leave the question unanswered - and marked "[another file]" in the
    citation;
  * when another file carries the question's words and the named one does
    not, the answer says so in words before the passages, so he is not left to
    notice it.
"""
import pytest

from solus import docanswer, docindex
from solus.store import Store

BOILER = ("Boiler service record. The boiler service is on 3 March. "
          "The engineer will come within two days. The engineer is Dev.")
KITCHEN = ("Kitchen notes. The kitchen tap was replaced on 2 December and "
           "the plumber charged 1800 for it.")


def _indexed(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    st = Store(str(tmp_path))
    (inbox / "boiler.txt").write_text(BOILER, encoding="utf-8")
    (inbox / "kitchen.txt").write_text(KITCHEN, encoding="utf-8")
    docindex.backfill(st, str(tmp_path))
    return st


def test_the_named_file_is_found_by_name_or_stem(tmp_path):
    st = _indexed(tmp_path)
    try:
        assert docindex.named_documents(st, "in the kitchen notes, when does "
                                            "the engineer come") == ["kitchen.txt"]
        assert docindex.named_documents(st, "kitchen.txt says what") == ["kitchen.txt"]
        assert docindex.named_documents(st, "when does the engineer come") == []
    finally:
        st.close()


def test_the_named_file_comes_first_and_the_rest_are_marked(tmp_path):
    st = _indexed(tmp_path)
    try:
        hits = docanswer.passages(
            st, "in the kitchen notes, when does the engineer come")
        assert hits[0]["document"] == "kitchen.txt", hits
        others = [h for h in hits if h["document"] != "kitchen.txt"]
        assert others and all(h.get("other_file") for h in others), hits
        assert "[another file]" in docindex.cite(others[0])
        assert "[another file]" not in docindex.cite(hits[0])
    finally:
        st.close()


def test_a_silent_named_file_is_said_plainly(tmp_path):
    st = _indexed(tmp_path)
    try:
        said = docanswer.said(docanswer.answer(
            st, "in the kitchen notes, when does the engineer come"))
    finally:
        st.close()
    assert said.startswith("kitchen.txt does not mention engineer, come."), said
    assert "from another file" in said.split("\n")[0], said
    # and the passage that answers is still there
    assert "boiler.txt" in said, said


def test_a_question_with_no_file_named_is_unchanged(tmp_path):
    st = _indexed(tmp_path)
    try:
        hits = docanswer.passages(st, "when does the engineer come")
        assert [h["document"] for h in hits] == ["boiler.txt"], hits
        said = docanswer.said(docanswer.answer(st, "when does the engineer come"))
    finally:
        st.close()
    assert "does not mention" not in said, said
    assert "[another file]" not in said, said


def test_a_named_file_that_answers_gets_no_warning(tmp_path):
    st = _indexed(tmp_path)
    try:
        said = docanswer.said(docanswer.answer(
            st, "what do the kitchen notes say about the tap"))
    finally:
        st.close()
    assert "does not mention" not in said, said
    assert "kitchen.txt page 1" in said, said


def test_the_preference_is_what_puts_it_first(tmp_path, monkeypatch):
    """It bites: with the preference taken out, the answering passage and the
    named one come back in the index's own order, unmarked."""
    st = _indexed(tmp_path)
    try:
        monkeypatch.setattr(docindex, "prefer_named",
                            lambda store, question, rows: rows)
        hits = docanswer.passages(
            st, "in the kitchen notes, when does the engineer come")
        assert not any(h.get("other_file") for h in hits), hits
    finally:
        st.close()


def test_the_named_file_gets_its_own_look(tmp_path):
    """The review hold: with the boiler passage outranking the kitchen one at
    limit 1, the answer told him his own file says nothing about a question it
    answers. The named file is read before it is called silent."""
    st = _indexed(tmp_path)
    try:
        said = docanswer.said(docanswer.answer(
            st, "in kitchen.txt, what did the plumber charge", limit=1))
    finally:
        st.close()
    assert "says nothing" not in said, said
    assert "does not mention" not in said, said
    assert "kitchen.txt page 1" in said, said
    assert "1800" in said, said
