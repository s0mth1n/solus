import json
import time


def test_history_search_metadata_uses_shared_policy(tmp_path):
    import os
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app

    app, srv = make_app(tmp_path, [])
    try:
        st = app.store
        now = time.time()
        archived = "Lease renewal was discussed: " + "detail " * 80
        st.db.execute(
            "INSERT INTO history_archive(session, role, content, ts) "
            "VALUES (?,?,?,?)",
            ("chat-lease", "user", archived, now - 86400))
        st.db.execute(
            "INSERT INTO messages(session, role, content, ts) "
            "VALUES (?,?,?,?)",
            ("chat", "user", "Lease renewal in the live chat", now))
        st.db.execute(
            "INSERT INTO history_archive(session, role, content, ts) "
            "VALUES (?,?,?,?)",
            ("chat-old", "user", "expired phrase in old archive",
             now - 400 * 86400))
        st.kv_set("chat_summary_log", json.dumps([
            {"ts": now - 3600, "text": "Archive note: lease renewal approved."}
        ]))
        st.db.commit()

        hits = st.history_search("lease renewal", limit=5,
                                 include_metadata=True, archived_only=True)
        conversation = next(h for h in hits
                            if h["source"] == "archived conversation")
        note = next(h for h in hits if h["source"] == "archived note")
        assert conversation["session"] == "chat-lease"
        assert conversation["role"] == "user"
        assert len(conversation["quote"]) <= 300
        assert conversation["quote"] == archived[:300]
        assert note["session"] == "chat"
        assert "lease renewal approved" in note["quote"]
        assert not any(h.get("session") == "chat" and
                       h["source"] == "live conversation" for h in hits)
        assert st.history_search("expired phrase", limit=5,
                                 include_metadata=True,
                                 archived_only=True) == []

        # Existing callers keep the original string return contract and
        # search live rows through the same history_search policy.
        existing = st.history_search("lease renewal", limit=5)
        assert existing and all(isinstance(hit, str) for hit in existing)
        assert any("Lease renewal in the live chat" in hit
                   for hit in existing)
    finally:
        srv.stop()
