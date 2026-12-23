"""A flag the store could not save must not be read back as if it had been.

Two flags decide whether the product speaks: delivery_sending:{id} stops a
second copy of a report whose pass died inside the send, and ask_said:{origin}
stops a failure being said after the ask was already answered. Both are kv
writes, both used to swallow a failed write, and an absent flag reads as "this
never happened" - so a lost write made the product speak twice, or (for
ask_said) speak again about something it had answered.

The decision this file pins: absent is "no record", never "already said". A
missing flag costs a duplicate he can be told about; the other reading costs
silence about something he may never have been told.
"""
import time

from stick.store import StoreOrphaned
from test_core import make_app, run

REPORT = "The archive is offline.\nSTATUS: BLOCKED"


def _blocked(app, origin_msg=None):
    tid = app.store.task_create("Archive outline", "Outline it",
                                origin_msg=origin_msg)
    app.store.task_finish(tid, "blocked", REPORT, [])
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 120, tid))
    app.store.db.commit()
    return tid


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_claim_that_cannot_be_written_does_not_speak_or_use_up_a_pass(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _blocked(app, origin_msg=None)
        traced = []
        real_trace = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real_trace(ev, **kw))

        def refuse(key, value):
            if key.startswith("delivery_sending:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        real_set = app.store.kv_set
        app.store.kv_set = refuse
        for _ in range(app.DELIVERY_MAX_ATTEMPTS + 2):
            run(app._delivery_sweep())
        assert "delivery_claim_unwritable" in traced, traced
        assert not [t for t in _texts(app) if "archive is offline" in t.lower()], \
            "a delivery was spoken without a claim that could be recorded"
        # and it is not set aside: a store fault is not this delivery failing
        assert not app.store.kv_get(f"deliver_tries:{tid}"), "a pass was counted"
        assert not app.store.kv_get(f"dead_letter:{tid}")
    finally:
        srv.stop()


def test_a_claim_that_cannot_be_released_is_traced(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _blocked(app, origin_msg=None)
        traced = []
        real_trace = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real_trace(ev, **kw))
        real_del = app.store.kv_del

        def refuse(key):
            if key.startswith("delivery_sending:"):
                raise StoreOrphaned("the delete did not land")
            return real_del(key)

        app.store.kv_del = refuse
        run(app._delivery_sweep())
        assert [t for t in _texts(app) if "archive is offline" in t.lower()]
        assert "delivery_claim_unreleased" in traced, traced
    finally:
        srv.stop()


def test_an_ask_said_that_cannot_be_written_is_traced_as_lost(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        # a done result, because ask_said is written on the answer path
        tid = app.store.task_create("Notes", "Summarise the notes",
                                    origin_msg=None)
        app.store.task_finish(tid, "done", "The notes say three things.", [])
        traced = []
        real_trace = app.trace
        app.trace = lambda ev, **kw: (traced.append(ev), real_trace(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("ask_said:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "The notes say three things.", "files": []}))
        # the words may be held (quiet hours), so the assertion is on the
        # lost flag itself: the write answered, and the answer was traced
        assert "kv_write_lost" in traced, traced
    finally:
        srv.stop()


def test_absent_is_not_already_said(tmp_path):
    """The reading side: a flag that was never written makes the product
    speak, which is the safe direction - it can duplicate, it cannot go
    silent about something it never said."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert app.store.kv_get("ask_said:999") is None     # absent
        assert not app.store.kv_get("ask_said:999")         # and not truthy
        assert app._kv_set("ask_said:999", "{}")            # a real write
        assert app.store.kv_get("ask_said:999") == "{}"
    finally:
        srv.stop()
