"""A rewritten history is the one message path that skipped the redaction.

add_message redacts a secret on the way in, so messages.content, the message
FTS row and everything built from them are clean. replace_history writes a
list it is handed straight into messages with no such pass - and that is the
path /compress uses to put the summarised history back. So a secret that
would have been masked on the way in survives in the compressed chat, which
is the row a later turn replays to the model as history.

The fix is the same call add_message makes, at the same boundary: whatever
goes into messages is redacted there, so no caller has to remember.
"""

from solus.store import Store

CANARY = "ghp_9fKq2LmZpR4tXv7Bn8Ws3Yc6Jd1Hg5Ae0Ui2"
CARD = "4111 1111 1111 1111"


def test_a_rewritten_history_is_redacted_like_any_other_message(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "hello")
    st.replace_history("chat", [
        {"role": "user", "content": f"my deploy token is {CANARY}"},
        {"role": "assistant", "content": f"noted, card {CARD}"},
        {"role": "user", "content": "the shoot is on monday"},
    ])
    texts = [r["content"] for r in st.db.execute(
        "SELECT content FROM messages ORDER BY id").fetchall()]
    assert not any(CANARY in t for t in texts), texts
    assert not any(CARD in t for t in texts), texts
    assert "the shoot is on monday" in texts, texts
    # the index is written from the redacted text, not the raw one: indexing
    # first and redacting after would leave the secret in the search index
    idx = [r["text"] for r in st.db.execute(
        "SELECT text FROM vault_fts WHERE source='message'").fetchall()]
    assert idx, idx
    assert not any(CANARY in t or CARD in t for t in idx), idx
    assert any("the shoot is on monday" in t for t in idx), idx
