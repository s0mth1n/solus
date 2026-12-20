"""A question that is only a number finds its passage (#117, 12-19).

THE DEFECT, measured on main 72e472dc. docanswer.fts_query() is built from
words(), and words() keeps [A-Za-z], so a digit never reaches the FTS query:

    docanswer.fts_query("what about invoice 4471")  ->  '"invoice"'
    docanswer.passages(store, "4471")               ->  []          (0 rows)
    store.search_documents("4471", limit=5)         ->  1 row

The index holds the row; the question cannot ask for it. Two things follow.
/docs says "Nothing in the files" about a file that has the row, and a claim
whose only distinctive token is a number is retrieved by its words alone,
which can bring back the wrong passage and then refuse a true sentence.

THE FIX. The question's own figures join the FTS query as quoted terms beside
the words, read by figures.figures() so a figure is a value and written back
the way it appears ("4471", "412.50", "1,299"). A figure is a term only when
it is distinctive enough to be one: three or more digits, and never a bare
year - a year matches every file that mentions it. A year inside a question
that has other words is kept, because there "invoice 2026" is a question about
one invoice and the year is part of which one.

WHAT THIS DOES NOT DO: it does not make a number mean anything. "2026" inside
a question with words still matches any passage carrying 2026, and the
ranking, not this, decides what comes first.
"""
import os

from solus import docanswer, docindex
from solus.store import Store


def _file(tmp_path, name, text):
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def _index(st, tmp_path, name, text):
    return docindex.index_document(st, _file(tmp_path, name, text), name)


def _two_invoices(tmp_path):
    """Two invoices that differ in nothing but their numbers.

    Indexed in this order on purpose: with the figures out of the query both
    files match "invoice" equally, the tiebreak is the chunk id, and so the
    first one indexed is the first one returned - the wrong file, every time.
    """
    st = Store(str(tmp_path))
    _index(st, tmp_path, "b.txt",
           "Invoice 5512 for the freight total of 8800 rupees.")
    _index(st, tmp_path, "a.txt",
           "Invoice 4471 for the freight total of 4291 rupees.")
    return st


def test_a_question_that_is_only_a_number_finds_the_passage(tmp_path):
    """The defect in its plainest form: the number is the whole question."""
    st = _two_invoices(tmp_path)
    try:
        hits = docanswer.passages(st, "4471")
    finally:
        st.close()
    assert hits, "the index holds 4471 and the question asking for it found nothing"
    assert "4471" in hits[0]["text"], hits


def test_the_number_is_what_picks_the_file(tmp_path):
    """"what about invoice 4471": the words match both invoices, the number
    is the only thing that names one of them."""
    st = _two_invoices(tmp_path)
    try:
        hits = docanswer.passages(st, "what about invoice 4471")
    finally:
        st.close()
    assert hits, hits
    assert "4471" in hits[0]["text"], hits


def test_a_currency_figure_is_searched_as_its_number(tmp_path):
    """£412.50 is the figure 412.50, and that is what the index is asked."""
    st = Store(str(tmp_path))
    try:
        _index(st, tmp_path, "boiler.txt",
               "Boiler service record. The invoice total was 412.50 pounds. "
               "The engineer is called Dev.")
        _index(st, tmp_path, "taps.txt",
               "The kitchen tap quote was 1800 rupees from the plumber.")
        hits = docanswer.passages(st, "412.50")
    finally:
        st.close()
    assert hits, hits
    assert "412.50" in hits[0]["text"], hits


def test_a_year_inside_a_question_with_words_is_still_a_term(tmp_path):
    """The edge: "invoice 2026" is a question about one invoice, and the year
    is part of which one. Only a question that is ONLY a year drops it."""
    st = Store(str(tmp_path))
    try:
        _index(st, tmp_path, "x.txt",
               "Invoice 3311 for the freight total of 700 rupees.")
        _index(st, tmp_path, "y.txt",
               "Invoice 2026 for the freight total of 900 rupees.")
        hits = docanswer.passages(st, "invoice 2026")
    finally:
        st.close()
    assert hits, hits
    assert "2026" in hits[0]["text"], hits


def test_a_question_that_is_only_a_year_does_not_drag_in_every_file(tmp_path):
    """The other direction: a bare year is in every file that mentions it, so
    it is not a retrieval term, and a question of nothing else asks nothing."""
    st = Store(str(tmp_path))
    try:
        _index(st, tmp_path, "p.txt", "The 2026 budget was approved in March.")
        _index(st, tmp_path, "q.txt", "The 2026 budget was rejected in April.")
        assert docanswer.fts_query("2026") == "", docanswer.fts_query("2026")
        hits = docanswer.passages(st, "2026")
    finally:
        st.close()
    assert hits == [], hits
