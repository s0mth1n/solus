"""The archives command: its search path, and the zone its dates print in.

A reply's date is HIS zone's (`cfg.timezone`, default Asia/Calcutta), through
`app._local_now` in the `stamp` the reply is built with (solus/tools.py). A
test that builds its own expectation from the process clock is asking a
different question: on a UTC runner the two agree only while UTC and IST are on
the same calendar day, so the old expectation here red for five and a half
hours every day (#395). Every date below is derived from the app's own clock,
and the zone is pinned explicitly rather than inherited from the box.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

# 03:30Z on 21 Dec 2026 is 22:30 on the 20th in New York and 09:00 on the 21st
# in IST: three zones, two dates, so a date taken from the wrong clock shows.
TWO_DATE_INSTANT = datetime(2026, 12, 21, 3, 30, tzinfo=timezone.utc).timestamp()


def _seed_archived_lease(app, when):
    """One archived line, at a known instant, and nothing else to find."""
    app.store.db.execute(
        "INSERT INTO history_archive(session, role, content, ts) "
        "VALUES (?,?,?,?)",
        ("chat-lease", "user", "The lease renewal was approved.", when))
    app.store.db.commit()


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
        # the reply's date is his zone's, so the expectation comes from the
        # same clock the reply uses; the process clock is a different day from
        # his for five and a half hours every night on a UTC runner (#395)
        expected_date = app._local_now(now - 3600).strftime("%Y-%m-%d")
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


def test_the_archive_date_is_his_zone_not_the_runners(tmp_path):
    """The reply prints the date in the configured zone, not the runner's.

    `cfg.timezone` is pinned to a zone whose date differs from the instant's
    UTC date, so an expectation taken from the process clock reds here on any
    box that is not on New York time - and a reply that ignored the config
    reds here on every box (#395).
    """
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.timezone = "America/New_York"
        _seed_archived_lease(app, TWO_DATE_INSTANT)
        run(app._command("/archives search lease renewal",
                         {"message_id": 86}))
        reply = app.tg.sent[-1][1]
        his_date = app._local_now(TWO_DATE_INSTANT).strftime("%Y-%m-%d")
        utc_date = datetime.fromtimestamp(TWO_DATE_INSTANT,
                                          timezone.utc).strftime("%Y-%m-%d")
        assert (his_date, utc_date) == ("2026-12-20", "2026-12-21")
        assert 'session "chat-lease"' in reply and his_date in reply
        assert utc_date not in reply
    finally:
        srv.stop()


def test_a_reply_date_follows_his_configured_zone(tmp_path):
    """The same archived line prints a different date under a different zone.

    One store, two configured zones, two dates: the reply's date follows
    `cfg.timezone`. A `_local_now` that ignored the config would print the
    box's date under both, which is the product question #395 turns on.
    """
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [])
    try:
        _seed_archived_lease(app, TWO_DATE_INSTANT)

        def reply_under(zone, message_id):
            app.cfg.timezone = zone
            run(app._command("/archives search lease renewal",
                             {"message_id": message_id}))
            return app.tg.sent[-1][1]

        ist_reply = reply_under("Asia/Calcutta", 87)
        ny_reply = reply_under("America/New_York", 88)
        assert "2026-12-21" in ist_reply and "2026-12-20" not in ist_reply
        assert "2026-12-20" in ny_reply and "2026-12-21" not in ny_reply
    finally:
        srv.stop()
