"""Deleting a side chat deletes its summary, not only the live copy of it.

APP_INTERFACE: "DELETE /v1/side?id=<id> -> {"ok": true, "id"}. Hard delete of
the thread, its messages and its summary." A rolled side chat keeps its
summary in kv and in summary_versions; the delete removed the messages and
the kv copy and left every saved version of the summary in the store.
"""

import tempfile

from solus.store import Store


def _rolled_side_chat(st):
    made = st.side_create("Rent agreement questions")
    sid = made["id"]
    sess = st.SIDE_PRE + sid
    st.add_message(sess, "user", "what should the notice period be")
    st.add_message(sess, "assistant", "one month, in writing")
    st.chat_summary_set("Side chat about the rent notice period.", 2, sess)
    return sid, sess


def _versions(st, sess):
    return st.db.execute(
        "SELECT count(*) FROM summary_versions WHERE session=?",
        (sess,)).fetchone()[0]


def test_delete_removes_the_saved_summary_versions():
    st = Store(tempfile.mkdtemp())
    sid, sess = _rolled_side_chat(st)
    assert _versions(st, sess) == 1
    assert st.side_delete(sid) is True
    assert _versions(st, sess) == 0


def test_delete_leaves_the_main_chat_summary_alone():
    st = Store(tempfile.mkdtemp())
    sid, _sess = _rolled_side_chat(st)
    st.chat_summary_set("Main chat summary.", 1, "chat")
    st.side_delete(sid)
    rows = st.db.execute("SELECT session FROM summary_versions").fetchall()
    assert [r[0] for r in rows] == ["chat"]
