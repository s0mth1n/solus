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


def test_a_vector_of_the_wrong_width_is_refused_at_the_write(tmp_path):
    """A width the read cannot use must not be written: 2-number vectors in a
    64-dim store are skipped by every search, so the index would look built
    and answer nothing."""
    st = _store(tmp_path)
    docindex.index_document(st, _file(tmp_path), "lease.txt")
    index.index_chunks(st, embed=syn_embed, model="wide")   # 64 numbers
    docindex.index_document(st, _file(tmp_path, "rules.txt",
                                      "Late payment carries a fee."),
                            "rules.txt")        # one chunk with no vector yet
    with pytest.raises(ValueError) as e:
        index.index_chunks(st, embed=lambda texts: [[1.0, 0.0] for _ in texts],
                           model="wide")
    assert "2" in str(e.value) and "64" in str(e.value), str(e.value)


def test_an_embedder_that_returns_the_wrong_number_of_vectors_is_refused(
        tmp_path):
    st = _store(tmp_path)
    docindex.index_document(st, _file(tmp_path), "lease.txt")
    with pytest.raises(ValueError):
        index.index_chunks(st, embed=lambda texts: [])


def test_the_shipped_default_is_lexical_and_says_so(tmp_path):
    """No model, no network: it matches a typo the porter tokenizer misses, and
    it ranks a synonym far below that near-miss rather than refusing it (with
    one chunk in the index, top-k returns the nearest whatever its score). The
    model label is what stops a reader mistaking it for a semantic embedder."""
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


# ---- the flag: off by default, one seam ----

def _cfg(tmp_path, name=""):
    cfg = make_cfg(tmp_path, [])
    cfg.doc_vectors_embedder = name
    return cfg


def test_the_flag_off_gives_exactly_todays_answer(tmp_path):
    st, _ = _index(tmp_path)
    cfg = _cfg(tmp_path)
    for q in ("inspection", "refund", "nothingatall"):
        assert index.retrieve(st, cfg, q, k=4) == \
            st.search_documents(q, limit=4), q


def test_a_configured_embedder_routes_to_hybrid(tmp_path, monkeypatch):
    st, _ = _index(tmp_path)
    monkeypatch.setitem(index.EMBEDDERS, "test-syn", syn_embed)
    cfg = _cfg(tmp_path, "test-syn")
    hits = index.retrieve(st, cfg, "money back", k=4)
    assert hits, "the configured embedder did not reach the vector half"
    assert hits[0]["page"] == 1
    assert "refunded within fourteen days" in hits[0]["text"]
    # the word index alone cannot do this, which is why the route matters
    assert st.search_documents("money back", limit=4) == []


def test_a_configured_name_this_build_does_not_have_says_so(tmp_path):
    st, _ = _index(tmp_path)
    cfg = _cfg(tmp_path, "some-provider-embedding")
    assert index.retrieve(st, cfg, "inspection", k=4) == \
        st.search_documents("inspection", limit=4)
    assert "no embedder by that name" in index.status(cfg)
    assert "not configured" in index.status(_cfg(tmp_path))


def test_docs_answers_from_the_seam_and_says_when_vectors_are_off(tmp_path):
    from test_core import make_app

    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    try:
        docindex.index_document(app.store, _file(tmp_path), "lease.txt")
        out = app._docs_text("inspection")
        assert "lease.txt page 1" in out, out
        assert "not configured" in app._docs_text("vectors")
        app.cfg.doc_vectors_embedder = "test-syn"
        index.EMBEDDERS["test-syn"] = syn_embed
        try:
            index.index_chunks(app.store, embed=syn_embed, model="test-syn")
            said = app._docs_text("money back")
            assert "lease.txt page 1" in said, said
        finally:
            index.EMBEDDERS.pop("test-syn", None)
    finally:
        srv.stop()
