"""What he typed is text, not query syntax.

FTS5 has its own language: a hyphen is NOT, OR and NOT are operators, `*` is a
prefix wildcard, a quote starts a phrase. He does not know that. Measured on a
real store before this: recall("41-17-22") returned nothing and so did
recall("41 17 22"), while the fact was in the table - a confident empty answer,
which is indistinguishable from a fact never stored. The second half of that
was the tokenizer dropping every word of two characters or fewer, so a code was
unsearchable.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import ftsquery
from solus.store import Store


def test_a_hyphenated_code_is_a_word_not_an_operator():
    q = ftsquery.query("41-17-22")
    assert q == '"41" OR "17" OR "22"', q
    assert "NOT" not in q


def test_the_operators_he_types_are_text():
    for text in ("safe OR combination", "safe NOT combination",
                 "safe AND combination", "NEAR safe", "safe*", '"safe"',
                 "combination?", "text:safe", "(safe)", "^safe"):
        q = ftsquery.query(text)
        assert q, text
        # every term is quoted, so nothing in it can act as syntax
        for part in q.split(" OR "):
            assert part.startswith('"') and part.endswith('"'), (text, q)


def test_a_short_number_survives_and_short_noise_does_not():
    assert ftsquery.terms("41") == ["41"]
    assert ftsquery.terms("id 42 please") == ["id", "42", "please"]
    # filler is the caller's business: this module does not carry a stopword
    # list, so "of" survives here and recall's own filter drops it
    assert ftsquery.terms("a of to") == ["of", "to"]
    assert ftsquery.terms("a i") == []


def test_nothing_to_search_for_is_an_empty_query_not_a_query_for_nothing():
    assert ftsquery.query("") == ""
    assert ftsquery.query("   ") == ""
    assert ftsquery.query("a i") == ""


def test_a_quote_inside_a_term_cannot_break_out():
    q = ftsquery.query('he said "safe" loudly')
    assert q.count('"') % 2 == 0, q
    assert q == '"he" OR "said" OR "safe" OR "loudly"', q


def test_recall_finds_a_fact_by_the_code_he_typed(tmp_path):
    """The defect this was built for, through the product path."""
    st = Store(str(tmp_path))
    try:
        st.remember("fact", "the safe combination is 41-17-22")
        assert st.recall("41-17-22"), "a code he stored is unsearchable"
        assert st.recall("41 17 22"), "the same code, spaced, is unsearchable"
        assert st.recall("what did I say about 41-17-22"), (
            "the question form is unsearchable")
        # and the ordinary case still works
        assert st.recall("safe combination")
        # a word that is not there still finds nothing: no false positives
        assert not st.recall("bicycle")
    finally:
        st.close()


def test_recall_is_not_fooled_by_an_operator_he_typed(tmp_path):
    st = Store(str(tmp_path))
    try:
        st.remember("fact", "the spare key is under the violet orchid")
        # "NOT" typed as a word must not turn the query into an exclusion
        got = st.recall("violet NOT orchid")
        assert got, "a NOT in his sentence emptied the search"
        got2 = st.recall("violet OR bicycle")
        assert got2, "an OR in his sentence emptied the search"
    finally:
        st.close()
