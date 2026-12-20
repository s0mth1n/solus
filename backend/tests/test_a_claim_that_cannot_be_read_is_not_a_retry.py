"""A claim the sweep cannot read is one row it does not say, not the sweep lost.

The sweep reads delivery_sending:{id} first on every row, and that read was
bare while the marker's read beside it was guarded. A store that raised on it
took the WHOLE sweep down - every row behind it went unsaid - and the failure
arrived as "the sweep did nothing" rather than "one row could not be read".
That is the defect class the recurring issues are about: a check that cannot
say it could not do this.

Unknown is not a retry, the same rule the marker's read already follows. An
unreadable claim counts as a claim: the row is closed unconfirmed with the
doubt named in the record /deliveries reads, and the sweep carries on to the
row behind it.
"""
import time

from test_core import make_app, run


def _finished(app, title, text):
    tid = app.store.task_create(title, "do it", origin_msg=1)
    app.store.task_finish(tid, "done", text, [])
    # the sweep gives the loop the first 60 seconds; a crashed pass is older
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 120, tid))
    app.store.db.commit()
    return tid


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_one_unreadable_claim_does_not_take_the_sweep_with_it(tmp_path):
    app, srv = make_app(tmp_path, {})
    try:
        poisoned = _finished(app, "the unreadable row", "the unreadable answer")
        behind = _finished(app, "the row behind it", "the row behind it says")
        real_get = app.store.kv_get

        def raise_on_one(key, default=None):
            if key == f"delivery_sending:{poisoned}":
                raise RuntimeError("the store refused the read")
            return real_get(key, default)

        app.store.kv_get = raise_on_one
        try:
            run(app._delivery_sweep())      # must not raise
        finally:
            app.store.kv_get = real_get

        # the row whose claim could not be read is not said again
        assert not any("the unreadable answer" in t for t in _texts(app)), \
            _texts(app)
        # it is closed, so no later pass speaks for it either
        assert app.store.task_get(poisoned)["delivered"], \
            "the unreadable row stayed open"
        # and the doubt is in the record, where /deliveries reads it
        rows = app.store.delivery_rows("unconfirmed")
        assert rows, app.store.delivery_rows()
        assert "could not be read" in str(rows[0].get("error") or ""), rows[0]

        # the sweep carried on: the row behind it was delivered
        assert any("row behind it says" in t for t in _texts(app)), \
            _texts(app)
        assert app.store.task_get(behind)["delivered"]
    finally:
        srv.stop()


def test_a_claim_that_can_be_read_is_still_closed_unconfirmed(tmp_path):
    """The guard did not turn the ordinary claim into something else."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _finished(app, "a row mid-send", "the answer a pass died in")
        app.store.kv_set(f"delivery_sending:{tid}", str(time.time()))
        run(app._delivery_sweep())
        assert not any("the answer a pass died in" in t for t in _texts(app)), \
            _texts(app)
        assert app.store.task_get(tid)["delivered"]
        rows = app.store.delivery_rows("unconfirmed")
        assert rows, app.store.delivery_rows()
        assert "did not come back" in str(rows[0].get("error") or ""), rows[0]
    finally:
        srv.stop()
