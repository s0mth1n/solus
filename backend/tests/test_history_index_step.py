"""The message index keeps step with a rewritten history.

vault_fts is derived: the message row is the truth and the index is a
lookup. add_message keeps them in step; replace_history, which /compress
uses to put a summarised history back, deleted the rows and wrote new ones
without touching the index. So after a compression the index still held
messages that no longer existed and missed the ones that did - a search that
answers with something it does not have.

Two halves, pinned separately on purpose: a fix that only deletes leaves the
new message unsearchable, and a fix that only inserts leaves the old one
findable.
"""

from solus.store import Store


def _index_texts(st):
    return [r["text"] for r in st.db.execute(
        "SELECT text FROM vault_fts WHERE source='message' ORDER BY ref")]


def test_the_index_forgets_what_a_rewrite_removed(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "the balcony plant needs water")
    st.add_message("chat", "user", "call the bank about the loan")
    assert len(_index_texts(st)) == 2, _index_texts(st)

    st.replace_history("chat", [{"role": "user",
                                 "content": "the balcony plant needs water"}])
    texts = _index_texts(st)
    assert not any("call the bank" in t for t in texts), texts
    assert len(texts) == 1, texts


def test_the_index_holds_what_a_rewrite_wrote(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "hello")
    st.replace_history("chat", [
        {"role": "user", "content": "the tablecraft shoot is on monday"},
        {"role": "assistant", "content": "noted for monday"},
    ])
    texts = _index_texts(st)
    assert any("tablecraft shoot" in t for t in texts), texts
    assert any("noted for monday" in t for t in texts), texts
    hits = st.vault_fts_search("tablecraft")
    assert hits, hits
