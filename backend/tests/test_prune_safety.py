import json
import os
import sys
import time


def test_prune_preserves_pinned_and_current_fact_sources(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app

    app, srv = make_app(tmp_path, [])
    try:
        st = app.store
        old = time.time() - 400 * 86400
        facts = [
            ("I asked you to keep this: ZXQ_KEEP_PINNED_REFERENCE_741.",
             "ZXQ_KEEP_PINNED_REFERENCE_741"),
            ("This current fact is the only recorded source: "
             "ZXQ_CURRENT_REFERENCE_852.", "ZXQ_CURRENT_REFERENCE_852"),
        ]
        source_ids = []
        for message, fact in facts:
            st.add_message("chat", "user", message)
            mid = int(st.db.execute(
                "SELECT MAX(id) FROM messages WHERE session='chat'"
            ).fetchone()[0])
            st.db.execute("UPDATE messages SET ts=? WHERE id=?", (old, mid))
            st.remember("fact", fact, trust="owner", source_message_id=mid)
            source_ids.append(mid)
        pinned_id = int(st.db.execute(
            "SELECT id FROM memory WHERE text=?", (facts[0][1],)
        ).fetchone()[0])
        st.memory_pin(pinned_id, True)

        st.add_message("chat", "user", "ZXQ_PRUNE_CONTROL_963")
        control_id = int(st.db.execute(
            "SELECT MAX(id) FROM messages WHERE session='chat'"
        ).fetchone()[0])
        st.db.execute("UPDATE messages SET ts=? WHERE id=?", (old, control_id))
        upto = max(source_ids + [control_id])
        st.chat_summary_set("Old chat summary.", upto)
        st.archive_session("chat", key="chat-protected")

        before = [
            st.db.execute("SELECT COUNT(*) FROM messages WHERE instr(content, ?) > 0",
                          (token,)).fetchone()[0]
            for token in [x[1] for x in facts] + ["ZXQ_PRUNE_CONTROL_963"]
        ]
        assert before == [1, 1, 1]
        archived_before = st.db.execute(
            "SELECT COUNT(*) FROM history_archive WHERE session='chat-protected'"
        ).fetchone()[0]
        assert archived_before == 3

        result = st.prune(days=365)

        after_live = [
            st.db.execute("SELECT COUNT(*) FROM messages WHERE instr(content, ?) > 0",
                          (token,)).fetchone()[0]
            for token in [x[1] for x in facts] + ["ZXQ_PRUNE_CONTROL_963"]
        ]
        after_archive = [
            st.db.execute("SELECT COUNT(*) FROM history_archive WHERE "
                          "instr(content, ?) > 0", (token,)).fetchone()[0]
            for token in [x[1] for x in facts] + ["ZXQ_PRUNE_CONTROL_963"]
        ]
        assert after_live == [1, 1, 0]
        assert after_archive == [1, 1, 0]
        assert result["messages"] == 1
        assert result["archive"] == 1
        assert pinned_id in [r[0] for r in st.db.execute(
            "SELECT id FROM memory WHERE pinned=1")]
        assert len(st.recall("ZXQ_CURRENT_REFERENCE_852", limit=5)) >= 1
    finally:
        srv.stop()


def test_prune_keeps_uncheckpointed_messages_but_ages_out_legacy_archives(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app

    app, srv = make_app(tmp_path, [])
    try:
        st = app.store
        old = time.time() - 400 * 86400
        st.add_message("chat", "user", "ZXQ_UNCHECKPOINTED_FACT_174")
        mid = int(st.db.execute(
            "SELECT MAX(id) FROM messages WHERE session='chat'"
        ).fetchone()[0])
        st.db.execute("UPDATE messages SET ts=? WHERE id=?", (old, mid))
        st.db.execute(
            "INSERT INTO history_archive(session, role, content, ts) "
            "VALUES (?,?,?,?)",
            ("legacy", "user", "ZXQ_LEGACY_ARCHIVE_285", old))
        st.db.commit()

        result = st.prune(days=365)

        assert result["messages"] == 0
        assert result["archive"] == 1
        assert st.db.execute("SELECT COUNT(*) FROM messages WHERE "
                             "instr(content, 'ZXQ_UNCHECKPOINTED_FACT_174') > 0"
                             ).fetchone()[0] == 1
        assert st.db.execute("SELECT COUNT(*) FROM history_archive WHERE "
                             "instr(content, 'ZXQ_LEGACY_ARCHIVE_285') > 0"
                             ).fetchone()[0] == 0
    finally:
        srv.stop()


def test_the_report_counts_the_rows_that_actually_survived(tmp_path):
    """The rule: the retention report names what it kept and why, and its
    numbers are the rows that are still there - not a constant, and not a
    count that can disagree with the store. A survivor with no reason in the
    report would be worse than no report, so both reasons are asserted
    against the surviving rows themselves."""
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        st = app.store
        old = time.time() - 400 * 86400

        st.add_message("chat", "user", "ZXQ_REPORT_FACT_SOURCE_551")
        src_id = int(st.db.execute(
            "SELECT MAX(id) FROM messages WHERE session='chat'").fetchone()[0])
        st.db.execute("UPDATE messages SET ts=? WHERE id=?", (old, src_id))
        st.remember("fact", "ZXQ_REPORT_FACT_SOURCE_551", trust="owner",
                    source_message_id=src_id)

        # covered by the summary and no fact needs it: the one row that goes
        st.add_message("chat", "user", "ZXQ_REPORT_DELETED_662")
        gone_id = int(st.db.execute(
            "SELECT MAX(id) FROM messages WHERE session='chat'").fetchone()[0])
        st.db.execute("UPDATE messages SET ts=? WHERE id=?", (old, gone_id))

        # past the summary's high-water mark, so nothing has summarised it:
        # kept because it may be the only copy of what was said
        st.add_message("chat", "user", "ZXQ_REPORT_UNCOVERED_773")
        uncovered_id = int(st.db.execute(
            "SELECT MAX(id) FROM messages WHERE session='chat'").fetchone()[0])
        st.db.execute("UPDATE messages SET ts=? WHERE id=?", (old, uncovered_id))
        st.db.commit()
        st.chat_summary_set("Old chat summary.", gone_id)

        result = st.prune(days=365)

        live_ids = {int(r[0]) for r in st.db.execute(
            "SELECT id FROM messages WHERE session='chat'")}
        assert src_id in live_ids and uncovered_id in live_ids
        assert gone_id not in live_ids

        surviving_fact_sources = {int(r[0]) for r in st.db.execute(
            "SELECT source_message_id FROM memory WHERE source_message_id "
            "IS NOT NULL AND (superseded_by IS NULL OR pinned=1)")}
        assert result["kept_current_fact_sources"] == len(
            surviving_fact_sources & live_ids)
        assert result["kept_uncheckpointed_messages"] == 1
        assert result["messages"] == 1
        assert json.loads(st.kv_get("last_prune_report")) == result

        run(app._command("/prune-report", {}))
        rendered = repr(app.tg.sent)
        assert "kept" in rendered.lower()
        assert "fact-source" in rendered
        assert "no summary" in rendered
        assert "removed 1 eligible old message" in rendered
    finally:
        srv.stop()
