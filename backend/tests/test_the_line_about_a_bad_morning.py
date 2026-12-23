"""The line he reads on a bad morning must not misstate his own box.

_say_why_it_restarted counts the restarts in the last day and puts the streak
in the line: "the first time" and "five times" are different mornings. The
count comes from a kv write, and a lost one does not lose the line - it makes
the line say the wrong thing about his box. That is the one message he reads
when something has gone wrong, so the write answers and a lost one is named.

The suppression stamp is the other half, and it falls the other way: a lost
stamp explains the restart again on the next boot, which is a duplicate rather
than silence about why the box went down.
"""
import time

from stick.store import StoreOrphaned
from test_core import make_app, run


def test_a_lost_restart_history_is_named(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key == "restart_ts":
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        # the caller passes the GAP now, not a pulse: one validated value, one unit (#297)
        run(app._say_why_it_restarted("killed", 30.0))
        assert "restart_history_lost" in traced, traced
    finally:
        srv.stop()


def test_the_restart_line_still_goes_out_when_the_history_was_lost(tmp_path):
    """The line is what he needs; a lost count makes it vaguer, not absent."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        real_set = app.store.kv_set

        def refuse(key, value):
            if key == "restart_ts":
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        # the caller passes the GAP now, not a pulse: one validated value, one unit (#297)
        run(app._say_why_it_restarted("killed", 30.0))
        said = [b for k, b in app.tg.sent if k == "text"]
        assert said, "the restart was explained to nobody"
    finally:
        srv.stop()


def test_a_stuck_loop_clear_that_cannot_be_written_is_named(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("loop_stuck:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        assert app._kv_set("loop_stuck:alive", "") is False
        assert "kv_write_lost" in traced, traced
    finally:
        srv.stop()


def test_a_lost_digest_marker_is_named(tmp_path, monkeypatch):
    """The Sunday marker is what stops the digest going out twice in one day.
    Lost, the next nightly pass sends it again - so the write answers and the
    loss is named rather than the duplicate arriving unexplained."""
    from stick import usage as _usage

    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        monkeypatch.setattr(_usage, "today", lambda: "2026-12-20")
        monkeypatch.setattr(_usage, "weekday", lambda: 6)
        monkeypatch.setattr(_usage, "weekly_digest", lambda store: "week: $1")
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key == "weekly_digest":
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        run(app._weekly_digest())
        assert "weekly_digest_marker_lost" in traced, traced
    finally:
        srv.stop()


def test_a_lost_clean_exit_marker_is_named_by_shutdown(tmp_path):
    """Driven through shutdown(), which is the code that writes the marker.

    Lost, the next boot reads no clean stop and tells him the box crashed when
    it was a deploy - a false statement about his own box, on the morning he
    reads that line.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key == "clean_exit":
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        run(app.shutdown())
        assert "clean_exit_marker_lost" in traced, traced
    finally:
        srv.stop()


def _milestone_with(tmp_path, refuse_value):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    traced = []
    real = app.trace
    app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
    real_set = app.store.kv_set

    def refuse(key, value):
        if key.startswith("milestone_line:") and refuse_value(value):
            raise StoreOrphaned("the write did not land")
        return real_set(key, value)

    app.store.kv_set = refuse
    tid = app.store.task_create("t", "b")          # no origin: not suppressed
    run(app._milestone("web_search", "t", None, task_id=tid))
    return app, srv, traced


def test_a_milestone_claim_that_cannot_be_written_is_named(tmp_path):
    """The claim stops two progress lines for one step. The mid write is
    allowed here, so only the claim's loss can satisfy the assertion."""
    app, srv, traced = _milestone_with(tmp_path, lambda v: v == "pending")
    try:
        assert "milestone_claim_lost" in traced, traced
        assert "milestone_mid_lost" not in traced, traced
    finally:
        srv.stop()


def test_a_milestone_mid_that_cannot_be_written_is_named(tmp_path):
    """The mid lets the next milestone edit the line he already has instead of
    sending a second one. Only the mid write is refused here."""
    app, srv, traced = _milestone_with(tmp_path, lambda v: v != "pending")
    try:
        assert "milestone_mid_lost" in traced, traced
        assert "milestone_claim_lost" not in traced, traced
    finally:
        srv.stop()
