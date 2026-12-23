import os
import sys
import time


def test_archive_age_retention_is_visible_and_applied(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        st = app.store
        st.ARCHIVE_RETENTION_DAYS = 30
        now = time.time()
        old = now - 31 * 86400
        st.db.executemany(
            "INSERT INTO history_archive(session, role, content, ts) "
            "VALUES (?,?,?,?)",
            [("old-month", "user", "ZXQ_OLD_ARCHIVE", old),
             ("new-month", "user", "ZXQ_NEW_ARCHIVE", now)])
        st.db.commit()
        before = len(app.tg.sent)
        run(app._command("/archives", {"message_id": 1}))
        reply = app.tg.sent[-1][1]
        assert len(app.tg.sent) == before + 1
        assert "Archive policy: keep 30 days" in reply
        assert "oldest are removed first, newest kept" in reply

        result = st.prune()
        assert result["archive"] == 1
        assert st.db.execute(
            "SELECT COUNT(*) FROM history_archive WHERE "
            "instr(content, 'ZXQ_OLD_ARCHIVE') > 0").fetchone()[0] == 0
        assert st.db.execute(
            "SELECT COUNT(*) FROM history_archive WHERE "
            "instr(content, 'ZXQ_NEW_ARCHIVE') > 0").fetchone()[0] == 1
    finally:
        srv.stop()


def test_archive_cap_drops_oldest_and_keeps_newest(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from stick.store import Store

    st = Store(str(tmp_path))
    st.ARCHIVE_RETENTION_DAYS = 365
    st.ARCHIVE_MAX_UNPROTECTED_ROWS = 3
    now = time.time()
    st.db.executemany(
        "INSERT INTO history_archive(session, role, content, ts) "
        "VALUES (?,?,?,?)",
        [(f"chat-{i}", "user", f"ZXQ_ARCHIVE_{i}", now + i)
         for i in range(5)])
    st.db.commit()

    result = st.prune()

    kept = [r[0] for r in st.db.execute(
        "SELECT content FROM history_archive ORDER BY ts DESC, id DESC")]
    assert result["archive"] == 2
    assert kept == ["ZXQ_ARCHIVE_4", "ZXQ_ARCHIVE_3", "ZXQ_ARCHIVE_2"]


def test_archive_cap_does_not_trim_current_or_pinned_fact_sources(tmp_path):
    sys.path.insert(0, os.path.dirname(__file__))
    from stick.store import Store

    st = Store(str(tmp_path))
    st.ARCHIVE_RETENTION_DAYS = 365
    st.ARCHIVE_MAX_UNPROTECTED_ROWS = 2
    now = time.time()
    st.db.execute(
        "INSERT INTO history_archive(session, role, content, ts, origin_id) "
        "VALUES ('protected', 'user', 'ZXQ_CURRENT_ARCHIVE_FACT', ?, 77)",
        (now - 400 * 86400,))
    st.remember("fact", "ZXQ_CURRENT_ARCHIVE_FACT", trust="owner",
                source_message_id=77)
    st.db.executemany(
        "INSERT INTO history_archive(session, role, content, ts) "
        "VALUES (?,?,?,?)",
        [(f"chat-{i}", "user", f"ZXQ_UNPROTECTED_{i}", now + i)
         for i in range(3)])
    st.db.commit()

    result = st.prune()

    assert st.db.execute(
        "SELECT COUNT(*) FROM history_archive WHERE "
        "content='ZXQ_CURRENT_ARCHIVE_FACT'").fetchone()[0] == 1
    unprotected = st.db.execute(
        "SELECT COUNT(*) FROM history_archive WHERE origin_id IS NULL"
    ).fetchone()[0]
    assert result["archive"] == 1
    assert unprotected == 2
