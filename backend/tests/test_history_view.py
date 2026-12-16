import os
import sys
import time


def _archive_chat(st, key, title, ts):
    st.add_message("chat", "user", title)
    mid = int(st.db.execute(
        "SELECT MAX(id) FROM messages WHERE session='chat'").fetchone()[0])
    st.db.execute("UPDATE messages SET ts=? WHERE id=?", (ts, mid))
    st.add_message("chat", "assistant", "I kept the note.")
    mid = int(st.db.execute(
        "SELECT MAX(id) FROM messages WHERE session='chat'").fetchone()[0])
    st.db.execute("UPDATE messages SET ts=? WHERE id=?", (ts + 1, mid))
    st.db.commit()
    assert st.archive_session("chat", key=key) == 2
    st.clear_session("chat")


def test_archives_lists_and_restores_only_selected_session(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        base = time.mktime((2025, 11, 12, 9, 0, 0, 0, 0, -1))
        _archive_chat(app.store, "chat-lease", "The lease notice is due on November 4.", base)
        _archive_chat(app.store, "chat-osaka", "Separate Osaka trip plan.", base + 86400)

        before = len(app.tg.sent)
        run(app._command("/archives", {"message_id": 77}))
        listing = app.tg.sent[-1][1]
        assert len(app.tg.sent) == before + 1
        assert "Archived conversations (2), page 1/1" in listing
        assert "The lease notice is due on November 4" in listing
        assert "chat-lease" in listing and "2025-11-12" in listing
        assert "/archives restore chat-lease" in listing

        before = len(app.tg.sent)
        async def restore():
            task = __import__("asyncio").current_task()
            app._front_tasks.add(task)
            try:
                await app._command("/archives restore chat-lease",
                                   {"message_id": 78})
            finally:
                app._front_tasks.discard(task)
        run(restore())
        reply = app.tg.sent[-1][1]
        assert len(app.tg.sent) == before + 1
        assert "Restored The lease notice is due on November 4" in reply
        assert "2 messages" in reply and "2025-11-12" in reply
        assert "I kept the note" in "\n".join(
            r[1] for r in app.store.history("chat", 10))
        assert app.store.db.execute(
            "SELECT COUNT(*) FROM history_archive WHERE session='chat-osaka'"
        ).fetchone()[0] == 2
        again = app.store.resume_session("chat-lease")
        assert again["already_live"] is True
    finally:
        srv.stop()


def test_archives_paginates_one_message_per_page(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        now = time.time()
        for i in range(13):
            _archive_chat(app.store, f"chat-{i:03d}", f"Archived subject {i}",
                          now + i * 2)
        before = len(app.tg.sent)
        run(app._command("/archives", {"message_id": 1}))
        first = app.tg.sent[-1][1]
        assert len(app.tg.sent) == before + 1
        assert "page 1/2" in first and "Next page: /archives 2" in first
        assert first.count("Restore: /archives restore") == 12

        before = len(app.tg.sent)
        run(app._command("/archives 2", {"message_id": 2}))
        second = app.tg.sent[-1][1]
        assert len(app.tg.sent) == before + 1
        assert "page 2/2" in second and "Previous page: /archives 1" in second
        assert second.count("Restore: /archives restore") == 1
    finally:
        srv.stop()
