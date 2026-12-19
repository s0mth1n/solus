"""A pending intake row comes back out, and ends as failed when it cannot.

THE DEFECT THIS PINS (live 12-19): the intake table has no way out except
success. attempts is only incremented by intake_fail, the only other writers are
intake_done which deletes and intake_add which inserts, and there is no boot
sweep - so a row that neither completes nor fails sits pending for ever and is
mentioned only as "memory: N turn(s) waiting to be written". One row on the
deployed box had been pending for seventeen hours, never touched, with no trace
line anywhere.

It is re-run at boot and on a drain once it is old enough that no task can
still be writing it, and after three attempts it is marked failed - a state the
heartbeat reports - instead of waiting silently.
"""
import asyncio
import time

from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}] * 8,
        "memory": [{"content": "NOTHING"}] * 8,
        "quick": [{"content": "ok"}] * 8,
    })
    app.cfg.auto_memory = True
    return app, srv


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL"
        " ORDER BY id").fetchall()]


def test_a_turn_cut_mid_extraction_comes_back_out_of_the_intake(tmp_path):
    """The write-ahead row is the record that his words are still owed. It is
    re-run once it is old enough to be abandoned, and deleted when it lands."""
    app, srv = _app(tmp_path)
    try:
        rid = app.store.intake_add("i live in kothrud", 4)
        app.store.db.execute("UPDATE memory_intake SET ts=? WHERE id=?",
                             (time.time() - 600, rid))
        app.store.db.commit()
        run(app._drain_pending())
        assert app.store.intake_count("pending") == 0
        rows = [r.lower() for r in _live(app)]
        assert any("kothrud" in r for r in rows), rows
    finally:
        srv.stop()
