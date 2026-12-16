"""A resumed session leaves the index agreeing with the messages.

resume_session moves an archived session back into the live chat: it deletes
the live rows, files them, and writes the archived rows in their place. It
does not touch vault_fts, so the ids it deleted keep their index rows and a
search goes on answering with a message that is no longer there - the same
defect replace_history had, on the other side of the same table. (A row that
comes back under its own origin_id is fine by luck; the row it displaced is
not.)
"""

from solus.store import Store


def _index_texts(st):
    return {r["ref"]: r["text"] for r in st.db.execute(
        "SELECT ref, text FROM vault_fts WHERE source='message'")}


def test_resuming_a_session_drops_the_rows_it_displaced(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("old", "user", "the balcony plant needs water")
    assert st.archive_session("old", key="s1")
    # /new: the archived session leaves the live table, its rows only in the
    # archive
    st.db.execute("DELETE FROM messages WHERE session='old'")
    st.db.commit()
    st.add_message("chat", "user", "call the bank about the loan")

    got = st.resume_session("s1", live="chat")
    assert got and got["ok"], got
    rows = st.db.execute("SELECT id, content FROM messages").fetchall()
    assert [r["content"] for r in rows] == ["the balcony plant needs water"], \
        [r["content"] for r in rows]

    idx = _index_texts(st)
    assert not any("call the bank" in t for t in idx.values()), idx
    assert str(rows[0]["id"]) in idx, (idx, rows[0]["id"])
    assert st.vault_fts_search("balcony"), "the resumed chat is not searchable"
    assert not st.vault_fts_search("bank"), "search still finds the deleted row"
