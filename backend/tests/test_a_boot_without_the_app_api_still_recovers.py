"""A boot on an install that has never run the app API still recovers.

app_outbox is created by appapi.py, not by the store's schema, so a
telegram-only install - app api off, which is the shape a VPS runs - has no
such table. Boot recovery read it anyway, raised OperationalError: no such
table: app_outbox on every boot, and because that read sat inside the one
handler wrapping the whole recovery block, everything after it was abandoned:
parked tasks unannounced, interrupted turns left open, pending texts never
written. Issue #318.

A missing table is a state, not a failure: there are no cards to close, and
the rest of the recovery has work to do either way. This pins both halves -
the skip is traced with its reason, and the recovery as a whole does not fail.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app, run


def _outbox_exists(app):
    """Asked of the database, not of the fix's own helper - a test that fails
    because a helper is missing is not evidence about the behaviour."""
    return bool(app.store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='app_outbox'").fetchone())


def test_a_boot_without_an_outbox_skips_it_and_does_not_fail(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        # the telegram-only shape: the app api has never run, so no table
        assert not _outbox_exists(app), "the fixture already has an outbox"
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append((ev, kw)), real(ev, **kw))

        run(app._boot_recovery())

        evs = [e for e, _ in traced]
        assert "boot_outbox_skipped" in evs, traced
        detail = [kw for e, kw in traced if e == "boot_outbox_skipped"][0]
        assert "app_outbox" in detail["why"], detail
        assert "boot_recovery_failed" not in evs, [
            kw for e, kw in traced if e == "boot_recovery_failed"]
    finally:
        srv.stop()


def test_a_boot_with_an_outbox_reads_it(tmp_path):
    from stick import appapi
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        appapi.register(app).emit(
            "approval", approval={"id": "ap-1000000022", "summary": "send it"})
        assert _outbox_exists(app)
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append((ev, kw)), real(ev, **kw))

        run(app._boot_recovery())

        evs = [e for e, _ in traced]
        assert "boot_outbox_skipped" not in evs, traced
        assert "boot_recovery_failed" not in evs, traced
    finally:
        srv.stop()
