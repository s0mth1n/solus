import os
import sys


def _seed_archive(st):
    st.add_message("chat", "user", "Original conversation, keep the plan.")
    st.add_message("chat", "assistant", "The plan is to take the early train.")
    source_ids = [r[0] for r in st.db.execute(
        "SELECT id FROM messages WHERE session='chat' ORDER BY id").fetchall()]
    assert st.archive_session("chat", key="chat-twice") == 2
    st.clear_session("chat")
    return source_ids


def test_resume_session_twice_is_idempotent(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from stick.store import Store

    st = Store(str(tmp_path))
    source_ids = _seed_archive(st)
    first = st.resume_session("chat-twice")
    assert first["resumed"]["message_count"] == 2
    rows_before = [tuple(r) for r in st.db.execute(
        "SELECT id, role, content FROM messages WHERE session='chat' "
        "ORDER BY id").fetchall()]
    assert [r[0] for r in rows_before] == source_ids

    second = st.resume_session("chat-twice")
    rows_after = [tuple(r) for r in st.db.execute(
        "SELECT id, role, content FROM messages WHERE session='chat' "
        "ORDER BY id").fetchall()]
    assert second["already_live"] is True
    assert rows_after == rows_before


def test_restore_command_records_honest_ack_without_duplicate_restore(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        source_ids = _seed_archive(app.store)
        run(app._command("/archives restore chat-twice",
                         {"message_id": 10}))
        before = [tuple(r) for r in app.store.db.execute(
            "SELECT id, role, content FROM messages WHERE session='chat' "
            "ORDER BY id").fetchall()]
        restored_before = [r for r in before if r[0] in source_ids]
        assert len(restored_before) == 2
        assert "Restored Original conversation" in app.tg.sent[-1][1]

        run(app._command("/archives restore chat-twice",
                         {"message_id": 11}))
        after = [tuple(r) for r in app.store.db.execute(
            "SELECT id, role, content FROM messages WHERE session='chat' "
            "ORDER BY id").fetchall()]
        assert after[:-1] == before
        assert len(after) == len(before) + 1
        assert [r for r in after if r[0] in source_ids] == restored_before
        assert after[-1][1] == "assistant"
        assert after[-1][2] == (
            "That conversation is already live, so I didn't restore it again.")
        assert app.tg.sent[-1][1] == after[-1][2]
    finally:
        srv.stop()


def test_restore_does_not_duplicate_when_archive_copy_still_exists(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from stick.store import Store

    st = Store(str(tmp_path))
    source_ids = _seed_archive(st)
    st.resume_session("chat-twice")
    # Simulate a duplicate archived copy left by an older restore path.
    for mid in source_ids:
        row = st.db.execute(
            "SELECT role, content, ts FROM messages WHERE id=?", (mid,)
        ).fetchone()
        st.db.execute(
            "INSERT INTO history_archive(session, role, content, ts, origin_id) "
            "VALUES ('chat-twice',?,?,?,?)",
            (row[0], row[1], row[2], mid))
    st.db.commit()

    result = st.resume_session("chat-twice")
    assert result["already_live"] is True
    assert st.db.execute(
        "SELECT COUNT(*) FROM messages WHERE session='chat'"
    ).fetchone()[0] == 2
