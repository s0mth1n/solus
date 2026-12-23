"""The embedder seam: a named embedder changes the answer, and its absence
does not break the question.

Row 78's residual was a vector half nobody could switch on: the local default
is lexical, so a question that shares no word with the passage still misses.
A named provider-backed embedder now sits behind index.EMBEDDERS. These tests
hold the two properties that matter - the answer changes when one is named,
and the word index answers exactly as before when it cannot run - and they do
it without a network or a key.
"""
import os

import pytest

from stick import docindex, index
from test_core import make_cfg
from stick.store import Store

# the passage shares no word with the question below
REFUND = ("The deposit is refunded within fourteen days of the inspection. "
          "Nothing is withheld for normal wear.")
OTHER = ("The landlord may enter with 24 hours notice to inspect the boiler "
         "and the smoke alarms.")

SYNONYMS = {"money": ("deposit", "refund", "refunded", "cash"),
            "back": ("refund", "refunded", "return", "back")}


def _syn_embed(texts):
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


def _store_with_two_chunks(tmp_path):
    cfg = make_cfg(tmp_path, [])
    store = Store(cfg.data_dir)
    for name, text in (("lease.txt", REFUND), ("entry.txt", OTHER)):
        p = os.path.join(str(tmp_path), name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        docindex.index_document(store, p, name)
    index.index_chunks(store, embed=_syn_embed, model="test-syn")
    return cfg, store


def _top(store, cfg, query):
    hits = index.retrieve(store, cfg, query, k=3)
    return [h.get("document") for h in hits], hits


def test_a_named_embedder_changes_the_answer(tmp_path):
    """The whole point of the seam: the passage that shares no word with the
    question comes back first when a semantic embedder is named."""
    cfg, store = _store_with_two_chunks(tmp_path)
    cfg.doc_vectors_embedder = "test-syn"
    index.EMBEDDERS["test-syn"] = _syn_embed
    try:
        docs, hits = _top(store, cfg, "money back")
        assert docs and "lease.txt" in docs[0], (docs, hits)
        # and the word index alone does not find it at all: that is the miss
        # this half exists for
        word_only = [h.get("document")
                     for h in store.search_documents("money back", limit=3)]
        assert "lease.txt" not in word_only, word_only
    finally:
        index.EMBEDDERS.pop("test-syn", None)


def test_deleting_the_embedder_changes_the_answer_back(tmp_path):
    """The test that reds if the registration is removed: with the name
    configured but no embedder by it, the answer falls back to the word
    index - which is the miss."""
    cfg, store = _store_with_two_chunks(tmp_path)
    cfg.doc_vectors_embedder = "test-syn"
    index.EMBEDDERS["test-syn"] = _syn_embed
    try:
        docs, _hits = _top(store, cfg, "money back")
        assert docs and "lease.txt" in docs[0], docs
        # now take the registration away: the answer must change back to the
        # word index's, which is the miss
        index.EMBEDDERS.pop("test-syn")
        docs2, _h2 = _top(store, cfg, "money back")
        assert docs2 != docs, (docs, docs2)
        assert "lease.txt" not in docs2, docs2
    finally:
        index.EMBEDDERS.pop("test-syn", None)


def test_no_key_means_the_word_index_unchanged(tmp_path, monkeypatch):
    """The provider-backed embedder with no key is not an error: the question
    is answered exactly as it was before the seam existed."""
    monkeypatch.delenv(index.EMBED_KEY_ENV, raising=False)
    cfg, store = _store_with_two_chunks(tmp_path)
    cfg.doc_vectors_embedder = "gemini-text-embedding-004"
    got = index.retrieve(store, cfg, "inspection", k=3)
    want = store.search_documents("inspection", limit=3)
    assert [h.get("document") for h in got] == [h.get("document")
                                                for h in want]
    assert index.EMBED_KEY_ENV in index.status(cfg)


def test_the_provider_embedder_says_it_has_no_key(monkeypatch):
    monkeypatch.delenv(index.EMBED_KEY_ENV, raising=False)
    with pytest.raises(index.EmbedderUnavailable):
        index.gemini_embedder(["anything"])
