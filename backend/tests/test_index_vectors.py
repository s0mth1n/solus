"""The vector half of the document index (row 78's residual).

The FTS half exists: docindex chunks a file with its page, store.index_chunks
writes document_chunks and document_fts, and a query finds a passage by word.
What it could not do is find a passage that shares no word with the question,
which is the row's own words for what is missing.

The embedder is the seam. These tests inject a small synonym-aware one so the
plumbing is proven without pretending his box has a model on it, and one test
holds the shipped local default to what it actually is: a spelling and stem
match, labelled lexical.
"""
import os

import pytest

from solus import docindex, index
from test_core import make_cfg
from solus.store import Store

PAGE = ("The deposit is refunded within fourteen days of the inspection. "
        "Nothing is withheld for normal wear.")


def _store(tmp_path):
    cfg = make_cfg(tmp_path, [])
    return Store(cfg.data_dir)


def _file(tmp_path, name="lease.txt", text=PAGE):
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


SYNONYMS = {"money": ("deposit", "refund", "refunded", "cash"),
            "back": ("refund", "refunded", "return", "back"),
            "cash": ("deposit", "refund", "refunded")}


def syn_embed(texts):
    """A stand-in for a semantic model: a word is also its synonyms, so a
    question about "money back" lands on a passage about a refund without
    sharing a single word with it."""
    out = []
    for text in texts:
        vec = [0.0] * 64
        words = set(text.lower().replace(".", " ").split())
        expanded = set(words)
        for w in words:
            expanded.update(SYNONYMS.get(w, ()))
        for w in expanded:
            vec[index._stable_hash(w) % 64] += 1.0
        n = sum(v * v for v in vec) ** 0.5 or 1.0
        out.append([v / n for v in vec])
    return out


def _index(tmp_path, embed=syn_embed, model="test-syn"):
    st = _store(tmp_path)
    docindex.index_document(st, _file(tmp_path), "lease.txt")
    out = index.index_chunks(st, embed=embed, model=model)
    return st, out


def test_the_fts_half_misses_a_question_with_no_shared_word(tmp_path):
    st, _ = _index(tmp_path)
    assert st.search_documents("money back") == []


def test_the_vector_half_finds_it_and_cites_the_page(tmp_path):
    st, out = _index(tmp_path)
    assert out["indexed"] >= 1, out
    hits = index.search(st, "money back", embed=syn_embed, k=3,
                        model="test-syn")
    assert hits, "the vector half found nothing"
    top = hits[0]
    assert "refunded within fourteen days" in top["text"]
    assert top["page"] == 1
    assert docindex.cite(top).startswith("lease.txt page 1:")


def test_hybrid_returns_the_passage_once_with_its_page(tmp_path):
    st, _ = _index(tmp_path)
    hits = index.hybrid(st, "money back", embed=syn_embed, k=5,
                        model="test-syn")
    assert hits, "hybrid found nothing"
    assert len({(h["document"], h["page"], h["text"]) for h in hits}) == len(hits)
    assert hits[0]["page"] == 1
    assert hits[0]["how"] == "vector"


def test_a_word_the_fts_half_knows_is_found_by_both(tmp_path):
    st, _ = _index(tmp_path)
    hits = index.hybrid(st, "inspection", embed=syn_embed, k=5,
                        model="test-syn")
    assert hits and hits[0]["how"] == "fts+vector", hits[0]


def test_indexing_is_incremental(tmp_path):
    st, first = _index(tmp_path)
    again = index.index_chunks(st, embed=syn_embed, model="test-syn")
    assert again["indexed"] == 0, again
    docindex.index_document(st, _file(tmp_path, "rules.txt",
                                      "Late payment carries a fee."),
                            "rules.txt")
    third = index.index_chunks(st, embed=syn_embed, model="test-syn")
    assert third["indexed"] == first["indexed"], (first, third)


def test_an_embedder_that_returns_the_wrong_number_of_vectors_is_refused(
        tmp_path):
    st = _store(tmp_path)
    docindex.index_document(st, _file(tmp_path), "lease.txt")
    with pytest.raises(ValueError):
        index.index_chunks(st, embed=lambda texts: [])


def test_the_shipped_default_is_lexical_and_says_so(tmp_path):
    """No model, no network: it matches a typo the porter tokenizer misses,
    and it does not match a synonym. Both halves are asserted so nobody
    mistakes it for the semantic embedder the row is really asking for."""
    st = _store(tmp_path)
    docindex.index_document(st, _file(tmp_path), "lease.txt")
    index.index_chunks(st)                       # the shipped default
    typo = index.search(st, "depost refund", k=3)
    assert typo and "refunded within fourteen days" in typo[0]["text"], typo
    assert st.search_documents("depost") == []   # FTS cannot
    # and a synonym: hashing is lexical, so at most it is a weak collision
    # match, never the semantic hit the injected embedder gives
    syn = index.search(st, "money back", k=3)
    assert not syn or syn[0]["score"] < typo[0]["score"], (syn, typo)
