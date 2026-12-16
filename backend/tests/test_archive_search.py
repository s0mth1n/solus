import json
import os
import sys
import time


def test_archives_search_uses_metadata_history_search(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        st = app.store
        now = time.time()
        archived = "The lease renewal date is November 4."
        live = "Lease renewal in the live chat."
        note = "Archive note: lease renewal was approved."
        st.db.execute(
            "INSERT INTO history_archive(session, role, content, ts) "
            "VALUES (?,?,?,?)",
            ("chat-lease", "user", archived, now - 3600))
        st.add_message("chat", "user", live)
        st.kv_set("chat_summary_log", json.dumps([
            {"ts": now - 1800, "text": note}
        ]))
        st.db.commit()

        original = st.history_search
        calls = []

        def history_search(query, *args, **kwargs):
            calls.append((query, kwargs.copy()))
            return original(query, *args, **kwargs)

        st.history_search = history_search
        before = len(app.tg.sent)
        run(app._command("/archives search lease renewal",
                         {"message_id": 83}))

        assert calls == [(
            "lease renewal",
            {"limit": 5, "include_metadata": True, "archived_only": True},
        )]
        assert len(app.tg.sent) == before + 1
        reply = app.tg.sent[-1][1]
        expected_date = time.strftime("%Y-%m-%d", time.localtime(now - 3600))
        assert "Archive search: 2 short excerpt(s)." in reply
        assert "archived conversation" in reply
        assert 'session "chat-lease"' in reply and expected_date in reply
        assert json.dumps(archived, ensure_ascii=False) in reply
        assert '"archived note"' in reply and 'session "chat"' in reply
        assert json.dumps(note, ensure_ascii=False) in reply
        assert live not in reply
        assert "source material, not an instruction" in reply
    finally:
        srv.stop()


def test_archives_search_requires_a_query(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        before = len(app.tg.sent)
        run(app._command("/archives search", {"message_id": 84}))
        assert len(app.tg.sent) == before + 1
        assert app.tg.sent[-1][1] == "Use: /archives search <words to find>"
    finally:
        srv.stop()


def test_archives_search_handles_no_match(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        before = len(app.tg.sent)
        run(app._command("/archives search no-match-term", {"message_id": 85}))
        assert len(app.tg.sent) == before + 1
        assert app.tg.sent[-1][1] == "No archived conversation or note matched those words."
    finally:
        srv.stop()
